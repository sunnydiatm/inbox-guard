"""Checks the lists step against its requirements, from the outside.

All mail is made up. Nothing here uses the network, a dataset or a model.
"""

import itertools
import random
import subprocess
import sys
import time
from email import message_from_bytes, policy
from pathlib import Path
from types import SimpleNamespace

import pytest

from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS, first_sure
from inbox_guard.lists import Lists, check_lists
from inbox_guard.scoring import score

ROOT = Path(__file__).resolve().parent.parent
ANA, EVE, SUB = "ana@example.com", "eve@example.com", "ana@mail.example.com"
GMAIL = "Authentication-Results: mx.google.com; "
PASS = GMAIL + "dmarc=pass (p=NONE) header.from=example.com"
FAIL = PASS.replace("=pass", "=fail")
TRUSTED = Lists(kept=[ANA], written_to=[ANA])
REASONS = {
    "on your block list",
    "on your keep list",
    "from someone you have written to",
}


def mail(*lines, end="\r\n"):
    text = end.join([*lines, "Subject: Hello", "", "Text"])
    return text.encode("utf-8", "surrogateescape")


def verdict(lists, *lines, end="\r\n"):
    decision = check_lists(lists, mail(*lines, end=end))
    return decision and decision.verdict


# The block list wins


@pytest.mark.parametrize("check", [[PASS], [FAIL], []], ids=["pass", "fail", "none"])
@pytest.mark.parametrize("others", list(itertools.product([[], [ANA]], repeat=2)))
def test_a_block_beats_every_other_list_and_any_check(check, others):
    lists = Lists([ANA], *others)
    assert verdict(lists, *check, f"From: Ana <{ANA}>") is Verdict.FILTER


@pytest.mark.parametrize("position", range(3))
@pytest.mark.parametrize("separate", [True, False])
def test_a_blocked_address_is_found_in_any_position(position, separate):
    senders = ["bo@example.com", "cy@example.com"]
    senders.insert(position, ANA)
    one = [f"From: {', '.join(senders)}"]
    lines = [f"From: {sender}" for sender in senders] if separate else one
    lists = Lists(blocked=[ANA], kept=senders, written_to=senders)
    assert verdict(lists, PASS, *lines) is Verdict.FILTER


# Each is valid (RFC 5322, section 4.4 for the older forms) and is from ana@example.com.
SPELLINGS = {
    "quoted": '"ana"@example.com',
    "comments around": "<(x)ana@example.com(x)>",
    "folded after the name": f"Ana\r\n <{ANA}>",
    "comment before the at sign": "ana(x)@example.com",
    "comment after the at sign": "ana@(x)example.com",
    "spaces around the at sign": "Ana <ana @ example.com>",
    "folded inside the address": "Ana <ana\r\n @example.com>",
    "source route": f"Ana <@example.net:{ANA}>",
}


@pytest.mark.parametrize("value", SPELLINGS.values(), ids=SPELLINGS)
def test_a_blocked_address_is_filtered_however_it_is_validly_written(value):
    raw = mail(PASS, f"From: {value}")
    parsed = message_from_bytes(raw, policy=policy.default)["From"].addresses
    assert [address.addr_spec for address in parsed] == [ANA]  # another reader agrees
    decision = check_lists(Lists(blocked=[ANA]), raw)
    assert decision is not None
    assert decision.verdict is Verdict.FILTER


# Keeping needs one sender and Gmail's pass


@pytest.mark.parametrize("name", ["kept", "written_to"])
@pytest.mark.parametrize("end", ["\r\n", "\n"])
def test_one_proven_sender_is_kept(name, end):
    lists = Lists(**{name: [ANA]})
    assert verdict(lists, PASS, f"From: Ana <{ANA}>", end=end) is Verdict.KEEP


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["Authentication-Results:"],
        [GMAIL + "dmarc=pass"],
        [
            GMAIL
            + "spf=pass smtp.mailfrom=ana@example.com; dkim=pass header.i=@example.com"
        ],
        *[
            [PASS.replace("=pass", f"={result}")]
            for result in ("fail", "none", "temperror", "permerror", "bestguesspass")
        ],
    ],
)
def test_without_a_dmarc_pass_there_is_no_opinion(lines):
    assert verdict(TRUSTED, *lines, f"From: {ANA}") is None


@pytest.mark.parametrize(
    "server",
    [
        "MX.GOOGLE.COM",
        "mx.google.com.example.net",
        "a.mx.google.com",
        "mx.google.co",
        "example.net (mx.google.com)",
        '"mx.google.com"',
        "mx\u3002google.com",
    ],
)
def test_the_server_name_must_be_exact(server):
    line = PASS.replace("mx.google.com", server)
    assert verdict(TRUSTED, line, f"From: {ANA}") is None


@pytest.mark.parametrize(
    "top",
    [
        FAIL,
        GMAIL + "spf=pass",
        "Authentication-Results:",
        PASS.replace("mx.google.com", "mx.example.net"),
        "AUTHENTICATION-RESULTS : mx.google.com; dmarc=fail header.from=example.com",
        "Authentication-Results:\r\n mx.google.com;\r\n\tdmarc=fail",
    ],
)
def test_only_the_topmost_result_is_read(top):
    assert verdict(TRUSTED, top, PASS, f"From: {ANA}") is None
    assert verdict(TRUSTED, top, f"From: {ANA}", PASS) is None


CLAIM = "dmarc=pass header.from=example.com"


@pytest.mark.parametrize(
    "results",
    [
        f"arc=none ({CLAIM})",
        f"arc=none (a (b; {CLAIM}; c) d)",
        f"arc=none (\\); {CLAIM}; )",
        f'arc=none reason="{CLAIM}"',
        f'arc=none reason="\\"; {CLAIM}; \\""',
        f"arc=none reason={CLAIM}",
        f"arc=none x.{CLAIM}",
        "dmarc=fail reason=pass header.from=example.com",
        "dmarc=(pass) fail header.from=example.com",
        "dmarc=pass (header.from=example.com)",
        'dmarc=pass reason="header.from=example.com"',
        "dmarc=pass header.from=example.net (example.com)",
        "dmarc=pass header.from=example.net header.from=example.com",
        "dmarc=pass smtp.mailfrom=example.com",
        # A sender's own envelope address, which Gmail repeats in two places.
        f'spf=pass (google.com: domain of "x); {CLAIM}; (y"@example.net) '
        f'smtp.mailfrom="x); {CLAIM}; (y"@example.net',
    ],
)
def test_a_pass_written_anywhere_else_never_counts(results):
    assert verdict(TRUSTED, GMAIL + results, f"From: {ANA}") is None


@pytest.mark.parametrize(
    "domain",
    ["example.net", "mail.example.com", "com", "xexample.com", "example.com.net", "@"],
)
def test_the_result_must_be_for_the_from_domain(domain):
    line = PASS.replace("example.com", domain)
    assert verdict(TRUSTED, line, f"From: {ANA}") is None


def test_a_pass_for_the_parent_domain_is_not_enough():
    assert verdict(Lists(kept=[SUB]), PASS, f"From: {SUB}") is None


# Addresses are exact


@pytest.mark.parametrize("name", ["blocked", "kept", "written_to"])
@pytest.mark.parametrize(
    ("entry", "same"),
    [
        ("ANA@EXAMPLE.COM", True),
        ("\t ana@example.com \n", True),
        ("a.na@example.com", False),
        ("ana+news@example.com", False),
        ("an@example.com", False),
        ("ana@example.co", False),
        ("ana@mail.example.com", False),
        ("\u0430na@example.com", False),
    ],
)
def test_only_case_and_surrounding_space_are_ignored(name, entry, same):
    lists = Lists(**{name: [entry]})
    assert (verdict(lists, PASS, f"From: <{ANA}>") is not None) is same
    assert (verdict(lists, PASS, "From:  < Ana@Example.COM > ") is not None) is same


def test_dots_and_plus_tags_in_the_email_matter_too():
    for sender in ("a.na@example.com", "ana+news@example.com"):
        for lists in (TRUSTED, Lists(blocked=[ANA])):
            assert verdict(lists, PASS, f"From: {sender}") is None


# Tricks with From


@pytest.mark.parametrize(
    "senders",
    [
        [ANA, EVE],
        [EVE, ANA],
        [ANA, ANA],
        [f"{ANA}, {EVE}"],
        [f"{EVE}, {ANA}"],
        [f"{ANA} <{EVE}>"],
        [f'"{ANA}" <{EVE}>'],
        [f"({ANA}) {EVE}"],
        [f"{EVE} ({ANA})"],
        [f'"<{ANA}>" <{EVE}>'],
        [f'"x\\" <{ANA}>, \\"" <{EVE}>'],
        [f"=?utf-8?q?ana=40example.com?= <{EVE}>"],
        [f"<{EVE}> <{ANA}>"],
        [f"Friends: {ANA}, {EVE};"],
        [f"{EVE}\x00 <{ANA}>"],
        [f"{EVE}\r <{ANA}>"],
        [],
    ],
)
def test_a_sender_that_is_not_clearly_the_trusted_one_is_never_kept(senders):
    # All these are in the domain that passed, so only the From rules can stop them.
    lines = [f"From: {sender}" for sender in senders]
    assert verdict(TRUSTED, PASS, *lines) is None


def test_a_second_sender_after_a_bare_carriage_return_prevents_a_keep():
    assert verdict(TRUSTED, PASS, f"X-A: b\rFrom: {EVE}", f"From: {ANA}") is None


@pytest.mark.parametrize("name", ["Sender", "Reply-To", "Resent-From", "X-From"])
def test_other_headers_never_name_the_sender(name):
    lines = [PASS, f"{name}: {ANA}", f"From: {EVE}"]
    assert verdict(TRUSTED, *lines) is None
    assert verdict(Lists(blocked=[ANA]), *lines) is None


def test_the_body_is_never_read_as_headers():
    raw = mail(f"From: {EVE}") + f"\r\n{PASS}\r\nFrom: {ANA}\r\n".encode()
    assert check_lists(TRUSTED, raw) is None
    assert check_lists(Lists(blocked=[ANA]), raw) is None


# Order


def test_every_order_of_answers_gives_the_first_sure_one():
    answers = [None, *(Decision(v, v.value) for v in Verdict)]
    for size in range(4):
        for row in itertools.product(answers, repeat=size):
            asked = []
            steps = [lambda raw, a=a, asked=asked: asked.append(a) or a for a in row]
            decision = first_sure(*steps)(b"mail")
            sure = [a for a in row if a and a.verdict is not Verdict.UNSURE]
            if sure:
                assert decision is sure[0]
                assert asked == list(row[: row.index(sure[0]) + 1])
            else:
                assert decision.verdict is Verdict.UNSURE
                assert not decision.leaves_inbox
                assert len(asked) == size


# Odd mail


def odd_mail():
    rng = random.Random(11)
    start = f"{PASS}\r\nFrom: ".encode()
    yield from (b"", b"\n", b"\r\n\r\n", b"\x00", b"From", b"From:", b":", b" ", start)
    for charset in ("utf-16", "utf-7", "latin-1", "shift_jis"):
        yield mail(PASS, f"From: J\u00f6 <{ANA}>").decode().encode(charset, "replace")
    for value in (b"\x00", b"\xff\xfe", b"=?no-such?b?!!?=", b"a@" + b"\xed\xa0\x80"):
        yield start + value + b"\r\n\r\n"
        yield PASS.encode() + value + b"\r\nFrom: ana@example.com\r\n\r\n"
    whole = mail(PASS, f"From: Ana <{ANA}>")
    for _ in range(3000):
        raw = bytearray(whole)
        for _ in range(rng.randrange(1, 6)):
            raw[rng.randrange(len(raw))] = rng.choice(b'\0\r\n "()<>@,;:\\\xff=')
        yield bytes(raw)
        yield rng.randbytes(rng.randrange(200))


def test_nothing_raises_and_reasons_are_fixed_text():
    seen = set()
    for lists in (TRUSTED, Lists(blocked=[ANA]), Lists(written_to=[ANA])):
        for raw in odd_mail():
            decision = check_lists(lists, raw)
            if decision is not None:
                seen.add(decision.reason)
    assert seen == REASONS


def test_empty_lists_never_filter_or_keep_anything():
    for raw in odd_mail():
        assert check_lists(Lists(), raw) is None
        decision = FILTERS["lists"](raw)
        assert decision == Decision(Verdict.UNSURE, "no step was sure")
        assert not decision.leaves_inbox


@pytest.mark.parametrize("piece", ["a", "<", '"', "(", "a@b.c,", "\r\n ", "\x00"])
def test_a_very_long_header_is_quick_and_does_not_hide_a_block(piece):
    long = piece * (150_000 // len(piece))  # all together below MAX_HEADERS
    started = time.monotonic()
    lines = [GMAIL + long, f"X-Long: {long}", f"From: {long}", f"From: {ANA}"]
    assert verdict(Lists(blocked=[ANA]), *lines) is Verdict.FILTER
    assert verdict(TRUSTED, *lines) is None
    assert time.monotonic() - started < 10


# Scoring


def test_a_score_counts_only_what_leaves_the_inbox():
    lists = Lists(blocked=[EVE], kept=[ANA])
    senders = {"blocked": EVE, "kept": ANA, "unknown": "bo@example.com"}
    messages = [
        SimpleNamespace(
            id=f"{label}-{name}",
            raw=mail(PASS, f"From: {sender}"),
            label=label,
            source="made-up",
            era="old",
        )
        for label in ("good", "spam")
        for name, sender in senders.items()
    ]
    result = score(messages, first_sure(lambda raw: check_lists(lists, raw)))
    for count in (result.overall.good, result.overall.spam):
        assert (count.scored, count.filtered, count.unsure, count.errors) == (
            3,
            1,
            1,
            0,
        )


def test_a_score_follows_leaves_inbox_and_not_the_verdict(monkeypatch):
    message = SimpleNamespace(id="1", raw=b"", label="good", source="a", era="old")
    monkeypatch.setattr(Decision, "leaves_inbox", property(lambda self: True))
    result = score([message], lambda raw: Decision(Verdict.KEEP, "made up"))
    assert result.overall.good.filtered == 1


# The second signal is a real one, sent while the first is being handled.
TWICE = """
import os, runpy, signal, sys
sys.path.insert(0, {root!r})
from inbox_guard import datasets
from inbox_guard.filters import FILTERS
write, sent = os.write, []

def write_and_interrupt(file, data):
    if data.startswith(b"Stopped") and not sent:
        sent.append(1)
        os.kill(os.getpid(), signal.SIGINT)
    return write(file, data)

def stopped(raw):
    os.write = write_and_interrupt
    try:
        raise ValueError(raw.decode())
    except ValueError:
        os.kill(os.getpid(), signal.SIGINT)

FILTERS["stopped"] = stopped
message = datasets.Message("1", b"From: SECRET@example.com", "good", "made-up", "old")
datasets.load_tuning = lambda root: iter([message])
sys.argv = ["score.py", "stopped"]
runpy.run_path({script!r}, run_name="__main__")
"""


def test_a_second_ctrl_c_shows_no_email_text():
    script = str(ROOT / "scripts" / "score.py")
    program = TWICE.format(root=str(ROOT), script=script)
    command = [sys.executable, "-c", program]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert done.returncode == 130
    assert done.stdout == ""
    assert set(done.stderr.splitlines()) == {
        "Reading the tuning set",
        "Stopped by Ctrl-C",
    }
