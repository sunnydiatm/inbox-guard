"""Dataset requirements that tests/test_datasets.py leaves open. All mail is made up."""

import email.message
import hashlib
import io
import json
import random
import tarfile
import urllib.request
import urllib.response

import pytest

from inbox_guard import datasets
from inbox_guard.datasets import Counts, DataFile, DatasetError
from scripts import get_datasets

SEPARATOR = b"From a@example.com  Thu Oct  1 10:00:00 2026\n"


def mail(subject="Hello", body="Some text"):
    return f"From: a@example.com\nSubject: {subject}\n\n{body}\n".encode()


def tar_bytes(members):
    """`members` is a list of (name or TarInfo, content)."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:bz2") as tar:
        for name, content in members:
            info = name if isinstance(name, tarfile.TarInfo) else tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def numbered(mails):
    return tar_bytes([(str(i), raw) for i, raw in enumerate(mails)])


class Corpus:
    def __init__(self, folder):
        self.root = folder / "datasets"
        self.root.mkdir(parents=True)
        self.lock = folder / "lock.json"
        self.files = []
        self.pins = {}

    def add(self, name, data, kind="tar", label="good", era="recent", mboxrd=False):
        (self.root / name).write_bytes(data)
        url = f"https://example.com/{name}"
        self.files.append(DataFile(name, url, kind, f"from-{name}", label, era, mboxrd))
        self.pins[name] = hashlib.sha256(data).hexdigest()
        self.lock.write_text(json.dumps(self.pins))

    def tuning(self, counts=None):
        return list(datasets.load_tuning(self.root, self.files, self.lock, counts))

    def test_set(self):
        load = datasets.load_final_test_set_to_score_once
        return list(load(self.root, self.files, self.lock))

    def everything(self):
        return self.tuning() + self.test_set()


@pytest.fixture
def corpus(tmp_path):
    return Corpus(tmp_path)


# Downloads


def reply(url, data=b"", code=200, **headers):
    message = email.message.Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    response = urllib.response.addinfourl(io.BytesIO(data), message, url, code)
    response.msg = "made up"
    return response


@pytest.fixture
def web(monkeypatch):
    """Real urllib with fake connections, so redirects are really followed."""

    class Web:
        replies = {}
        asked = []

    fake = Web()
    fake.replies, fake.asked = {}, []

    def answer(handler, request):
        fake.asked.append(request.full_url)
        return fake.replies[request.full_url]()

    class Https(urllib.request.HTTPSHandler):
        https_open = answer

    class Http(urllib.request.HTTPHandler):
        http_open = answer

    no_proxy = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(no_proxy, Https, Http)
    monkeypatch.setattr(urllib.request, "_opener", opener)
    monkeypatch.setattr(get_datasets.time, "sleep", lambda seconds: None)
    return fake


def missing_file(corpus, data=b"whole file"):
    """A pinned file "a" that has not been downloaded yet."""
    corpus.add("a", data)
    (corpus.root / "a").unlink()
    return "https://example.com/a"


def fetch(corpus):
    get_datasets.fetch_all(corpus.files, corpus.root, corpus.lock, False)


def test_a_redirect_within_https_is_followed(corpus, web):
    url = missing_file(corpus)
    moved = "https://example.com/moved"
    web.replies[url] = lambda: reply(url, code=302, Location=moved)
    web.replies[moved] = lambda: reply(moved, b"whole file", Content_Length="10")
    fetch(corpus)
    assert (corpus.root / "a").read_bytes() == b"whole file"
    assert [path.name for path in corpus.root.iterdir()] == ["a"]


def test_no_request_is_ever_sent_over_plain_http(corpus, web):
    # The last address is HTTPS again, so checking only that one misses the middle step.
    url = missing_file(corpus)
    plain, last = "http://example.com/plain", "https://example.com/last"
    web.replies[url] = lambda: reply(url, code=302, Location=plain)
    web.replies[plain] = lambda: reply(plain, code=302, Location=last)
    web.replies[last] = lambda: reply(last, b"whole file", Content_Length="10")
    with pytest.raises(DatasetError, match="^a "):
        fetch(corpus)
    assert plain not in web.asked


@pytest.mark.parametrize(
    "error", [TimeoutError, ConnectionResetError, KeyboardInterrupt]
)
def test_an_interrupted_download_leaves_nothing_behind(corpus, web, error):
    url = missing_file(corpus)

    class Broken(io.BytesIO):
        def read(self, size=-1):
            assert not (corpus.root / "a").exists()
            if data := super().read(4):
                return data
            raise error

    def broken():
        response = reply(url, Content_Length="10")
        response.read = Broken(b"whole fi").read
        return response

    web.replies[url] = broken
    expected = KeyboardInterrupt if error is KeyboardInterrupt else DatasetError
    with pytest.raises(expected):
        fetch(corpus)
    assert list(corpus.root.iterdir()) == []


def test_a_truncated_download_without_a_length_leaves_nothing_behind(corpus, web):
    # A server need not send Content-Length. The pin still shows that the file is short.
    url = missing_file(corpus)
    web.replies[url] = lambda: reply(url, b"whole fi")
    with pytest.raises(DatasetError, match="^a "):
        fetch(corpus)
    assert not (corpus.root / "a").exists()


def test_a_leftover_partial_file_is_not_taken_for_a_download(corpus, web):
    url = missing_file(corpus)
    (corpus.root / "a.part").write_bytes(b"a longer leftover than the file")
    with pytest.raises(DatasetError, match="a is missing"):
        corpus.tuning()
    web.replies[url] = lambda: reply(url, b"whole file", Content_Length="10")
    fetch(corpus)
    assert [path.name for path in corpus.root.iterdir()] == ["a"]
    assert (corpus.root / "a").read_bytes() == b"whole file"


# Archives


def test_hostile_archive_members_are_skipped_and_write_nothing(corpus, tmp_path):
    def special(kind, target=""):
        info = tarfile.TarInfo(f"special-{kind!r}")
        info.type, info.linkname = kind, target
        return info, b""

    outside = tmp_path / "outside"
    script = tarfile.TarInfo("run.sh")
    script.mode = 0o755
    data = tar_bytes(
        [
            (str(outside), mail("absolute")),
            ("../../outside", mail("parent")),
            special(tarfile.SYMTYPE, "/etc/passwd"),
            special(tarfile.LNKTYPE, str(outside)),
            special(tarfile.FIFOTYPE),
            special(tarfile.CHRTYPE),
            special(tarfile.BLKTYPE),
            (script, f"#!/bin/sh\ntouch {outside}\n".encode()),
        ]
    )
    corpus.add("a.tar.bz2", data)
    before = sorted(tmp_path.rglob("*"))
    counts = Counts()
    corpus.tuning(counts)
    assert len(corpus.everything()) == 2
    assert counts.skipped == {
        ("from-a.tar.bz2", "not a regular file"): 5,
        ("from-a.tar.bz2", "no headers"): 1,
    }
    assert sorted(tmp_path.rglob("*")) == before


def test_a_missing_bsdtar_is_a_clear_error(corpus, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    corpus.add("a.7z", b"stand-in", kind="7z")
    with pytest.raises(DatasetError, match="bsdtar is needed"):
        corpus.tuning()


# What the loader returns


def test_a_message_has_its_exact_bytes_and_its_details(corpus):
    raw = b"Subject: caf\xe9\r\nX-Odd\t: \x00\r\n\r\n  \xff\xfe body \t\r\n\r\n\r\n"
    corpus.add("a.tar.bz2", tar_bytes([("1", raw)]), label="spam", era="old")
    [message] = corpus.everything()
    assert message.raw == raw
    assert (message.label, message.source, message.era) == (
        "spam",
        "from-a.tar.bz2",
        "old",
    )
    # The id is the hash of the content with LF endings and no final blank lines.
    content = b"Subject: caf\xe9\nX-Odd\t: \x00\n\n  \xff\xfe body \t"
    assert message.id == hashlib.sha256(content).hexdigest()


@pytest.mark.parametrize("kind", ["tar", "mbox"])
def test_random_mail_never_crashes_the_loader(corpus, kind):
    pieces = [b"Subject:", b"=?utf-8?B?", b"=?x?q?", b"?=", b"\r", b"\n", b"\r\n"]
    pieces += [b" ", b"\t", b"\0", b"\xff", b"From ", b":", b"a", b"=", b"[", b"re:"]
    chance = random.Random(7)
    mails = [
        b"X: 1\n" * (i % 2) + b"".join(chance.choices(pieces, k=chance.randint(0, 30)))
        for i in range(3000)
    ]
    if kind == "tar":
        corpus.add("a.tar.bz2", numbered(mails))
    else:
        joined = b"\n\n".join(SEPARATOR + raw for raw in mails)
        corpus.add("a.mbox", joined, kind="mbox")
    counts = Counts()
    corpus.tuning(counts)
    assert sum(counts.kept.values()) > 100
    if kind == "tar":
        handled = counts.kept, counts.skipped, counts.duplicates, counts.conflicts
        assert sum(sum(counter.values()) for counter in handled) == len(mails)


@pytest.mark.parametrize(
    "raw", [b"Subject: only a subject", b"X-Other: 1\n\nbody", b"Subject:\n\n"]
)
def test_a_missing_header_or_body_is_still_a_message(corpus, raw):
    corpus.add("a.tar.bz2", tar_bytes([("1", raw)]))
    assert [message.raw for message in corpus.everything()] == [raw]


# Mbox


@pytest.mark.parametrize("data", [b"", b"no separator here\n", SEPARATOR + b"\nbody\n"])
def test_an_mbox_without_a_usable_message_does_not_crash(corpus, data):
    corpus.add("a.mbox", data, kind="mbox")
    assert corpus.everything() == []


def test_a_message_without_headers_is_not_glued_to_the_one_before(corpus):
    # An mboxrd file escapes "From " lines in bodies, so this one is a separator.
    one, three = mail("one"), mail("three")
    data = SEPARATOR + one + b"\n" + SEPARATOR + b"\nno headers\n\n" + SEPARATOR + three
    corpus.add("a.mbox", data, kind="mbox", mboxrd=True)
    counts = Counts()
    corpus.tuning(counts)
    assert {message.raw for message in corpus.everything()} == {one, three}
    assert sum(counts.skipped.values()) == 1


def test_an_escaped_separator_in_a_body_does_not_split_the_message():
    inner = SEPARATOR.decode() + "Subject: quoted"
    data = SEPARATOR + mail(body=f"See:\n\n>{inner}")
    assert list(datasets.split_mbox(data, mboxrd=True)) == [
        mail(body=f"See:\n\n{inner}")
    ]


# Duplicates


@pytest.mark.parametrize("spam_first", [True, False])
def test_every_copy_with_both_labels_is_dropped_in_any_order(corpus, spam_first):
    labels = ["spam", "good", "good"] if spam_first else ["good", "good", "spam"]
    for number, label in enumerate(labels):
        corpus.add(f"{number}.tar.bz2", numbered([mail(), mail()]), label=label)
    counts = Counts()
    corpus.tuning(counts)
    assert corpus.everything() == []
    assert sum(counts.conflicts.values()) == 6
    assert not counts.duplicates and not counts.kept


# The split


def side_of_each(corpus):
    sides = {message.raw: "tuning" for message in corpus.tuning()}
    return sides | {message.raw: "test" for message in corpus.test_set()}


def test_chains_stay_on_one_side_whatever_the_file_order(tmp_path):
    def letters(number):
        return "".join(chr(ord("a") + int(digit)) for digit in str(number))

    def body(chain, link):
        return f"Chain {chain} link {link} " + "x" * 40

    # Each message shares its subject with the one before, or its body with the next.
    chains = [
        [
            mail(f"s{letters(chain)}k{letters((i + 1) // 2)}", body(chain, i // 2))
            for i in range(6)
        ]
        for chain in range(40)
    ]
    mails = [raw for chain in chains for raw in chain]
    found = []
    for seed in range(3):
        random.Random(seed).shuffle(mails)
        corpus = Corpus(tmp_path / str(seed))
        for part in range(3):
            corpus.add(f"{part}.tar.bz2", numbered(mails[part::3]))
        corpus.files = corpus.files[seed:] + corpus.files[:seed]
        found.append(side_of_each(corpus))
    assert found[0] == found[1] == found[2]
    assert len(found[0]) == 240
    sides = [{found[0][raw] for raw in chain} for chain in chains]
    assert all(len(side) == 1 for side in sides)
    assert set().union(*sides) == {"tuning", "test"}


def body_key(body):
    return [key for key in datasets.group_keys(mail("x", body)) if "body:" in key]


def test_the_body_limit_is_40_bytes_after_evening_out_spaces():
    assert body_key("x" * 40) == []
    assert body_key("x" * 41) != []
    assert body_key("é" * 21) != []  # 42 bytes, though only 21 characters
    assert body_key("a" + " \n\t" * 50 + "b") == []
    assert body_key("x" * 30 + " \n " + "y" * 30) == body_key("x" * 30 + " " + "y" * 30)


@pytest.mark.parametrize("subject", ["", "   ", "Re:", "Fwd: Re: [list]", "123 !?"])
def test_messages_with_an_empty_subject_are_spread_over_both_sides(corpus, subject):
    mails = [mail(subject, f"Hi {number}") for number in range(60)]
    corpus.add("a.tar.bz2", numbered(mails))
    assert set(side_of_each(corpus).values()) == {"tuning", "test"}


# Refusing to load


def test_the_default_files_need_the_download_first(tmp_path):
    for load in (datasets.load_tuning, datasets.load_final_test_set_to_score_once):
        with pytest.raises(DatasetError, match="is missing"):
            list(load(root=tmp_path))


def test_no_message_is_returned_before_every_file_is_checked(corpus):
    for name in ("a", "b"):
        corpus.add(f"{name}.tar.bz2", numbered([mail(name * i) for i in range(20)]))
    (corpus.root / "b.tar.bz2").write_bytes(numbered([mail("changed")]))
    for load in (datasets.load_tuning, datasets.load_final_test_set_to_score_once):
        with pytest.raises(DatasetError, match=r"b\.tar\.bz2 does not match"):
            next(load(corpus.root, corpus.files, corpus.lock))


def test_the_download_script_never_loads_the_final_test_set(corpus, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the final test set was loaded")

    monkeypatch.setattr(datasets, "load_final_test_set_to_score_once", refuse)
    corpus.add("a.tar.bz2", numbered([mail("x" * i) for i in range(20)]))
    get_datasets.summarise(corpus.files, corpus.root, corpus.lock)
