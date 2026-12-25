"""Attacks on the limit for large emails. All made up."""

import random
import time

import pytest

from inbox_guard import headers as module
from inbox_guard import sender
from inbox_guard.header_signals import check_headers
from inbox_guard.headers import MAX_HEADERS, limited_headers
from inbox_guard.lists import Lists, check_lists
from inbox_guard.sender import read_sender

LETTERS = [chr(code) for code in range(0x3B1, 0x3C9)] + [
    chr(code) for code in range(0x430, 0x450)
]


def _domains(letters_each: int) -> str:
    """Different international domains, just under the limit together."""
    pick = random.Random(1)
    size = 2 * letters_each + 3
    return ",".join(
        "a@" + "".join(pick.sample(LETTERS, letters_each))
        for _ in range((MAX_HEADERS - 1_000) // size)
    )


# The CR gives the block list two readings of the same addresses.
@pytest.mark.parametrize("start", ["From: ", "From: )\rFrom: "])
@pytest.mark.parametrize("letters_each", [5, 20, 50])
def test_many_international_domains_are_read_quickly(start, letters_each):
    raw = f"{start}{_domains(letters_each)}\r\n\r\nText".encode()
    assert limited_headers(raw)[1]
    started = time.process_time()
    assert check_lists(Lists(), raw) is None
    assert check_headers(raw) is None
    # Under 1 second on a Mac.
    assert time.process_time() - started < 5


def test_each_part_of_a_domain_is_converted_once(monkeypatch):
    # Checks the cause, as a time limit has to be loose on a slow computer.
    converted = []
    convert = sender._ascii_label
    monkeypatch.setattr(
        sender, "_ascii_label", lambda label: converted.append(label) or convert(label)
    )
    # The space gives two readings of the domain, and the CR two of the whole value.
    raw = (
        "From: )\rFrom: ana@\u03b1\u03b2 .example, eve@\u03b1\u03b2.example\r\n\r\nText"
    )
    assert len(read_sender(raw.encode()).addresses) == 3
    assert converted.count("\u03b1\u03b2") == 1


PIECES = ["From: ", "ana@example.com", "<eve@example.net>", '"', "(", ")", ",", " "]
PIECES += ["\r\n", "\r\n", "\n", "\r", "\r\n ", "\n\r ", ".au", "X: y", "\r\n\r\n"]


def test_a_cut_never_adds_an_address_or_a_sender(monkeypatch):
    pick = random.Random(1)
    cuts = 0
    for _ in range(3_000):
        raw = "".join(pick.choices(PIECES, k=pick.randrange(20))).encode()
        monkeypatch.setattr(module, "MAX_HEADERS", MAX_HEADERS)
        whole = read_sender(raw)
        monkeypatch.setattr(module, "MAX_HEADERS", pick.randrange(len(raw) + 1))
        cut = read_sender(raw)
        if limited_headers(raw)[1]:
            assert cut == whole
        else:
            cuts += 1
            assert cut.addresses <= whole.addresses
            assert cut.established is None and not cut.passed_dmarc
    assert cuts > 500
