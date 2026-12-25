"""Checks what the model sees of an email against the requirements. All mail is made up.

Losing or garbling honest mail counts as a failure here, because the model would then
judge something that the sender didn't write.
"""

import base64
import quopri
import time

import pytest

from inbox_guard.email_text import email_text

BODY = "Hi Ana, are we still on for lunch at the usual place on Thursday? Bob"
FOOTER = "You get this email because you signed up at our made-up example shop."
HTML = "Content-Type: text/html; charset=utf-8"
MIXED = "Content-Type: multipart/mixed; boundary=x"


def mail(body, *headers, sender=b"Bob <bob@example.com>", subject=b"Lunch"):
    body = body if isinstance(body, bytes) else body.encode()
    lines = [b"From: " + sender, b"Subject: " + subject]
    return b"\n".join([*lines, *(line.encode() for line in headers), b"", body])


def body_of(raw):
    text = email_text(raw)
    assert text is not None, "nothing readable was found"
    return text.split("\n\n", 1)[1]


def page(source):
    return body_of(mail(source, HTML))


def multipart(*parts):
    made = "".join(f"--x\n{header}\n\n{body}\n" for header, body in parts)
    return made + "--x--\n"


# Only From, Subject and body


def test_only_from_subject_and_body_are_shown():
    other = [
        "To: OTHER <other@example.net>",
        "Reply-To: OTHER@example.net",
        "X-Spam-Status: OTHER",
        "X-Gmail-Labels: OTHER",
        "Received: from OTHER.example.org",
        "X-Folded: OTHER\n Subject: OTHER",
    ]
    text = email_text(mail(BODY, *other))
    assert text == f"From: Bob (bob@example.com)\nSubject: Lunch\n\n{BODY}"


def test_headers_of_the_parts_are_not_shown():
    raw = mail(multipart(("X-Spam-Flag: OTHER\nContent-Type: text/plain", BODY)), MIXED)
    assert body_of(raw) == BODY


@pytest.mark.parametrize("missing", ["From", "Subject", "both"])
def test_a_missing_header_does_not_lose_the_body(missing):
    lines = {"From": "bob@example.com", "Subject": "Lunch"}
    kept = [f"{k}: {v}" for k, v in lines.items() if missing not in (k, "both")]
    raw = "\n".join([*(kept or ["X-Other: 1"]), "", BODY]).encode()
    assert body_of(raw) == BODY


# Languages, charsets and transfer encodings

CHINESE = (
    "你好，小明。我们星期四中午还在老地方一起吃午饭吗？如果你想改到星期五，"
    "请早一点告诉我。我已经订好了位子，不见不散。"
)
JAPANESE = (
    "お世話になっております。木曜日の昼食の件ですが、いつもの場所でよろしいでしょうか。"
    "ご都合が悪い場合はご連絡ください。"
)
KOREAN = (
    "안녕하세요 안나 씨, 목요일 점심 약속 아직 유효한가요? 늘 가던 곳에서 만나요. "
    "금요일이 더 좋으면 알려 주세요. 감사합니다"
)
RUSSIAN = "Привет, Анна! Мы обедаем в четверг на старом месте? Напиши мне. Борис"
HEBREW = "שלום אנה, האם אנחנו עדיין נפגשים לארוחת צהריים ביום חמישי במקום הרגיל"
ARABIC = "مرحبا آنا، هل ما زلنا نلتقي لتناول الغداء يوم الخميس في المكان المعتاد"
GREEK = "Γεια σου Άννα, θα φάμε μαζί την Πέμπτη στο γνωστό μέρος; Γράψε μου. Μπάμπης"
TURKISH = "Merhaba Ayşe, perşembe günü her zamanki yerde öğle yemeği yiyor muyuz? Işık"

LANGUAGES = [
    (CHINESE, "utf-8"),
    (CHINESE, "gb2312"),
    (CHINESE, "gb18030"),
    (JAPANESE, "iso-2022-jp"),
    (JAPANESE, "shift_jis"),
    (JAPANESE, "euc-jp"),
    (KOREAN, "euc-kr"),
    (KOREAN, "ks_c_5601-1987"),
    (RUSSIAN, "koi8-r"),
    (RUSSIAN, "windows-1251"),
    (HEBREW, "iso-8859-8-i"),
    (ARABIC, "windows-1256"),
    (GREEK, "iso-8859-7"),
    (TURKISH, "iso-8859-9"),
    (RUSSIAN, "utf-16"),
]


@pytest.mark.parametrize("encoding", ["8bit", "base64", "quoted-printable"])
@pytest.mark.parametrize(("text", "charset"), LANGUAGES)
def test_honest_mail_is_readable_in_any_language(text, charset, encoding):
    if charset == "utf-16" and encoding == "8bit":
        pytest.skip("not a valid email")
    data = text.encode("iso-8859-8" if charset == "iso-8859-8-i" else charset)
    if encoding == "base64":
        data = base64.encodebytes(data)
    elif encoding == "quoted-printable":
        data = quopri.encodestring(data)
    kind = f"Content-Type: text/plain; charset={charset}"
    raw = mail(data, kind, f"Content-Transfer-Encoding: {encoding}")
    assert body_of(raw) == text


@pytest.mark.parametrize(
    ("data", "charset", "expected"),
    [
        ((CHINESE + "朱镕基").encode("gbk"), "gb2312", CHINESE + "朱镕基"),
        ((KOREAN + "펲시").encode("cp949"), "euc-kr", KOREAN + "펲시"),
        ((JAPANESE + "①").encode("cp932"), "shift_jis", JAPANESE + "①"),
        (
            JAPANESE.encode("iso-2022-jp") + b"\x1b$B-!\x1b(B",
            "iso-2022-jp",
            JAPANESE + "①",
        ),
    ],
    ids=["gbk", "cp949", "cp932", "iso-2022-jp"],
)
def test_a_charset_label_that_is_slightly_too_narrow(data, charset, expected):
    """Mail programs write these every day, and other programs read them."""
    text = body_of(mail(data, f"Content-Type: text/plain; charset={charset}"))
    # The extra character may be lost, but not the rest of the email.
    assert text.startswith(expected[:20])


def test_windows_punctuation_in_mail_labelled_latin_1():
    data = b"We could meet today\x97or Friday. " + BODY.encode()
    text = body_of(mail(data, "Content-Type: text/plain; charset=iso-8859-1"))
    assert "todayor" not in text


def test_one_broken_byte_does_not_garble_the_whole_email():
    data = RUSSIAN.encode() + b" \xff"
    text = body_of(mail(data, "Content-Type: text/plain; charset=utf-8"))
    assert text.startswith(RUSSIAN)


def test_a_charset_that_only_the_html_names():
    source = (
        '<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">'
        f"<p>{RUSSIAN}</p>"
    )
    raw = mail(source.encode("windows-1251"), "Content-Type: text/html")
    assert body_of(raw) == RUSSIAN


def test_encoded_sender_and_subject_are_decoded():
    word = base64.b64encode("Обед".encode("koi8-r"))
    encoded = b"=?koi8-r?B?" + word + b"?="
    text = email_text(mail(BODY, sender=encoded + b" <b@example.com>", subject=encoded))
    assert text.startswith("From: Обед (b@example.com)\nSubject: Обед\n\n")


# MIME layouts

PAGE = f"<html><body><p>{BODY}</p></body></html>"
PLAIN = ("Content-Type: text/plain; charset=utf-8", BODY)


@pytest.mark.parametrize(
    "raw",
    [
        mail(BODY),
        mail(PAGE, HTML),
        mail(PAGE, "content-type: TEXT/HTML"),
        mail(multipart(PLAIN), MIXED),
        mail(multipart(PLAIN, (HTML, PAGE)), MIXED.replace("mixed", "alternative")),
        mail(multipart(PLAIN).removesuffix("--x--\n"), MIXED),
        mail("Preamble\n" + multipart(PLAIN) + "epilogue", MIXED),
        mail(multipart(PLAIN), 'Content-Type: multipart/mixed;\n\tboundary="x"'),
        mail(multipart(PLAIN, ("Content-Type: image/png", "xx")), MIXED),
        mail(
            multipart(PLAIN, ("Content-Type: application/pgp-signature", "xx")),
            "Content-Type: multipart/signed; boundary=x",
        ),
        mail(multipart(PLAIN), MIXED).replace(b"\n", b"\r\n"),
    ],
)
def test_common_layouts(raw):
    assert body_of(raw) == BODY


def test_nested_parts_are_read():
    inner = multipart(PLAIN, (HTML, PAGE)).replace("--x", "--y")
    kind = "Content-Type: multipart/alternative; boundary=y"
    assert body_of(mail(multipart((kind, inner)), MIXED)) == BODY


@pytest.mark.parametrize("order", [1, -1])
def test_a_message_with_a_html_footer_keeps_its_own_text(order):
    """Mailing lists and virus scanners add a footer as a part of its own."""
    parts = [PLAIN, (HTML, f"<p>{FOOTER}</p>")][::order]
    assert BODY in body_of(mail(multipart(*parts), MIXED))


def test_a_message_forwarded_with_a_note_is_not_read_as_the_senders_own_words():
    """Only the note is. A scam must not be shown to the model under a friend's name."""
    note = (HTML, "<p>Please read the message below, I think that it matters a lot</p>")
    inner = ("Content-Type: message/rfc822", f"From: a@example.org\n\n{BODY}")
    text = body_of(mail(multipart(note, inner), MIXED))
    assert text == "Please read the message below, I think that it matters a lot"


# HTML


def test_code_and_simply_hidden_parts_are_left_out():
    text = page(
        "<style>NOPE</style><script>'<p>NOPE</p>'</script><!-- NOPE -->"
        "<div style='display:none'>NOPE <b>NOPE</b></div><span hidden>NOPE</span>"
        f"<p>{BODY}</p>"
    )
    assert text == BODY


def test_newsletter_cells_without_a_font_size_are_shown():
    """MJML, a common newsletter tool, puts font-size:0 around every column, against
    gaps. The text inside sets its own size, so a reader sees all of it."""
    text = page(
        '<table><tr><td style="direction:ltr;font-size:0px;padding:20px 0">'
        f'<div style="font-size:13px;line-height:1">{BODY}</div></td></tr></table>'
        f"<p>{FOOTER}</p>"
    )
    assert BODY in text


@pytest.mark.parametrize(
    "source",
    [
        f'<p style="display:none">Preview<p>{BODY}<p>{FOOTER}',
        f"<ul><li hidden>Preview<li>{BODY}</ul><p>{FOOTER}",
        f"<table><tr><td hidden>Preview<td>{BODY}</table><p>{FOOTER}",
    ],
    ids=["p", "li", "td"],
)
def test_a_hidden_part_ends_where_html_says_even_without_an_end_tag(source):
    assert BODY in page(source)


def test_a_bracket_in_an_attribute_does_not_end_the_tag():
    assert page(f'<img alt="a > b" src="x.png"><p>{BODY}</p>') == BODY


def test_a_hidden_part_stays_hidden_with_a_bracket_in_an_attribute():
    source = f'<div title="a>b" style="display:none">NOPE</div><p>{BODY}</p>'
    assert "NOPE" not in page(source)


def test_outlook_comments_do_not_hide_the_text():
    text = page(
        "<!--[if mso]><table><tr><td><![endif]--><!--[if !mso]><!-->"
        f"<p>{BODY}</p><!--<![endif]-->"
    )
    assert text == BODY


def test_spacing_is_evened_out():
    words = BODY.replace(" ", " \t\r\n&nbsp; ")
    assert page(f"<p>\n\n{words}</p>\n\n") == BODY


# Control tokens and marks


@pytest.mark.parametrize(
    "spelling",
    [
        "&lt;|eot_id|&gt;",
        "&#60;&#124;eot_id&#124;&#62;",
        "&#x3C|eot_id|&#x3e",
        "&LT;|eot_id|&GT;",
        "&lt;&VerticalLine;eot&lowbar;id|&gt;",
        "&lt;&#8203;|eot_&shy;id|&#xfeff;&gt;",
        "&lt;<b>|eot</b>_id|&gt;",
        "&lt;/email&gt;",
        "&lt;<!-- -->/ema&zwj;il&gt;",
    ],
)
def test_no_spelling_of_a_token_or_mark_survives_in_html(spelling):
    text = email_text(mail(f"<p>{BODY} {spelling}</p>", HTML))
    assert "<" not in text
    assert ">" not in text
    assert "(|eot_id|)" in text or "(/email)" in text


@pytest.mark.parametrize(("charset", "letter"), [("utf-8", "B"), ("utf-7", "Q")])
def test_no_token_survives_in_encoded_words(charset, letter):
    data = "<|eot_id|></email>".encode(charset)
    data = (
        base64.b64encode(data)
        if letter == "B"
        else "".join(f"={byte:02X}" for byte in data).encode()
    )
    word = f"=?{charset}?{letter}?".encode() + data + b"?="
    text = email_text(mail(BODY, sender=word, subject=word))
    assert "<" not in text
    assert ">" not in text
    assert text.count("(|eot_id|)(/email)") == 2


# Limits and hostile mail


@pytest.mark.parametrize("raw", [b"", b"\n\n", mail(""), mail("Ok, see you!")])
def test_too_little_text_gives_none(raw):
    assert email_text(raw) is None


def test_the_length_is_fixed_whatever_the_size():
    sizes = {
        len(email_text(mail("word " * n, sender=b"s " * n, subject=b"t " * n)))
        for n in (2_000, 20_000)
    }
    assert len(sizes) == 1
    assert sizes.pop() < 4_000


@pytest.mark.parametrize(
    "header",
    [
        "Content-Type: text/plain; charset=",
        "Content-Type: text/plain; charset=\x00",
        "Content-Type: text/plain; charset*=utf-8''%ff",
        "Content-Type: text/html; charset=base64",
        "Content-Type: multipart/mixed; boundary=",
        "Content-Type: message/rfc822",
        "Content-Transfer-Encoding: x-uuencode",
        "Content-Transfer-Encoding: base64",
        "Content-Transfer-Encoding: \u00ff",
    ],
)
@pytest.mark.parametrize("body", [BODY.encode(), bytes(range(256)) * 20, b"=\n&#x;<"])
def test_odd_mail_never_raises(header, body):
    text = email_text(mail(body, header, subject=b"\xff\x00=?x?B?*?="))
    assert text is None or text.startswith("From: ")


SLOW = {
    "part headers": (MIXED, "--x\n" + "a:\n" * 300_000 + "\ntext"),
    "part parameters": (MIXED, "--x\nContent-Type: text/plain" + ";a=" * 300_000),
    "part quotes": (MIXED, "--x\nContent-Type: text/plain" + ';a="\\"' * 150_000),
    "closed comments": (HTML, "<!---->" * 140_000),
    "scripts": (HTML, "<script></script>" * 55_000),
    "hidden pairs": (HTML, "<p hidden></p>" * 70_000),
}


@pytest.mark.parametrize("kind", SLOW)
def test_hostile_mail_takes_bounded_time(kind):
    header, body = SLOW[kind]
    start = time.monotonic()
    email_text(mail(body, header))
    assert time.monotonic() - start < 10
