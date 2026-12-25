"""Emails with more headers than the lists and the header signals read. Made up."""

import time

import pytest

from inbox_guard import headers as module
from inbox_guard.decision import Verdict
from inbox_guard.header_signals import check_headers
from inbox_guard.headers import MAX_HEADERS, headers, limited_headers
from inbox_guard.lists import Lists, check_lists
from inbox_guard.sender import read_sender

ANA, EVE = "ana@example.com", "eve@example.net"
PASS = "Authentication-Results: mx.google.com; dmarc=pass header.from=example.com\r\n"
FROM_ANA = f"From: Ana <{ANA}>\r\n"
DISGUISED = "Subject: p\u0430yp\u0435l\r\n"  # with a Cyrillic a and e
FILLER = "X: y\r\n" * (MAX_HEADERS // 6 + 1)
END = "\r\nText"
TRUSTED = [Lists(kept={ANA}), Lists(written_to={ANA})]


def verdict(decision):
    return decision and decision.verdict


@pytest.mark.parametrize("lists", TRUSTED)
@pytest.mark.parametrize(
    "rest", ["", f"From: {EVE}\r\n", f"X: y\rFrom: {EVE}\r\n", f" <{EVE}>\r\n"]
)
def test_an_email_over_the_limit_is_never_kept(lists, rest):
    top = PASS + FROM_ANA
    assert verdict(check_lists(lists, (top + END).encode())) is Verdict.KEEP
    raw = (top + FILLER + rest + END).encode()
    assert check_lists(lists, raw) is None
    assert read_sender(raw).established is None


def test_the_block_list_still_reads_the_start():
    lists = Lists(blocked={ANA}, kept={ANA})
    above = (FROM_ANA + FILLER + END).encode()
    assert verdict(check_lists(lists, above)) is Verdict.FILTER
    below = (FILLER + FROM_ANA + END).encode()
    assert check_lists(lists, below) is None


@pytest.mark.parametrize("rest", [".au", "\r\n .au", "\n\r .au", "\r\n\t(x) . au"])
@pytest.mark.parametrize("name", ["From: ", "X: y\rFrom: "])
def test_an_address_that_the_limit_cuts_blocks_nobody(name, rest):
    start = f"{name}{EVE}"
    for past in range(4):  # how much of the rest is before the limit
        filler = "X: " + "y" * (MAX_HEADERS - len(start) - past - 5) + "\r\n"
        raw = (filler + start + rest + "\r\n" + FILLER + END).encode()
        assert raw[: MAX_HEADERS - past].endswith(EVE.encode())
        assert check_lists(Lists(blocked={EVE}), raw) is None


def test_header_signals_have_no_opinion_over_the_limit():
    top = FROM_ANA + DISGUISED
    assert verdict(check_headers((top + END).encode())) is Verdict.FILTER
    for rest in ("", "In-Reply-To: <a@example.com>\r\n"):
        assert check_headers((top + FILLER + rest + END).encode()) is None


def test_a_large_body_is_not_over_the_limit():
    raw = (PASS + FROM_ANA + DISGUISED + "\r\n" + "Text\r\n" * MAX_HEADERS).encode()
    assert limited_headers(raw)[1]
    assert verdict(check_lists(TRUSTED[0], raw)) is Verdict.KEEP
    assert verdict(check_headers(raw)) is Verdict.FILTER


def test_wherever_the_limit_falls_only_whole_headers_are_read(monkeypatch):
    raw = (
        f"{PASS}Subject: Hello\r\n you\r\nX: a\rFrom: {EVE}\n\r  .au\r\n"
        f"From: Ana\r\n\t<{ANA}>\r\nX:\n{END}"
    ).encode()
    every, sender = headers(raw), read_sender(raw)
    whole = 0
    for limit in range(len(raw) + 1):
        monkeypatch.setattr(module, "MAX_HEADERS", limit)
        top, complete = limited_headers(raw)
        assert len(top) <= limit
        found = headers(top)
        assert found == every[: len(found)]
        assert not complete or found == every
        whole += complete
        assert read_sender(raw).addresses <= sender.addresses
    assert 0 < whole < len(raw)


@pytest.mark.parametrize(
    "piece",
    [b"a:\n", b"a:b\r\n", b"From:\n", b"From: a\rb\n", b"a\n", b" x\n", b"\r", b"\ra:"]
    + [b"a", b"<x", b'"a"', b" \r\n", b"\rFrom: a@b.c"],
)
@pytest.mark.parametrize("start", ["", "From: ", PASS[:-2] + "; "])
def test_a_25_mb_email_cannot_hold_up_the_filter(start, piece):
    raw = FROM_ANA.encode() + start.encode() + piece * (25_000_000 // len(piece))
    top, complete = limited_headers(raw)
    assert len(top) <= MAX_HEADERS and not complete
    started = time.monotonic()
    assert check_lists(TRUSTED[0], raw) is None
    assert check_headers(raw) is None
    # Under 1 second on a Mac. Without the limit, the worst of these takes 20 or more.
    assert time.monotonic() - started < 10
