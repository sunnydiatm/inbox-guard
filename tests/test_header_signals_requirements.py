"""Checks the header signals step against its requirements, from the outside.

All mail is made up. Nothing here uses the network, a dataset or a model.
"""

import random
import time
from base64 import b64encode
from quopri import encodestring

import pytest

from inbox_guard import filters
from inbox_guard.datasets import normalised_subject
from inbox_guard.decision import Verdict
from inbox_guard.filters import FILTERS
from inbox_guard.header_signals import check_headers
from inbox_guard.headers import decoded_text

REASONS = {
    "hidden characters inside words",
    "foreign letters posing as Latin ones",
}
ZERO = "\u200b"
HIDDEN = ZERO.join("Invoice")
PAYPAL = "P\u0430yp\u0430l S\u0435curity s\u0435rvi\u0441\u0435"  # Cyrillic a, e, c
PASS = (
    "Authentication-Results: mx.google.com; dmarc=pass (p=NONE) header.from=example.com"
)


def base64_word(text, charset="utf-8"):
    return f"=?{charset}?B?{b64encode(text.encode(charset)).decode()}?="


def quoted_word(text):
    quoted = encodestring(text.encode(), quotetabs=True).replace(b"=\n", b"")
    return f"=?UTF-8?q?{quoted.decode().replace('?', '=3F')}?="


def split_words(text):
    """One encoded word for each character, folded over lines, as long subjects are."""
    return "\r\n ".join(base64_word(letter) for letter in text)


def mail(subject="Hello", sender="Ana <ana@example.com>", *more, end="\r\n"):
    lines = [*more, f"From: {sender}", "To: bo@example.com", f"Subject: {subject}"]
    return end.join([*lines, "", "Text"]).encode()


# Disguises


@pytest.mark.parametrize("end", ["\r\n", "\n"])
@pytest.mark.parametrize("write", [str, base64_word, quoted_word, split_words])
@pytest.mark.parametrize("text", [HIDDEN, PAYPAL])
def test_a_disguise_is_found_however_it_is_encoded(text, write, end):
    for raw in (
        mail(write(text), end=end),
        mail(sender=f"{write(text)} <eve@example.com>", end=end),
        mail(sender=f'"{write(text)}" <eve@example.com>', end=end),
    ):
        decision = check_headers(raw)
        assert decision.verdict is Verdict.FILTER
        assert decision.reason in REASONS


def test_a_disguise_is_found_next_to_ordinary_words_and_punctuation():
    for text in (PAYPAL, HIDDEN):
        assert check_headers(mail(f"[Alert] Your ({text}), 2026!")) is not None


def test_header_names_may_be_written_in_any_case():
    raw = f"FROM: Eve <eve@example.com>\nsUbJeCt: {PAYPAL}\n\nText".encode()
    assert check_headers(raw) is not None


# Honest mail

HONEST = {
    "family emoji": "Party \U0001f468\u200d\U0001f469\u200d\U0001f467 " * 4,
    "flag emoji": "\U0001f3f3\ufe0f\u200d\U0001f308 Pride \u2764\ufe0f\u200d\U0001f525",
    "persian": "\u0646\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 " * 5,
    "arabic": "\u0645\u0631\u062d\u0628\u0627 \u0628\u0643\u0645 Example",
    "hindi": "\u0915\u094d\u200d\u0937 \u0928\u092e\u0938\u094d\u0924\u0947 " * 4,
    "thai": "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u200b\u0e04\u0e23\u0e31\u0e1a " * 5,
    "hebrew marks": "\u200f\u05e9\u05dc\u05d5\u05dd\u200f Example \u200e(2026)\u200e",
    "soft hyphens": "Donau\u00addampf\u00adschiff\u00adfahrts\u00adgesell\u00adschaft",
    "russian": "\u0412\u0430\u0448 \u0437\u0430\u043a\u0430\u0437 \u043e\u0442\u043f"
    "\u0440\u0430\u0432\u043b\u0435\u043d",
    "only look-alikes": "\u0420\u0410\u0421\u0425\u041e\u0422 \u0441\u043e\u0440",
    "greek": "\u0397 \u03c0\u03b1\u03c1\u03b1\u03b3\u03b3\u03b5\u03bb\u03af\u03b1",
    "greek capitals": "\u03a4\u039f \u03a4\u0399\u039c\u039f\u039b\u039f\u0393\u0399",
    "brand": "\u0421\u043a\u0438\u0434\u043a\u0438 \u043d\u0430 iPhone \u0438 Sony",
    "brand with hyphen": "\u0412\u0430\u0448 e-mail-\u0430\u0434\u0440\u0435\u0441",
    "units": "10 k\u03a9, 5 \u03bcm, 3 \u00b5g, \u0394T and \u03c3\u00b2",
    "proteins": "TNF\u03b1, IFN\u03b3, NF\u03baB and PPAR\u03b3 in \u03b2-cells",
    "one slip": "\u0421onference invitation",
    "the same slip twice": "\u0441onferen\u0441e",
    "accents": "Ren\u00e9e Fran\u00e7ois \u0141ukasz \u015eahin Nguy\u1ec5n",
    "combining accents": "Rene\u0301e Franc\u0327ois Ma\u0308rz",
    "byte order mark": "\ufeffHello there",
    "chinese": "\u4f60\u597d Example \u53d1\u7968",
}


@pytest.mark.parametrize("write", [str, base64_word])
@pytest.mark.parametrize("text", HONEST.values(), ids=HONEST)
def test_honest_text_is_left_alone(text, write):
    assert check_headers(mail(write(text))) is None
    assert check_headers(mail(sender=f"{write(text)} <ana@example.com>")) is None


# Russian adds its endings to a foreign word, often without a hyphen. In
# the first three it is -akh, which is two look-alikes, a and x.
# The last is COVID-19 typed with a Cyrillic C and O, before a Russian word.
@pytest.mark.parametrize(
    "text",
    [
        "\u041a\u043e\u0434\u044b \u0432 SMS\u0430\u0445 \u043d\u0435 "
        "\u043f\u0440\u0438\u0445\u043e\u0434\u044f\u0442",
        "\u041e\u0448\u0438\u0431\u043a\u0438 \u0432 PDF\u0430\u0445",
        "\u0421\u043a\u0438\u0434\u043a\u0438 \u0432 Stories\u0430\u0445",
        "\u0421\u041eVID-19: \u043d\u043e\u0432\u044b\u0435 "
        "\u043f\u0440\u0430\u0432\u0438\u043b\u0430",
    ],
    ids=["sms", "pdf", "stories", "covid"],
)
def test_a_russian_sentence_with_an_inflected_foreign_word_is_left_alone(text):
    assert check_headers(mail(base64_word(text))) is None


@pytest.mark.parametrize("missing", ["Message-ID", "Date", "From", "To", "Subject"])
def test_a_missing_header_is_not_a_signal(missing):
    lines = {
        "Message-ID": "<1@example.com>",
        "Date": "Wed, 23 Dec 2026 10:00:00 +0000",
        "From": "Ana <ana@example.com>",
        "To": "bo@example.com",
        "Subject": "Hello",
    }
    del lines[missing]
    text = "".join(f"{name}: {value}\n" for name, value in lines.items())
    assert check_headers(f"{text}\nText".encode()) is None
    assert check_headers(f"{text}\n".encode()) is None  # and an empty body


@pytest.mark.parametrize("header", ["In-Reply-To", "REFERENCES", "references"])
def test_replies_and_forwards_get_no_opinion(header):
    reply = f"{header}: <1@example.com>"
    for text in (PAYPAL, HIDDEN):
        assert check_headers(mail(f"Fwd: {text}", "Ana <a@example.com>", reply)) is None


# Whatever the bytes are


def test_random_mail_never_raises_and_only_gives_fixed_answers():
    random.seed(1)
    parts = [
        *(b"Subject: ", b"From: ", b"References: ", b"\n", b"\r\n", b" ", b"<", b">"),
        *(b'"', b"\x00", b"\xff", b"\xd0", b"=?", b"?=", b"?B?", b"?q?", b"=D0=B0"),
        *(b"utf-8", b"utf-16", b"utf-7", b"idna", b"hex", b"zlib", b"x" * 50, b"=ZZ"),
        *(PAYPAL.encode(), HIDDEN.encode(), b"=?utf-8?B?0LA=?=", b"=?utf-8?B?0?="),
    ]
    filtered = 0
    for _ in range(20_000):
        raw = b"Subject: " + b"".join(random.choices(parts, k=random.randint(0, 15)))
        decision = check_headers(raw)
        if decision is not None:
            filtered += 1
            assert decision.verdict is Verdict.FILTER
            assert decision.reason in REASONS
    assert filtered  # so the loop above has checked something


@pytest.mark.parametrize(
    "make",
    [
        lambda size: b"Subject: " + b"a\xe2\x80\x8b" * (size // 4),
        lambda size: b"From: " + b"=?utf-8?b?YQ==?= " * (size // 17),
        lambda size: b"From: " + b"<" * size,
        lambda size: b"a" * size,
        lambda size: b"a" + b" " * size,
        lambda size: b"\r" * size,
        lambda size: b"a:\n" * (size // 3),
        lambda size: b"Subject: a\n" + b" b\n" * (size // 3),
    ],
    ids=["hidden", "encoded", "angles", "name", "spaces", "cr", "headers", "folds"],
)
def test_time_grows_no_faster_than_the_size(make):
    def seconds(raw):
        times = []
        for _ in range(3):
            start = time.perf_counter()
            check_headers(raw)
            times.append(time.perf_counter() - start)
        return min(times)

    small, large = seconds(make(20_000)), seconds(make(160_000))  # below MAX_HEADERS
    # Eight times the size. Quadratic time would be 64 times as long.
    assert large < 30 * small + 0.05


# The registered filters


def with_lists(monkeypatch, **lists):
    """Fills the empty lists of the registered filter, so its real order is tested."""
    used = vars(filters._no_lists.args[0])
    for name, address in lists.items():
        monkeypatch.setitem(used, name, frozenset([address]))


@pytest.mark.parametrize("name", ["kept", "written_to"])
def test_a_keep_decision_comes_before_the_headers(monkeypatch, name):
    raw = mail(PAYPAL, "Ana <ana@example.com>", PASS)
    assert FILTERS["lists+headers"](raw).reason in REASONS
    with_lists(monkeypatch, **{name: "ana@example.com"})
    assert FILTERS["lists+headers"](raw).verdict is Verdict.KEEP
    assert FILTERS["headers"](raw).verdict is Verdict.FILTER


def test_a_block_decision_comes_before_the_headers(monkeypatch):
    with_lists(monkeypatch, blocked="ana@example.com")
    assert FILTERS["lists+headers"](mail(PAYPAL)).reason == "on your block list"
    assert FILTERS["lists+headers"](mail()).reason == "on your block list"


def test_a_forged_keep_address_does_not_skip_the_headers(monkeypatch):
    with_lists(monkeypatch, kept="ana@example.com")
    assert FILTERS["lists+headers"](mail(PAYPAL)).verdict is Verdict.FILTER


@pytest.mark.parametrize("name", ["headers", "lists+headers"])
def test_ordinary_mail_stays_unsure_in_the_registered_filters(name):
    assert FILTERS[name](mail()).verdict is Verdict.UNSURE


# The decoder that moved


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (b"Hello", "Hello"),
        (b"", ""),
        ("Caf\u00e9".encode(), "Caf\u00e9"),
        (b"Caf\xe9", "Caf\u00e9"),
        (b"=?iso-8859-1?Q?Caf=E9_au_lait?=", "Caf\u00e9 au lait"),
        (b"Re: =?utf-8?B?Q2Fmw6k=?= now", "Re: Caf\u00e9 now"),
        (b"=?utf-8?Q?a?= =?utf-8?Q?b?=", "ab"),
        (b"=?utf-8?B?w?= =?utf-8?Q?b?=", "=?utf-8?B?w?= =?utf-8?Q?b?="),
        (b"=?no-such-charset?Q?Caf=C3=A9?=", "Caf\u00e9"),
        (b"=?punycode?Q?a-b?=", "a-b"),
        (b"a" * 3_000, "a" * 2_000),
    ],
)
def test_the_decoder_reads_subjects(value, expected):
    assert decoded_text(value) == expected


def test_datasets_still_group_encoded_and_plain_subjects_together():
    encoded = f"Re: {base64_word('Caf\u00e9 menu')}".encode()
    assert normalised_subject(encoded) == normalised_subject("CAF\u00c9 menu".encode())
