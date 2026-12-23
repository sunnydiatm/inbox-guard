"""Attacks on the lists step that worked. All mail is made up."""

import pytest

from inbox_guard.decision import Verdict
from inbox_guard.lists import Lists, check_lists

ANA, EVE = "ana@example.com", "eve@example.net"
REST = "Subject: Hello\r\n\r\nText"


@pytest.mark.parametrize(
    "value",
    [
        # RFC 5322 allows space and comments around both parts of an address.
        "Eve <eve@ example.net>",
        "Eve <eve@\r\n example.net>",
        "eve (x)@example.net",
        "Eve <eve@(x)example.net>",
        # Obsolete, but RFC 5322 section 4.4 says that readers must accept it.
        "<@example.org:eve@example.net>",
        "<@example.org,@example.com:eve@example.net>",
        # Malformed: a stray mark after the address makes the reader lose it.
        '<"eve"@example.net> (',
    ],
)
def test_a_blocked_sender_cannot_hide_in_an_oddly_written_address(value):
    raw = f"From: {value}\r\n{REST}".encode()
    decision = check_lists(Lists(blocked={EVE}), raw)
    assert decision is not None and decision.verdict is Verdict.FILTER


def test_a_blocked_sender_cannot_hide_behind_a_bare_carriage_return():
    raw = f"X-A: b\rFrom: {EVE}\r\n{REST}".encode()
    decision = check_lists(Lists(blocked={EVE}), raw)
    assert decision is not None and decision.verdict is Verdict.FILTER


def test_a_stray_mark_does_not_turn_a_quoted_name_into_a_blocked_sender():
    # The sender is the list. The blocked address is only in its quoted name.
    raw = f'From: "{EVE}, List" <list@example.org> (x\r\n{REST}'.encode()
    assert check_lists(Lists(blocked={EVE}), raw) is None


# These two assume something about Gmail that nobody has checked. In both, Gmail's own
# header has no DMARC result, as is expected if the domain has no DMARC record.


def test_an_email_that_starts_with_a_folded_line_cannot_extend_gmails_header():
    # Assumes that Gmail puts its header right above the email and keeps that line.
    gmail = (
        "Authentication-Results: mx.google.com;\r\n"
        "       spf=pass (google.com: domain of b@example.net designates 192.0.2.1 "
        "as permitted sender) smtp.mailfrom=b@example.net\r\n"
    )
    email = f" ; dmarc=pass header.from=example.com\r\nFrom: {ANA}\r\n{REST}"
    assert check_lists(Lists(kept={ANA}), (gmail + email).encode()) is None


def test_a_dkim_identity_cannot_add_a_dmarc_result():
    # Assumes that Gmail repeats the local part of the identity without quotes.
    identity = "a; dmarc=pass header.from=example.com; b@example.net"
    gmail = (
        "Authentication-Results: mx.google.com;\r\n"
        f"       dkim=pass header.i={identity} header.s=s header.b=Ab12;\r\n"
        "       spf=pass smtp.mailfrom=b@example.net\r\n"
    )
    raw = f"{gmail}From: {ANA}\r\n{REST}".encode()
    assert check_lists(Lists(kept={ANA}), raw) is None
