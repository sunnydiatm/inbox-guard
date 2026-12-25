import time
from base64 import b64encode

import pytest

from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
from inbox_guard.header_signals import check_headers

HIDDEN = Decision(Verdict.FILTER, "hidden characters inside words")
LOOK_ALIKE = Decision(Verdict.FILTER, "foreign letters posing as Latin ones")

ZERO = "\u200b"  # zero width space
SPLIT = f"In{ZERO}voi{ZERO}ce over{ZERO}due"
FAKE = "p\u0430yp\u0435l"  # with a Cyrillic a and e


def encoded(text, charset="utf-8"):
    return f"=?{charset}?B?{b64encode(text.encode(charset)).decode()}?="


def mail(subject="Hello", sender="Ana <ana@example.com>", *more):
    lines = [f"From: {sender}", "To: bo@example.org", f"Subject: {subject}", *more]
    return "\r\n".join([*lines, "", "Text"]).encode()


@pytest.mark.parametrize("write", [str, encoded])
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (SPLIT, HIDDEN),
        (SPLIT.replace(ZERO, "\u2060"), HIDDEN),
        (SPLIT.replace(ZERO, "\ufeff\u200b"), HIDDEN),
        (f"Your {FAKE} account", LOOK_ALIKE),
        ("A\u03a1\u03a1LE \u0391CC\u039fUNT", LOOK_ALIKE),  # Greek
    ],
)
def test_a_disguised_subject_or_sender_name_is_filtered(text, expected, write):
    assert check_headers(mail(subject=write(text))) == expected
    assert check_headers(mail(sender=f"{write(text)} <eve@example.net>")) == expected


def test_a_lone_look_alike_is_not_a_foreign_word():
    assert check_headers(mail(encoded(f"This is \u0430 {FAKE} email"))) == LOOK_ALIKE


@pytest.mark.parametrize("charset", ["unicode_escape", "raw-unicode-escape"])
def test_text_that_only_describes_a_character_is_not_decoded(charset):
    subject = f"=?{charset}?B?{b64encode(FAKE.encode('unicode_escape')).decode()}?="
    assert check_headers(mail(subject)) is None


def test_a_disguise_in_another_charset_is_found():
    assert check_headers(mail(encoded(FAKE, "windows-1251"))) == LOOK_ALIKE


@pytest.mark.parametrize(
    "text",
    [
        f"Error in Null{ZERO}Pointer{ZERO}Test",  # copied from a web page
        f"{ZERO}Hello {ZERO}there{ZERO}, see {ZERO}you{ZERO}",  # not inside words
        "Don\u00adau\u00addampf\u00adschiff",  # soft hyphens
        "Auf\u200cla\u200cge und Kauf\u200cleute",  # non-joiners in German
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # and in Persian
        "Party \U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466",  # emoji
        "\u0421onference and \u0421ompany",  # one slip on a Russian keyboard
        "\u041f\u0440\u0438\u0432\u0435\u0442, \u0410\u043d\u043d\u0430",  # Russian
        "\u041f\u0440\u0438\u0432\u0435\u0442 from Ana",  # two languages
        "C\u043a\u0438\u0434\u043a\u0430",  # a Russian word with a Latin C
        "\u039a\u03b1\u03bb\u03b7\u03bc\u03ad\u03c1\u03b1",  # Greek
        "PDF\u0430\u0445",  # a Latin word with a Russian ending
        f"\u041a\u043e\u0434 {FAKE}",  # a mixed word in Russian text
        "The \u03b1\u03b2-test at 5 \u03bcm",  # science
        "Caf\u00e9 na\u00efve \u0141\u00f3d\u017a \u0130stanbul",  # accents
        "SALE!!! 50% OFF, OPEN ON SUNDAY",
    ],
)
def test_honest_text_is_left_alone(text):
    assert check_headers(mail(subject=encoded(text))) is None
    assert check_headers(mail(sender=f"{encoded(text)} <ana@example.com>")) is None


@pytest.mark.parametrize("header", ["In-Reply-To", "References"])
def test_a_friend_can_send_on_a_disguised_email(header):
    raw = mail(
        f"Fwd: {SPLIT} {FAKE}", "Ana <ana@example.com>", f"{header}: <1@example.com>"
    )
    assert check_headers(raw) is None


@pytest.mark.parametrize(
    "lines",
    [
        # A script or device that leaves out the Message-ID and the Date
        ["From: scanner@example.com", "Subject: Scan"],
        # A bounce
        ["Return-Path: <>", "From: <MAILER-DAEMON>", "Subject: Undelivered Mail"],
        ["Return-Path: <>", "From: MAILER-DAEMON (Mail Delivery System)"],
        # A small business that answers from Gmail, also to customers in BCC
        [
            "From: Shop <info@example.com>",
            "Reply-To: shop@gmail.com",
            "To: bo@example.org",
        ],
        ["From: Shop <info@example.com>", "Reply-To: shop@gmail.com"],
        # A contact form on a website
        [
            'From: "ana@example.net" <form@example.com>',
            "Reply-To: ana@example.net",
            "Subject: MESSAGE FROM YOUR WEBSITE example.com",
        ],
        # A calendar invite
        ["From: Ana <ana@example.com>", "Content-Type: text/calendar; method=REQUEST"],
        # A newsletter
        [
            "From: News <n@example.com>",
            "List-Unsubscribe: <https://example.com/x>",
            "Precedence: bulk",
        ],
        # A forwarded email that fails the sender check
        [
            "Authentication-Results: mx.google.com; spf=fail; dmarc=fail",
            "From: Ana <ana@example.com>",
        ],
    ],
)
def test_honest_mail_with_unusual_headers_is_left_alone(lines):
    assert check_headers("\n".join([*lines, "", "Text"]).encode()) is None


def test_a_disguise_in_the_body_or_an_address_is_not_a_signal():
    assert check_headers(mail() + f"\r\nSubject: {SPLIT} {FAKE}".encode()) is None
    assert check_headers(mail(sender=f"Ana <{FAKE}@example.com>")) is None


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\n",
        b"\x00\xff\xfe",
        b"Subject",
        b"Subject:",
        b"From: <",
        b"From: <<<>>>\nSubject: \xff\xfe\x80",
        b"Subject: =?utf-8?B?a?=",
        b"Subject: =?utf-8?B?////?=",
        b"Subject: =?no-such-charset?Q?a=ZZ?=",
        b"Subject: =?a\x00b?Q?a?=",
        b"Subject: =?undefined?Q?a?=",
        b"Subject: =?utf-16?B?2AA=?= =?utf-7?Q?+2AA-?=",
        b"From: =?utf-8?Q?=ED=A0=80?= <a@example.com>",
    ],
)
def test_malformed_mail_gives_no_opinion(raw):
    assert check_headers(raw) is None


@pytest.mark.parametrize(
    "part",
    ["=?", "=?utf-8?q?", "=?utf-8?q?a?= ", "=?punycode?q?a-b?= ", "<", ZERO, "a\u0430"],
)
def test_hostile_mail_is_read_quickly(part):
    text = (part * 20_000)[:20_000]  # all together below MAX_HEADERS
    raw = f"From: {text} <a@example.com>\nSubject: {text}\n{text}: x\n\n".encode()
    start = time.perf_counter()
    check_headers(raw)
    assert time.perf_counter() - start < 2


def test_many_headers_are_read_quickly():
    start = time.perf_counter()
    check_headers(b"Subject: a\n b\n" * 14_000)
    assert time.perf_counter() - start < 2


def test_the_registered_filters_use_this_step():
    for name in ("headers", "lists+headers"):
        assert FILTERS[name](mail(FAKE)) == LOOK_ALIKE
        assert FILTERS[name](mail()).verdict is Verdict.UNSURE
