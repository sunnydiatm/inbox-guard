import hashlib
import io
import itertools
import json
import tarfile

import pytest

from inbox_guard import datasets
from inbox_guard.datasets import Counts, DataFile, DatasetError
from scripts import get_datasets


def mail(subject="Hello", body="Some text", extra="", end="\n"):
    lines = ["From: a@example.com", f"Subject: {subject}"]
    lines += [extra] if extra else []
    return end.join([*lines, "", body, ""]).encode()


def tar_bytes(members, mode="w:bz2"):
    """`members` maps a name to its content, or to a ready TarInfo without content."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=mode) as tar:
        for name, content in members.items():
            if isinstance(content, tarfile.TarInfo):
                tar.addfile(content)
                continue
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


class Corpus:
    """A made-up datasets folder with its lock file."""

    def __init__(self, folder):
        self.root = folder / "datasets"
        self.root.mkdir()
        self.lock = folder / "lock.json"
        self.files = []

    def add(self, name, data, kind="tar", label="good", source=None):
        (self.root / name).write_bytes(data)
        url = f"https://example.com/{name}"
        self.files.append(DataFile(name, url, kind, source or name, label, "recent"))
        pins = datasets.read_pins(self.lock)
        pins[name] = hashlib.sha256(data).hexdigest()
        self.lock.write_text(json.dumps(pins))

    def tuning(self, counts=None):
        return list(datasets.load_tuning(self.root, self.files, self.lock, counts))

    def test_set(self):
        load = datasets.load_final_test_set_to_score_once
        return list(load(self.root, self.files, self.lock))


@pytest.fixture
def corpus(tmp_path):
    return Corpus(tmp_path)


# Splitting


@pytest.mark.parametrize(
    "subject",
    [
        "Re: Offer 12",
        "RE: Fwd: [users] offer",
        "[users] Re[2]: OFFER  99",
        "=?utf-8?B?UmU6IG9mZmVy?=",
        "offer a@example.com",
    ],
)
def test_replies_and_variants_share_a_subject_key(subject):
    assert datasets.group_keys(mail(subject)) == datasets.group_keys(
        mail("offer", "other")
    )


LONG = "A body that is well over forty characters long, number "


def groups_of(*mails):
    """Which mails share a group, as the index of the first mail in the same group."""
    groups = datasets.Groups()
    for raw in mails:
        groups.join(datasets.group_keys(raw))
    found = [groups.find(datasets.group_keys(raw)[0]) for raw in mails]
    return [found.index(group) for group in found]


def test_a_shared_long_body_joins_different_subjects():
    one = mail("offer", LONG)
    assert groups_of(one, mail("invoice", LONG, end="\r\n"), mail("", LONG)) == [
        0,
        0,
        0,
    ]
    assert groups_of(one, mail("invoice", LONG + "2")) == [0, 1]


def test_a_chain_of_shared_subjects_and_bodies_is_one_group():
    chain = [
        mail("offer", LONG + "1"),
        mail("invoice", LONG + "2"),
        mail("meeting", LONG + "3"),
        mail("invoice", LONG + "3"),
        mail("offer", LONG + "2"),
    ]
    assert groups_of(*chain, mail("unrelated", LONG + "4")) == [0, 0, 0, 0, 0, 5]


@pytest.mark.parametrize("body", ["", "Thanks", "x" * 40])
def test_short_bodies_and_empty_subjects_do_not_join(body):
    assert groups_of(mail("offer", body), mail("invoice", body)) == [0, 1]
    assert groups_of(mail("", body), mail("Re: 123", body), mail("[list]", body)) == [
        0,
        1,
        2,
    ]


def test_group_names_do_not_depend_on_order():
    keys = [["c", "d"], ["b", "e"], ["d", "e"], ["f"], ["a", "e"]]
    for order in itertools.permutations(keys):
        groups = datasets.Groups()
        for joined in order:
            groups.join(joined)
        assert [groups.find(key) for key in "abcdef"] == ["a"] * 5 + ["f"]


def test_the_split_does_not_change_between_versions():
    # Fixed values: if these change, tuning messages have leaked into the test set.
    words = ("offer", "invoice", "meeting", "hi")
    assert [
        datasets.split_of(datasets.group_keys(mail(word))[0]) for word in words
    ] == ["test", "tuning", "test", "tuning"]


def test_the_split_is_about_half_and_ignores_order(tmp_path):
    mails = [mail("x" * (i + 1), LONG + str(i // 2)) for i in range(400)]
    found = []
    for name, ordered in (("one", mails), ("two", mails[::-1])):
        (tmp_path / name).mkdir()
        corpus = Corpus(tmp_path / name)
        corpus.add(
            "a.tar.bz2", tar_bytes({str(i): m for i, m in enumerate(ordered[:150])})
        )
        corpus.add(
            "b.tar.bz2", tar_bytes({str(i): m for i, m in enumerate(ordered[150:])})
        )
        found.append({m.id for m in corpus.tuning()})
    assert found[0] == found[1]
    assert 140 < len(found[0]) < 260


def test_related_messages_in_different_sources_share_a_side(corpus):
    corpus.add(
        "a.tar.bz2",
        tar_bytes({str(i): mail("a" * i, LONG + str(i)) for i in range(40)}),
    )
    corpus.add(
        "b.tar.bz2",
        tar_bytes({str(i): mail("b" * i, LONG + str(i)) for i in range(40)}),
    )
    bodies = [
        {m.raw.split(b"\n\n")[1] for m in side}
        for side in (corpus.tuning(), corpus.test_set())
    ]
    assert bodies[0] and bodies[1] and not bodies[0] & bodies[1]


def test_neither_set_loads_from_part_of_the_sources(corpus):
    corpus.add("a.tar.bz2", tar_bytes({"1": mail()}))
    corpus.add("b.tar.bz2", tar_bytes({"1": mail("Other")}))
    whole = corpus.files
    corpus.files = whole[:1]
    for load in (corpus.tuning, corpus.test_set):
        with pytest.raises(DatasetError, match=r"Left out: b\.tar\.bz2"):
            load()
    corpus.files = whole
    (corpus.root / "b.tar.bz2").unlink()
    for load in (corpus.tuning, corpus.test_set):
        with pytest.raises(DatasetError, match=r"b\.tar\.bz2 is missing"):
            load()


def test_the_normal_loader_never_returns_test_messages(corpus):
    corpus.add(
        "a.tar.bz2", tar_bytes({f"m{i}": mail("x" * (i + 1)) for i in range(50)})
    )
    counts = Counts()
    tuning, test = corpus.tuning(counts), corpus.test_set()
    assert tuning and test
    assert not {m.id for m in tuning} & {m.id for m in test}
    assert len(tuning) + len(test) == 50 == sum(counts.kept.values())


# Duplicates


def everything(corpus):
    return corpus.tuning() + corpus.test_set()


def test_duplicates_are_dropped_across_sources(corpus):
    corpus.add("a.tar.bz2", tar_bytes({"1": mail(), "2": mail()}))
    corpus.add("b.tar.bz2", tar_bytes({"1": mail(end="\r\n")}))
    counts = Counts()
    corpus.tuning(counts)
    assert len(everything(corpus)) == 1
    assert counts.duplicates == {"a.tar.bz2": 1, "b.tar.bz2": 1}


def test_content_with_both_labels_is_dropped_everywhere(corpus):
    corpus.add("a.tar.bz2", tar_bytes({"1": mail(), "2": mail("Other")}))
    corpus.add("b.tar.bz2", tar_bytes({"1": mail()}), label="spam")
    counts = Counts()
    corpus.tuning(counts)
    assert [m.raw for m in everything(corpus)] == [mail("Other")]
    assert counts.conflicts == {"a.tar.bz2": 1, "b.tar.bz2": 1}


# Archives


def test_only_regular_message_files_are_read(corpus):
    link = tarfile.TarInfo("link")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
    members = {"cmds": b"mv a b", "x/../../escape": mail(), "link": link, "empty": b""}
    members |= {"junk": b"\xff\x00 not mail", "noise": b"Subject\xff: x\n\n"}
    corpus.add("a.tar.bz2", tar_bytes(members))
    counts = Counts()
    corpus.tuning(counts)
    assert [m.raw for m in everything(corpus)] == [mail()]
    assert {reason: n for (_, reason), n in counts.skipped.items()} == {
        "not a message": 1,
        "not a regular file": 1,
        "empty": 1,
        "no headers": 2,
    }
    assert {path.name for path in corpus.root.parent.rglob("*")} == {
        "datasets",
        "lock.json",
        "a.tar.bz2",
    }


def test_a_message_that_is_too_large_is_skipped(corpus, monkeypatch):
    monkeypatch.setattr(datasets, "MAX_MESSAGE_BYTES", 100)
    corpus.add("a.tar.bz2", tar_bytes({"1": mail(body="x" * 200)}))
    corpus.add("b.mbox", SEPARATOR + mail(body="x" * 200), kind="mbox")
    counts = Counts()
    assert corpus.tuning(counts) == []
    assert sum(counts.skipped.values()) == 2


def fake_bsdtar(folder, monkeypatch, tar, code):
    """CI has no bsdtar, so a script stands in and writes a ready-made tar."""
    folder.mkdir()
    (folder / "out.tar").write_bytes(tar)
    program = folder / "bsdtar"
    program.write_text(f'#!/bin/sh\n/bin/cat "{folder}/out.tar"\nexit {code}\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))


def test_a_7z_file_is_read_through_bsdtar(corpus, tmp_path, monkeypatch):
    fake_bsdtar(
        tmp_path / "bin", monkeypatch, tar_bytes({"2025/1.txt": mail()}, "w"), 0
    )
    corpus.add("a.7z", b"stand-in", kind="7z")
    assert [m.raw for m in everything(corpus)] == [mail()]


@pytest.mark.parametrize("tar", [tar_bytes({"1": mail()}, "w"), b""])
def test_a_broken_7z_file_is_an_error(corpus, tmp_path, monkeypatch, tar):
    fake_bsdtar(tmp_path / "bin", monkeypatch, tar, 1)
    corpus.add("a.7z", b"stand-in", kind="7z")
    with pytest.raises(DatasetError, match=r"a\.7z"):
        corpus.tuning()


# Mbox

SEPARATOR = b"From a@example.com  Thu Oct  1 10:00:00 2026\n"


def test_mbox_messages_come_back_byte_for_byte():
    mails = [mail(), mail(body="caf\xe9\n\n"), mail(end="\r\n")]
    data = b"\n".join(SEPARATOR + m for m in mails)
    assert list(datasets.split_mbox(data)) == mails


@pytest.mark.parametrize(
    "line",
    [
        "From here on it is text",
        "From a@example.com  Thu Oct  1 10:00:00 2026\nand no header after it",
    ],
)
def test_a_body_line_starting_with_from_does_not_split_a_message(line):
    message = mail(body=f"Text\n\n{line}")
    assert list(datasets.split_mbox(SEPARATOR + message)) == [message]


def test_a_separator_needs_a_blank_line_before_it():
    message = mail(body=f"Text\n{SEPARATOR.decode()}Name: value")
    assert list(datasets.split_mbox(SEPARATOR + message)) == [message]


def test_from_lines_are_unescaped_only_for_mboxrd():
    data = SEPARATOR + mail(body=">From me\n>>From you\n> From x")
    assert list(datasets.split_mbox(data, mboxrd=True)) == [
        mail(body="From me\n>From you\n> From x")
    ]
    assert list(datasets.split_mbox(data)) == [data.removeprefix(SEPARATOR)]


def test_text_before_the_first_message_is_reported():
    assert list(datasets.split_mbox(b"junk\n\n" + SEPARATOR + mail())) == [
        "text before the first message",
        mail(),
    ]


# Malformed mail


@pytest.mark.parametrize(
    "subject",
    [
        b"=?utf-8?B?a?=",
        b"=?no-such-charset?Q?=FF?=",
        b"=?utf-8?Q?=ED=A0=80?=",
        b"=?idna?Q?=FF=FF?=",
        b"=?utf-7?Q?+2AA-?=",
        b"=?hex?Q?zz?=",
        b"=?utf-8\x00?Q?zz?=",
        b"\xff\xfe\x00",
    ],
)
def test_a_malformed_subject_still_gets_a_group(subject):
    raw = b"Subject: " + subject + b"\nBroken line\n\nbody"
    assert len(datasets.group_keys(raw)) == 1


def test_header_names_are_read_without_the_body():
    raw = b"X-One : 1\r\nbroken\r\nSubject: a\r\n\tb\r\n\r\nX-Two: 2\r\n"
    assert datasets.headers(raw) == [("x-one", b"1"), ("subject", b"a b")]


def test_a_message_does_not_show_its_content_in_a_traceback(corpus):
    corpus.add("a.tar.bz2", tar_bytes({"1": mail("secret")}))
    assert "secret" not in repr(everything(corpus))


# Pins and downloads


def test_a_changed_or_unpinned_file_is_refused_by_name(corpus):
    corpus.add("a.tar.bz2", tar_bytes({"1": mail()}))
    (corpus.root / "a.tar.bz2").write_bytes(b"changed")
    with pytest.raises(DatasetError, match=r"a\.tar\.bz2 does not match"):
        corpus.tuning()
    corpus.lock.write_text("{}")
    with pytest.raises(DatasetError, match=r"a\.tar\.bz2 has no SHA-256"):
        corpus.tuning()


class Response(io.BytesIO):
    def __init__(self, data, url="https://example.com/a", length=None):
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Length": str(len(data) if length is None else length)}


@pytest.fixture
def web(monkeypatch):
    """Replaces the network, and records the requests made."""

    class Web:
        reply = staticmethod(lambda: Response(b"new"))

    fake = Web()
    fake.requests = []

    def urlopen(request, timeout):
        assert timeout
        fake.requests.append(request)
        return fake.reply()

    monkeypatch.setattr(get_datasets.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(get_datasets.time, "sleep", lambda seconds: None)
    return fake


def fetch(corpus, pin_new=False):
    get_datasets.fetch_all(corpus.files, corpus.root, corpus.lock, pin_new)


def test_a_present_file_is_never_fetched_again(corpus, web):
    corpus.add("a", b"new")
    fetch(corpus)
    (corpus.root / "a").write_bytes(b"changed")
    with pytest.raises(DatasetError, match="a does not match"):
        fetch(corpus)
    assert web.requests == []


def test_a_download_must_match_its_pin(corpus, web):
    corpus.add("a", b"old")
    (corpus.root / "a").unlink()
    with pytest.raises(DatasetError, match="a does not match"):
        fetch(corpus, pin_new=True)
    assert web.requests[0].get_header("User-agent") == "dataset-downloader/1.0"


def test_a_new_file_is_pinned_only_when_asked(corpus, web):
    corpus.add("a", b"new")
    (corpus.root / "a").unlink()
    corpus.lock.write_text("{}")
    with pytest.raises(DatasetError, match="no SHA-256"):
        fetch(corpus)
    fetch(corpus, pin_new=True)
    assert datasets.read_pins(corpus.lock) == {"a": hashlib.sha256(b"new").hexdigest()}


@pytest.mark.parametrize(
    "reply",
    [
        lambda: Response(b"new", length=99),
        lambda: Response(b""),
        lambda: Response(b"new", url="http://example.com/a"),
    ],
)
def test_a_bad_download_leaves_nothing_behind(corpus, web, reply):
    corpus.add("a", b"new")
    (corpus.root / "a").unlink()
    web.reply = reply
    with pytest.raises(DatasetError, match="a "):
        fetch(corpus)
    assert list(corpus.root.iterdir()) == []


def test_every_source_is_https_pinned_and_saved_under_its_own_name():
    names = [file.name for file in datasets.FILES]
    assert len(set(names)) == len(names)
    assert all(file.url.startswith("https://") for file in datasets.FILES)
    assert set(datasets.read_pins()) == set(names)


def test_the_summary_shows_counts_and_no_content(corpus, capsys):
    mails = {str(i): mail("secret" + "x" * i, "secret") for i in range(20)}
    corpus.add("a.tar.bz2", tar_bytes(mails))
    get_datasets.summarise(corpus.files, corpus.root, corpus.lock)
    shown = capsys.readouterr().out
    assert "20" in shown
    assert "secret" not in shown and "example.com" not in shown
