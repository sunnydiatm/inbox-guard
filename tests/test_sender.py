"""Made-up mail only. Most of these are attempts to look like someone else."""

import random
import time

import pytest

from inbox_guard.sender import normalise_address, read_sender

ANA = "ana@example.com"
EVE = "eve@example.net"


def gmail(result="dmarc=pass (p=NONE dis=NONE) header.from=example.com"):
    return (
        "Authentication-Results: mx.google.com;\r\n"
        "       dkim=pass header.i=@example.com header.s=a header.b=Ab12;\r\n"
        "       spf=pass (google.com: domain of b@example.com designates 192.0.2.1 "
        f"as permitted sender) smtp.mailfrom=b@example.com;\r\n       {result}"
    )


def mail(*lines, sender=f"From: Ana <{ANA}>"):
    lines = [*lines, sender] if sender else lines
    text = "\r\n".join([*lines, "Subject: Hello", "", "Text"])
    return text.encode("utf-8", "surrogateescape")


def read_from(value):
    return read_sender(mail(gmail(), sender=f"From: {value}"))


# The sender


@pytest.mark.parametrize(
    "value",
    [
        ANA,
        f"<{ANA}>",
        f"  Ana Example  <{ANA}>  ",
        "ANA@Example.COM",
        f"Ana\r\n <{ANA}>",
        f"Ana Q. Public <{ANA}>",
        f'"Example, Ana" <{ANA}>',
        f'"{EVE}" <{ANA}>',
        rf'"\"<{EVE}>\"" <{ANA}>',
        f"{ANA} (Ana)",
        f"(<{EVE}>, (nested) \\) ) Ana <{ANA}>",
        '"ana"@example.com',
        f"=?utf-8?q?Ana?= <{ANA}>",
        f"=?utf-8?q?eve=40example.net_=3Ceve=40example.net=3E?= <{ANA}>",
        f"J\udcf6rg <{ANA}>",
    ],
)
def test_one_clear_sender_is_established(value):
    sender = read_from(value)
    assert sender.established == ANA
    assert sender.addresses == {ANA}
    assert sender.passed_dmarc


@pytest.mark.parametrize(
    "value",
    [
        "",
        "Ana",
        "<>",
        "ana@",
        "@example.com",
        "ana@example.com.",
        "ana@@example.com",
        "ana @example.com",
        f"{ANA}, {EVE}",
        f"{ANA} {EVE}",
        f"Ana <{ANA}>, Eve <{EVE}>",
        f"<{ANA}> <{EVE}>",
        f"{ANA} <{EVE}>",
        f"{EVE} <{ANA}>",
        f"<{ANA}> {EVE}",
        f"<<{ANA}>>",
        f"<{ANA}",
        f"{ANA}>",
        f'"Ana <{ANA}>',
        f"(Ana <{ANA}>",
        f"Ana) <{ANA}>",
        f"Ana \\<{ANA}>",
        f"Friends: {ANA};",
        f"<@example.net:{ANA}>",
        "ana(x)@example.com",
        'an"a"@example.com',
        '"ana x"@example.com',
        "=?utf-8?q?ana?=@example.com",
        "=?utf-8?q?ana=40example.com?=",
        f"Ana\x00 <{ANA}>",
        "ana@example\udcff.com",
        f"ana@{'é' * 64}.example.com",
    ],
)
def test_an_unclear_sender_is_not_established(value):
    sender = read_from(value)
    assert sender.established is None
    assert not sender.passed_dmarc


@pytest.mark.parametrize("senders", [(ANA, EVE), (EVE, ANA), (ANA, ANA)])
def test_two_from_headers_establish_nobody(senders):
    raw = mail(gmail(), *(f"From: {s}" for s in senders), sender=None)
    sender = read_sender(raw)
    assert sender.established is None
    assert sender.addresses == set(senders)


def test_a_missing_from_header_establishes_nobody():
    sender = read_sender(mail(gmail(), sender=None))
    assert sender.established is None
    assert sender.addresses == frozenset()


def test_a_from_header_hidden_behind_a_bare_carriage_return_is_not_ignored():
    assert read_sender(mail(gmail(), f"X-A: b\rFrom: {EVE}")).established is None


@pytest.mark.parametrize(
    "value",
    [
        f"{EVE}, {ANA}",
        f"Eve <{EVE}>, <{ANA}>",
        f"Friends: {EVE}, {ANA};",
        f'"Ana <{ANA}>',
        f"<{ANA}",
        f"{ANA} {EVE}",
    ],
)
def test_the_block_list_sees_every_address_even_in_a_malformed_header(value):
    assert ANA in read_from(value).addresses


@pytest.mark.parametrize("name", [f'"{ANA}"', ANA, f"({ANA})", f'"<{ANA}>"'])
def test_an_address_in_the_name_is_not_a_sender(name):
    assert read_from(f"{name} <{EVE}>").addresses == {EVE}


# Comparing addresses


def test_only_case_and_outer_space_are_ignored():
    assert normalise_address("  ANA@Example.COM ") == ANA
    others = ["a.na@example.com", "ana+x@example.com", "ana@mail.example.com"]
    assert [normalise_address(other) for other in others] == others


def test_an_international_domain_has_one_form():
    ascii_form = "ana@xn--bcher-kva.example"
    for text in ("ana@bücher.example", "ana@BÜCHER.example", ascii_form):
        assert normalise_address(text) == ascii_form


def test_an_accent_has_one_form_however_it_is_stored():
    stored = [("jos\u00e9", "jose\u0301"), ("JOS\u00c9", "JOSE\u0301")]
    for one, other in stored:
        for form in ("{}@example.com", "ana@{}.example"):
            assert normalise_address(form.format(one)) == normalise_address(
                form.format(other)
            )
    assert normalise_address("jos\u00e9@example.com") != "jose@example.com"


def test_look_alike_letters_do_not_become_the_real_ones():
    # A sharp s, a Kelvin sign, a full-width a, and a Cyrillic a.
    assert normalise_address("a@stra\u00dfe.example") != "a@strasse.example"
    assert normalise_address("\u212aim@example.com") != "kim@example.com"
    for letter in ("\uff41", "\u0430"):
        assert normalise_address(f"ana@ex{letter}mple.com") != ANA


# The DMARC result


@pytest.mark.parametrize(
    "result",
    [
        "dmarc=pass header.from=example.com",
        "dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=example.com",
        "DMARC = Pass\r\n header.from = Example.COM",
        "dmarc=pass header.from=example.com; arc=none",
    ],
)
def test_gmails_own_pass_counts(result):
    assert read_sender(mail(gmail(result))).passed_dmarc


@pytest.mark.parametrize(
    "result",
    [
        "dmarc=fail header.from=example.com",
        "dmarc=none header.from=example.com",
        "dmarc=passed header.from=example.com",
        "dmarc=pass",
        "dmarc=pass header.from=example.net",
        "dmarc=pass header.from=mail.example.com",
        "dmarc=pass header.from=example.com.example.net",
        "dmarc=pass smtp.from=example.com",
        "xdmarc=pass header.from=example.com",
        "arc=pass (dmarc=pass header.from=example.com)",
        "arc=pass (; dmarc=pass header.from=example.com;)",
        'arc=pass reason="; dmarc=pass header.from=example.com;"',
        "arc=pass smtp.mailfrom=dmarc=pass header.from=example.com",
        "dmarc=fail (dmarc=pass) header.from=example.com",
        "dmarc=fail header.from=example.com; dmarc=pass header.from=example.com",
        "(dmarc=pass header.from=example.com",
        "dmarc=pass header.from=example.com (open",
        "",
    ],
)
def test_anything_but_a_clear_pass_for_this_domain_does_not_count(result):
    assert not read_sender(mail(gmail(result))).passed_dmarc


ARC = (
    "arc=pass (i=1 spf=pass spfdomain=example.com dkim=pass dkdomain=example.com "
    "dmarc=pass fromdomain=example.com)"
)
PASS = "dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=example.com"


@pytest.mark.parametrize("result", [f"{ARC};\r\n       {PASS}", f"{PASS}; {ARC}"])
def test_gmails_arc_comment_does_not_spoil_a_real_pass(result):
    # The format is from memory, and is to be checked on real mail in phase 3.
    assert read_sender(mail(gmail(result))).passed_dmarc


INNER = "dmarc=pass header.from=example.com"


@pytest.mark.parametrize(
    "result",
    [
        ARC,
        f"{ARC}; dmarc=fail header.from=example.com",
        f"{ARC}; {PASS}; {PASS}",
        f"{ARC}; {ARC}; {PASS}",
        f"arc=pass (i=1 {INNER}; {INNER})",
        f"arc=pass (i=1; {INNER}); {PASS}",
        f"arc=pass (i=1 {INNER} {INNER}); {PASS}",
        f"arc=pass (i=1 (x) {INNER}); {PASS}",
        f'arc=pass (i=1 "{INNER}"); {PASS}',
        f"arc=pass (i=1 \\) {INNER}); {PASS}",
        f"arc=pass (i=1) ({INNER}); {PASS}",
        f"arc=pass (i=1) {INNER}; {PASS}",
        f"{ARC} {INNER}",
        f"{ARC} {INNER}; {PASS}",
        f"{ARC} ({INNER}); {PASS}",
        f"arc=pass x.y=z ({INNER}); {PASS}",
        f"xarc=pass ({INNER}); {PASS}",
        f"spf=pass ({INNER}); {PASS}",
        f"spf=pass (x; arc=pass ({INNER})); {PASS}",
        f'spf=pass smtp.mailfrom="x; arc=pass ({INNER})"; {PASS}',
        # An envelope sender that ends the comment. Gmail repeats it in two places.
        f"spf=pass (domain of x); arc=pass (i=1); {INNER}; (y) "
        f"smtp.mailfrom=x); arc=pass (i=1); {INNER}; (y",
        f"spf=pass (domain of x; arc=pass ({INNER}); {INNER}; (y) "
        f"smtp.mailfrom=x; arc=pass ({INNER}); {INNER}; (y)",
    ],
)
def test_any_other_repeat_of_dmarc_still_spoils_it(result):
    assert not read_sender(mail(gmail(result))).passed_dmarc


def test_a_subdomain_needs_a_result_of_its_own():
    raw = mail(gmail(), sender="From: ana@mail.example.com")
    assert not read_sender(raw).passed_dmarc


def test_an_international_domain_matches_its_ascii_result():
    result = gmail("dmarc=pass header.from=xn--bcher-kva.example")
    raw = mail(result, sender="From: ana@bücher.example")
    assert read_sender(raw).passed_dmarc


FAKE = "Authentication-Results: {}; dmarc=pass header.from=example.com"


def test_a_fake_result_below_gmails_is_ignored():
    fail = gmail("dmarc=fail header.from=example.com")
    assert not read_sender(mail(fail, FAKE.format("mx.google.com"))).passed_dmarc


def test_another_servers_result_on_top_hides_the_rest():
    fake = FAKE.format("mx.example.net")
    assert not read_sender(mail(fake, gmail())).passed_dmarc
    assert read_sender(mail(gmail(), fake)).passed_dmarc


@pytest.mark.parametrize(
    "server",
    [
        "mx.google.com.example.net",
        "mx.google.com.",
        "xmx.google.com",
        "google.com",
        "mx.g00gle.com",
        "mx-google.com",
        "example.net mx.google.com",
        "mx.google.com 2",
        "mx.google.com/x",
        '"mx.google.com"',
        "(mx.google.com) example.net",
        "",
    ],
)
def test_only_the_exact_server_name_counts(server):
    assert not read_sender(mail(FAKE.format(server))).passed_dmarc


@pytest.mark.parametrize("name", ["ARC-Authentication-Results", "X-Google-Results"])
def test_only_the_real_header_counts(name):
    raw = mail(gmail().replace("Authentication-Results", name, 1))
    assert not read_sender(raw).passed_dmarc


def test_a_result_in_the_body_does_not_count():
    assert not read_sender(mail() + gmail().encode()).passed_dmarc


# Hostile input


def test_nothing_raises_on_malformed_input():
    rng = random.Random(5)
    pieces = [b"From:", b"Authentication-Results:", b"mx.google.com", b"dmarc=pass"]
    pieces += [b"header.from=", ANA.encode(), "é".encode(), b"\xff", b"=?utf-8?b?"]
    pieces += [bytes([c]) for c in b'\r\n\t "\\()<>@,;:.=\0a']
    for _ in range(20_000):
        raw = b"".join(rng.choices(pieces, k=rng.randrange(30)))
        for whole in (raw, b"From: " + raw, FAKE.format("mx.google.com").encode()):
            read_sender(whole)
        read_sender(b"Authentication-Results: mx.google.com; dmarc=pass " + raw)


@pytest.mark.parametrize(
    "piece",
    [
        "(",
        ")",
        '"',
        '\\"',
        "\\",
        "<",
        "a@b.c ",
        "a.",
        "é",
        " ",
        "\r",
        ",",
        "=",
        "@",
        ". ",
    ]
    + [
        "(x)",
        '"a"',
        "<a@b.c",
        "; arc=pass (",
        "\u0300\u0316",
        "\rFrom: a@b.c",
        "=?a",
        "=?a?q?b?= ",
        "<x>",
        "\rX",
    ],
)
def test_long_hostile_headers_are_read_quickly(piece):
    started = time.monotonic()
    long = piece * (180_000 // len(piece.encode()))  # below MAX_HEADERS
    read_sender(mail(gmail(), sender=f"From: {long}"))
    read_sender(mail(f"Authentication-Results: mx.google.com; {long}"))
    read_sender(mail(gmail(f"dmarc=pass header.from={long}")))
    assert time.monotonic() - started < 5


def test_the_repr_holds_no_address():
    assert "example.com" not in repr(read_from(ANA))
