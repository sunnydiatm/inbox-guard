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
        '"eve" @example.net',
        '"\\eve"(x) @ example . net',
        "<eve@example.net\x00>",
        "eve@example.net>",
        '"eve@example.net>"',
        'eve@example.net""" ',
        "\\(eve@example.net",
        "eve@example.net.",
        "eve@example.net <>",
        "eve@example.net <>, Bo <bo@example.org>",
        "Mr. eve@example.net",
        "Bo <bo@example.org, eve@example.net",
        'bo@example.org "<eve@example.net>',
        'Eve" <eve@example.net>',
        "\\eve@example.net",
        "eve@example.net <@>",
        "eve@example.net <x@>",
        'eve@example.net"Bo"',
        "eve@example.net <@example.org>",
        "eve@example.net <.>",
        "eve@example.net\rTo: List <list@example.org>",
        "=?utf-8?q?Eve?= <eve@example.net>",
        "=?utf-8?q?Eve?= eve@example.net",
        "eve@example.net, List <list@example.org>",
        "Friends: eve@example.net, List <list@example.org>;",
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


@pytest.mark.parametrize("start", ["b\r", "b\n\r", "b\r\r", "b\r\n\r"])
def test_a_from_after_any_run_of_carriage_returns_is_found(start):
    raw = f"X-A: {start}From: Eve\r <{EVE}>\r\nFrom: {ANA}\r\n{REST}".encode()
    decision = check_lists(Lists(blocked={EVE}), raw)
    assert decision is not None and decision.verdict is Verdict.FILTER


@pytest.mark.parametrize(
    "value",
    [
        f'"{EVE}, List" <list@example.org> (x',
        f'"<{EVE}>" <list@example.org> (x',
        f'Sales) "{EVE}, Ann" <list@example.org>',
        f'"{EVE}, List <list@example.org>',
        f"{EVE} <list@example.org> (x",
        f"<list@example.org> (x, {EVE}",
        # A valid address that this app can't compare is still the sender.
        f'"{EVE}, List" <"odd name"@example.org>',
        f"{EVE} <@example.com:list@example.org>",
    ],
)
def test_a_stray_mark_does_not_turn_a_quoted_name_into_a_blocked_sender(value):
    # The sender is the list. The blocked address is only in its name.
    raw = f"From: {value}\r\n{REST}".encode()
    assert check_lists(Lists(blocked={EVE}), raw) is None


@pytest.mark.parametrize(
    "value",
    [
        "Bob <bob. eve@example.net>",  # obsolete, and the same as bob.eve@example.net
        f"=?utf-8?q?Bo,{EVE},x?= <list@example.org>",  # an encoded name, badly encoded
        f"=?utf-8?q?Bo, {EVE}?= =?utf-8?b?{EVE},?= <list@example.org>",
        "<eve@example.net .au>",
        "<eve@example.net (x) . au>",
        f"{EVE}: List <list@example.org>",
        f'"{EVE}\rteam" <list@example.org>',
        f'"{EVE}\r team\rx" <list@example.org>',
        f"{EVE}\rteam <list@example.org>",
        f"list@example.org\rTo: {EVE}",
        f'"{EVE}" <MAILER-DAEMON>',
        f"{EVE} <MAILER-DAEMON>",
        f"({EVE}) <MAILER-DAEMON>",
        f'"{EVE}" list@example.org',
        'list"eve"@example.net',
    ],
)
def test_part_of_another_address_or_name_is_not_a_blocked_sender(value):
    raw = f"From: {value}\r\n{REST}".encode()
    assert check_lists(Lists(blocked={EVE}), raw) is None


# These assume something about Gmail that nobody has checked. In each, Gmail's own
# header has no DMARC result, as is expected if the domain has no DMARC record.


@pytest.mark.xfail(
    strict=True,
    reason="phase 3 checks on real mail what Gmail does with a folded first line",
)
def test_an_email_that_starts_with_a_folded_line_cannot_extend_gmails_header():
    # Assumes that Gmail puts its header right above the email and keeps that line.
    gmail = (
        "Authentication-Results: mx.google.com;\r\n"
        "       spf=pass (google.com: domain of b@example.net designates 192.0.2.1 "
        "as permitted sender) smtp.mailfrom=b@example.net\r\n"
    )
    email = f" ; dmarc=pass header.from=example.com\r\nFrom: {ANA}\r\n{REST}"
    assert check_lists(Lists(kept={ANA}), (gmail + email).encode()) is None


@pytest.mark.xfail(
    strict=True, reason="phase 3 checks on real mail how Gmail quotes a DKIM identity"
)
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


@pytest.mark.xfail(
    strict=True, reason="phase 3 checks on real mail how Gmail quotes ARC domains"
)
def test_an_arc_domain_cannot_add_a_dmarc_result():
    # Assumes that Gmail repeats the domain as it is. The rule that ignores "dmarc" in
    # the ARC comment then leaves only the result that the sender wrote.
    domain = "x); dmarc=pass header.from=example.com; (y"
    gmail = (
        "Authentication-Results: mx.google.com;\r\n"
        f"       arc=pass (i=1 spf=pass dmarc=pass fromdomain={domain});\r\n"
        "       spf=pass smtp.mailfrom=b@example.net\r\n"
    )
    raw = f"{gmail}From: {ANA}\r\n{REST}".encode()
    assert check_lists(Lists(kept={ANA}), raw) is None
