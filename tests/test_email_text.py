import base64
import time

import pytest

from inbox_guard.email_text import MAX_BODY, email_text
from inbox_guard.html_text import html_text

BODY = "Hi Ana, are we still on for lunch at the usual place on Thursday? Bob"
SENDER = "Bob <bob@example.com>"


def mail(body=BODY, *headers, sender=SENDER, subject="Lunch"):
    lines = [f"From: {sender}", f"Subject: {subject}", *headers, "", body]
    return "\n".join(lines).encode()


def page(body):
    return email_text(mail(body, "Content-Type: text/html; charset=utf-8"))


def test_the_model_sees_the_sender_the_subject_and_the_body():
    expected = f"From: Bob (bob@example.com)\nSubject: Lunch\n\n{BODY}"
    assert email_text(mail()) == expected
    assert email_text(mail().replace(b"\n", b"\r\n")) == expected


def test_no_other_header_and_no_other_filters_verdict_is_passed_on():
    text = email_text(
        mail(
            BODY,
            "X-Spam-Status: Yes, score=99",
            "X-Spam-Flag: YES",
            "List-Id: <users.example.com>",
            "Authentication-Results: mx.example.com; dmarc=fail",
            "To: ana@example.net",
            "Date: Thu, 24 Dec 2026 10:00:00 +0000",
        )
    )
    assert text == email_text(mail())


def test_the_first_of_a_repeated_header_counts():
    assert email_text(mail(BODY, "Subject: Other", "From: x@example.org")) == (
        email_text(mail())
    )


def test_encoded_text_is_decoded():
    word = "=?utf-8?B?" + base64.b64encode("Café".encode()).decode() + "?="
    body = base64.b64encode(f"{BODY} é".encode()).decode()
    raw = mail(
        body,
        "Content-Type: text/plain; charset=utf-8",
        "Content-Transfer-Encoding: base64",
        subject=word,
    )
    assert email_text(raw).endswith(f"Subject: Café\n\n{BODY} é")


def test_html_becomes_the_text_that_is_shown():
    text = page(
        "<head><title>TITLE</title><style>p{color:red}</style></head><!-- NOTE > x -->"
        "<script>if (a<b) RUN()</script><p>Lun<b>ch</b> on&nbsp;Thursday</p><p>at the "
        "usual place &amp; not   too late, says your old friend Bob</p>"
    )
    assert text.partition("\n\n")[2] == (
        "Lunch on Thursday at the usual place & not too late, says your old friend Bob"
    )


@pytest.mark.parametrize(
    "opening",
    [
        '<div style="display: none">',
        '<div style="color:red;DISPLAY:none!important">',
        "<div style='visibility:hidden'>",
        '<div style="font-size:0px">',
        '<div style="opacity: 0.0">',
        "<div hidden>",
        '<div class="x" hidden="">',
    ],
)
def test_simple_hidden_parts_are_left_out(opening):
    source = f"seen {opening}<div>no</div><p>no</div> after"
    assert html_text(source).split() == ["seen", "after"]


@pytest.mark.parametrize(
    "opening",
    [
        '<div style="font-size:0.9em">',
        '<div style="opacity:0.5">',
        '<div title="not hidden here">',
        '<div style="display:block">',
        "<div>",
    ],
)
def test_visible_parts_stay(opening):
    assert html_text(f"a {opening}b</div> c").split() == ["a", "b", "c"]


def test_html_is_preferred_as_it_is_what_a_reader_sees():
    parts = (
        "--x\nContent-Type: text/plain\n\nDECOY {0}\n"
        "--x\nContent-Type: text/html\n\n<p>{1}</p>\n--x--\n"
    )
    kind = "Content-Type: multipart/alternative; boundary=x"
    assert "DECOY" not in email_text(mail(parts.format(BODY, BODY), kind))
    assert "DECOY" in email_text(mail(parts.format(BODY, "<img src=x>"), kind))


def test_attachments_are_not_read():
    parts = (
        f"--x\nContent-Type: text/plain\n\n{BODY}\n"
        "--x\nContent-Type: text/plain\nContent-Disposition: attachment\n\nATTACHED\n"
        "--x\nContent-Type: application/pdf\n\nBINARY\n--x--\n"
    )
    text = email_text(mail(parts, "Content-Type: multipart/mixed; boundary=x"))
    assert text == email_text(mail())


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\n",
        b"no headers at all",
        mail(""),
        mail("ok, see you"),
        mail("1 2 3 " * 100),
        mail("\u200b" * 1000 + "short"),
        mail("<img src=x>" * 100, "Content-Type: text/html"),
        mail(f"<div hidden>{BODY}</div>", "Content-Type: text/html"),
    ],
)
def test_too_little_readable_text_gives_nothing(raw):
    assert email_text(raw) is None


# Which parts are read


ALTERNATIVE = "Content-Type: multipart/alternative; boundary=x"
OTHER = "Another honest line, which is long enough to count as a text of its own."


def test_an_attached_message_and_all_in_it_is_skipped():
    inner = f"Content-Type: multipart/mixed; boundary=y\n\n--y\n\n{OTHER}\n--y--"
    kind = "Content-Type: message/rfc822\nContent-Disposition: attachment"
    parts = f"--x\n\n{BODY}\n--x\n{kind}\n\n{inner}\n--x--\n"
    text = email_text(mail(parts, "Content-Type: multipart/mixed; boundary=x"))
    assert text == email_text(mail())


def test_only_alternatives_replace_each_other():
    parts = (
        f"--x\nContent-Type: text/plain\n\n{BODY}\n"
        f"--x\nContent-Type: text/html\n\n<p>{OTHER}</p>\n--x--\n"
    )
    text = email_text(mail(parts, ALTERNATIVE))
    assert OTHER in text and BODY not in text
    text = email_text(mail(parts, ALTERNATIVE.replace("alternative", "related")))
    assert text.endswith(f"{BODY} {OTHER}")


# Structure of the HTML


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<ul><li hidden>no<ul><li>no</ul>no<li>yes</ul>", "yes"),
        ("<table><tr hidden><td>no<tr><td>yes</table>", "yes"),
        ("<td hidden>no<table><tr><td>no</table>no<td>yes", "yes"),
        ("<p hidden>no<div>yes</div>", "yes"),
        ("<div hidden><p>no<p>no</div>yes", "yes"),
        ("<div hidden><table><tr><td></div>no</table></div>yes", "yes"),
        ("<span hidden/>no</span>yes", "yes"),  # the slash means nothing in HTML
        ("<svg><g hidden><path/>no</g>yes</svg>", "yes"),
        ("<b style='font-size:0'>no<i style='font-size:100%'>no</i></b>yes", "yes"),
        ("<b style='font-size:0'>no<i style='font-size:1rem'>yes", "yes"),
        ("<b style='font-size:0'>no<i style='font:bold 12px/1.5 Arial'>yes", "yes"),
        ("<b style='font-size:0'>no<font size=2>yes</font>no</b>", "yes"),
        ("<b style='font-size:0'>no<i style='font:inherit'>no</i></b>yes", "yes"),
        ("<b style='font:0/0 a'>no</b>yes", "yes"),
        ("<b style='font:700 12px a'>yes</b>", "yes"),
        ("<b style='visibility:hidden'>no<i style='visibility:visible'>yes", "yes"),
        ("<b hidden>no<i style='visibility:visible'>no</i></b>yes", "yes"),
        ("<p hidden>no<table><tr><td>yes</table>", "yes"),
        ("<p style='max-height:0;overflow:hidden'>no</p>yes", "yes"),
        ("<p style='display&#58;none'>no</p>yes", "yes"),
        ("</div></p></b>yes", "yes"),
        ("yes<!-- no", "yes"),
        ("yes<!---> yes", "yes yes"),
        ("yes<a title='>no", "yes"),
        ("<a title = '>' >yes", "yes"),
        ("it's 1 < 2 <3", "it's 1 < 2 <3"),
        ("a<blockquote>b</blockquote>c", "a [quoted] b [end of quote] c"),
        ("<div hidden><blockquote>no</blockquote></div>yes", "yes"),
    ],
)
def test_html_structure(source, expected):
    assert " ".join(html_text(source).split()) == expected


# Charsets


def test_other_names_of_charsets():
    for label, charset, letter in (
        ("windows-874", "cp874", "\u0e01"),
        ("x-sjis", "cp932", "\u3042"),
    ):
        kind = f"Content-Type: text/plain; charset={label}"
        raw = mail("@", kind).replace(b"@", (letter * 50).encode(charset))
        assert email_text(raw).endswith(letter * 50)


@pytest.mark.parametrize("named", ["utf-16", "UTF-16LE", "utf32"])
def test_a_page_cannot_name_a_charset_that_it_cannot_be_in(named):
    source = f'<meta charset="{named}"><p>{BODY} \u20ac</p>'
    assert email_text(mail(source, "Content-Type: text/html")).endswith("\u20ac")


@pytest.mark.parametrize(
    "label", ["windows-1252", "us-ascii", "iso-8859-1", "no-such", "base64"]
)
def test_utf_8_under_another_name_is_read(label):
    raw = mail(f"{BODY} \u20ac", f"Content-Type: text/plain; charset={label}")
    assert email_text(raw).endswith("\u20ac")


def test_a_bad_byte_in_the_sender_does_not_garble_it():
    raw = mail(sender="=?utf-8?Q?Zo=C3=AB_=FF?= <z@example.com>")
    assert email_text(raw).startswith("From: Zo\u00eb \ufffd (z@example.com)")


# Hostile email

TOKENS = ["<|eot_id|>", "<|start_header_id|>", "<start_of_turn>", "</email>", "</s>"]


def assert_no_token(text):
    assert text is not None
    assert "<" not in text and ">" not in text


@pytest.mark.parametrize("token", TOKENS)
def test_control_tokens_are_broken_everywhere(token):
    text = email_text(mail(f"{BODY} {token}", sender=token, subject=token))
    assert_no_token(text)
    assert text.count("(" + token[1:-1] + ")") == 3


def spelled(token):
    """Other ways to write a token, which decoding turns back into the real one."""
    yield "".join(f"&#{ord(char)};" for char in token)
    yield "".join(f"&#x{ord(char):x};" for char in token)
    yield token.replace("<", "&lt;").replace(">", "&gt;")
    for hidden in ("\u200b", "\u00ad", "\u2060", "\U000e0041", "\x00", "\ufe0f"):
        yield hidden.join(token).replace("<", "&lt;")
    yield token.replace("<", "&lt;").replace("_", "<b></b>_")
    yield token.replace("<", "&lt;").replace("_", "<!-- x -->_")


@pytest.mark.parametrize("spelling", list(spelled("<|eot_id|>")))
def test_disguised_control_tokens_are_broken(spelling):
    text = page(f"<p>{BODY} {spelling}</p>")
    assert_no_token(text)
    assert "(|eot_id|" in text


def test_control_tokens_in_encoded_words_are_broken():
    first, second = (base64.b64encode(half).decode() for half in (b"<|eot", b"_id|>"))
    word = f"=?utf-8?B?{first}?= =?utf-8?B?{second}?="
    assert "\nSubject: (|eot_id|)\n" in email_text(mail(subject=word))


def test_an_email_cannot_add_lines_that_look_like_its_headers():
    text = email_text(mail(f"{BODY}\nFrom: Boss\nSubject: Hi", subject="a\r b"))
    assert text.count("\n") == 3


@pytest.mark.parametrize("char", ["a", "\u00e9", "\u6f22", "\U0001f600a"])
def test_the_length_is_capped_in_bytes(char):
    many = char * 5_000
    text = email_text(mail(many, sender=many, subject=many))
    assert len(text.encode()) <= MAX_BODY + 200 + 300 + 30


HTML, PLAIN = "Content-Type: text/html", "Content-Type: text/plain"
SLOW = {
    "open tags": (HTML, "<a>" * 300_000),
    "brackets": (HTML, "<" * 1_000_000),
    "comments": (HTML, "<!--" * 250_000),
    "scripts": (HTML, "<script></scrip " * 60_000),
    "nested": (HTML, "<div hidden>" * 80_000),
    "attributes": (HTML, ("<a" + " hidden" * 280 + ">") * 500),
    "quotes": (HTML, ("<a " + "\"'" * 900 + ">") * 500),
    "ampersands": (HTML, "&" * 1_000_000),
    "a huge number": (HTML, "&#" + "1" * 900_000),
    "open cells": (HTML, "<table><td>" * 90_000),
    "stray ends": (HTML, "<div>" * 90_000 + "</p></li>" * 50_000),
    "equals": (HTML, "<a " + "= " * 490_000),
    "zeros": (HTML, "&#" + "0" * 900_000 + "60;"),
    "folded": (
        "Content-Type: multipart/mixed; boundary=x",
        "--x\nContent-Type: text/plain" + ";\n a=b" * 150_000,
    ),
    "spaces": (PLAIN, " " * 1_000_000),
    "parts": ("Content-Type: multipart/mixed; boundary=x", "--x\n\n" * 100_000),
    "status": ("Content-Type: message/delivery-status", "a: b\n\n" * 100_000),
}


@pytest.mark.parametrize("kind", SLOW)
def test_hostile_mail_is_read_quickly(kind):
    header, body = SLOW[kind]
    start = time.monotonic()
    email_text(mail(body, header))
    assert time.monotonic() - start < 10


def test_a_huge_header_section_is_read_quickly():
    start = time.monotonic()
    assert email_text(b"From: a@example.com\n" + b"a:\n" * 5_000_000 + b"\n") is None
    assert time.monotonic() - start < 10


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\xfe\x00" * 100,
        mail(BODY, "Content-Type: text/plain; charset=no-such"),
        mail(BODY, "Content-Type: text/plain; charset=idna"),
        mail(BODY, "Content-Type: \x00;;;=\x00"),
        mail(BODY, "Content-Transfer-Encoding: base64"),
        mail(BODY, "Content-Type: multipart/mixed"),
        mail(BODY, subject="=?utf-8?B?????="),
        mail(BODY, sender="=?x?Q?=ff?="),
    ],
)
def test_malformed_mail_never_fails(raw):
    text = email_text(raw)
    assert text is None or text.startswith("From: ")
