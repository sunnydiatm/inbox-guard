"""Made-up mail only. The format of Gmail's header in it is from memory."""

import base64
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_google_sign_in import CLIENT, REFRESH, granted, write

from inbox_guard import sender_check
from inbox_guard.google_sign_in import Scope
from inbox_guard.sender_check import (
    SECTIONS,
    Above,
    App,
    Arc,
    Counts,
    Dmarc,
    Domain,
    Header,
    Kind,
    Methods,
    Odd,
    Reading,
    Spf,
    Values,
    traits,
)
from scripts import check_sender_header as script

ROOT = Path(__file__).resolve().parent.parent
LIST = "/gmail/v1/users/me/messages"

DKIM = "dkim=pass header.i=@example.com header.s=a header.b=Ab12"
ARC = (
    "arc=pass (i=1 spf=pass spfdomain=example.com dkim=pass dkdomain=example.com "
    "dmarc=pass fromdomain=example.com)"
)
SPF = (
    "spf=pass (google.com: domain of b@example.com designates 192.0.2.1 as permitted "
    "sender) smtp.mailfrom=b@example.com"
)
DMARC = "dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=example.com"
USUAL = (DKIM, SPF, DMARC)
FROM = "From: Ana <ana@example.com>"


def results(*parts, server="mx.google.com"):
    return f"Authentication-Results: {';\r\n       '.join([server, *parts])}"


def mail(*lines, above=("Delivered-To: me@example.org",), sender=FROM, subject="Hello"):
    path = "Return-Path: <b@example.com>\r\nReceived: from a by b"
    lines = [*above, path, *lines, sender, f"Subject: {subject}", "", "Text"]
    text = "\r\n".join(line for line in lines if line is not None)
    return text.encode("utf-8", "surrogateescape")


def gmail(*parts, **options):
    return mail(results(*parts), **options)


def test_every_label_is_in_one_section_only():
    labels = [str(label) for section in SECTIONS.values() for label in section]
    assert len(labels) == len(set(labels))


def test_an_ordinary_email():
    assert traits(gmail(*USUAL)) == {
        Reading.COUNTED,
        Header.GMAIL_TOP,
        Above.DELIVERED_TO,
        Above.RETURN_PATH,
        Above.RECEIVED,
        Methods.DKIM,
        Methods.SPF,
        Methods.DMARC,
        Methods.IN_ORDER,
        Methods.DMARC_LAST,
        Dmarc.PASS,
        Dmarc.POLICY,
        Domain.SAME,
        Spf.PASS,
        Spf.AGREES,
        Spf.IS_RETURN_PATH,
        Values.ONLY_DOMAIN,
        Odd.CRLF,
        App.ESTABLISHED,
        App.PASSED,
    }


OTHER = results(DMARC, server="mx.example.net")


@pytest.mark.parametrize(
    ("raw", "there", "missing"),
    [
        (mail(), {Header.MISSING, Dmarc.NO_HEADER, App.NO_HEADER}, {App.PASSED}),
        (mail(OTHER), {Header.NO_GMAIL, App.NO_HEADER}, {Header.SEVERAL}),
        (
            mail(OTHER, results(*USUAL)),
            {Header.OTHER_TOP, Header.SEVERAL, App.NO_HEADER},
            {Header.SEVERAL_GMAIL, Dmarc.PASS},
        ),
        (
            mail(results(*USUAL), results(DMARC)),
            {Header.GMAIL_TOP, Header.SEVERAL, Header.SEVERAL_GMAIL},
            set(),
        ),
        (
            mail(results(*USUAL, server="mx.google.com 1")),
            {Header.VERSION, Header.GMAIL_TOP, App.PASSED},
            {Header.ODD_NAME},
        ),
        (
            mail(results(*USUAL, server="mx.google.com.example.net")),
            {Header.ODD_NAME, Header.NO_GMAIL},
            {Header.GMAIL_TOP},
        ),
    ],
)
def test_the_header(raw, there, missing):
    found = traits(raw)
    assert there <= found
    assert not missing & found


def test_what_is_above_the_header():
    above = ("X-Received: a", "ARC-Seal: a", "Subject: a", "X-Unknown: a")
    found = traits(gmail(*USUAL, above=above))
    assert {Above.X_RECEIVED, Above.ARC, Above.SENDERS, Above.ANOTHER} <= found
    assert Above.DELIVERED_TO not in found
    assert Above.NOTHING in traits(f"{results(*USUAL)}\r\n{FROM}\r\n\r\n".encode())


@pytest.mark.parametrize(
    ("above", "sender", "kind", "bad"),
    [
        ("X-Gmail-Fetch-Info: a", FROM, Kind.FETCHED, Kind.FETCHED_BAD),
        ("X-Forwarded-For: a", FROM, Kind.FORWARDED, Kind.FORWARDED_BAD),
        ("X-A: a", "From: ana@gmail.com", Kind.GMAIL, Kind.GMAIL_BAD),
    ],
)
def test_kinds_of_mail(above, sender, kind, bad):
    found = traits(gmail(*USUAL, above=(above,), sender=sender))
    assert kind in found and bad not in found
    assert {kind, bad} <= traits(mail(above=(above,), sender=sender))
    assert not {kind, bad} & traits(gmail(*USUAL))


def test_mail_that_was_never_sent():
    assert {Kind.IMPORTED, Kind.IMPORTED_BAD} <= traits(f"{FROM}\r\n\r\n".encode())


@pytest.mark.parametrize(
    ("parts", "there", "missing"),
    [
        ((DKIM, ARC, SPF, DMARC), {Methods.ARC, Methods.IN_ORDER}, {Methods.ANOTHER}),
        ((DKIM, DKIM, SPF), {Methods.DKIM_AGAIN, Methods.IN_ORDER}, {Methods.DMARC}),
        ((ARC, ARC, DMARC), {Methods.ARC_AGAIN}, {Methods.SPF}),
        ((SPF, SPF, DMARC), {Methods.SPF_AGAIN}, {Methods.DKIM}),
        ((DMARC, DMARC), {Methods.DMARC_AGAIN, App.REPEATED}, {App.PASSED}),
        ((SPF, DKIM), {Methods.OTHER_ORDER}, {Methods.IN_ORDER}),
        (
            (DMARC, DKIM, ARC, SPF),
            {Methods.DKIM_AFTER, Methods.ARC_AFTER, Methods.SPF_AFTER},
            {Methods.DMARC_LAST, Methods.IN_ORDER},
        ),
        (
            (*USUAL, "dara=pass header.i=@example.com"),
            {Methods.DARA, Methods.DARA_AFTER, App.PASSED},
            {Methods.ANOTHER, Methods.DMARC_LAST},
        ),
        (
            (*USUAL, "x-odd=pass"),
            {Methods.ANOTHER, Methods.ANOTHER_AFTER},
            {Methods.DARA},
        ),
        ((*USUAL, "odd"), {Methods.NOT_A_RESULT}, set()),
        (("none",), {Methods.NOT_A_RESULT, App.NO_DMARC}, {Methods.IN_ORDER}),
        ((*USUAL, ""), {App.PASSED}, {Methods.NOT_A_RESULT}),
    ],
)
def test_the_results_and_their_order(parts, there, missing):
    found = traits(gmail(*parts))
    assert there <= found
    assert not missing & found


@pytest.mark.parametrize(
    ("part", "there"),
    [
        ("dmarc=fail header.from=example.com", {Dmarc.FAIL, Dmarc.NO_COMMENT}),
        ("dmarc=none header.from=example.com", {Dmarc.NONE, App.NOT_PASSED}),
        ("dmarc=odd header.from=example.com", {Dmarc.ANOTHER, App.NOT_PASSED}),
        ("dmarc=pass (p=NONE dis=NONE) header.from=example.com", {Dmarc.POLICY}),
        ("dmarc=pass (odd) header.from=example.com", {Dmarc.OTHER_COMMENT}),
        ("dmarc=pass", {Domain.MISSING, App.OTHER_DOMAIN}),
        ("dmarc=pass header.from=example.net", {Domain.OTHER, App.OTHER_DOMAIN}),
        ("dmarc=pass header.from=a.example.com", {Domain.CHILD, App.OTHER_DOMAIN}),
        ("dmarc=pass header.from=com", {Domain.PARENT, App.OTHER_DOMAIN}),
        ("dmarc=pass header.from=ample.com", {Domain.OTHER, App.OTHER_DOMAIN}),
        ('dmarc=pass header.from="example.com"', {Values.QUOTED_FROM}),
        ("x-odd=pass (dmarc)", {Dmarc.MISSING, App.NO_DMARC}),
        ("dmarc=pass (dmarc) header.from=example.com", {Dmarc.ELSEWHERE, App.REPEATED}),
    ],
)
def test_the_dmarc_result(part, there):
    found = traits(gmail(DKIM, SPF, part))
    assert there <= found
    # The code ignores what the comment says.
    passes = part.startswith(("dmarc=pass (p=NONE", "dmarc=pass (odd)"))
    assert (App.PASSED in found) == passes


def test_a_format_that_the_code_does_not_expect_stands_out():
    # The code wants nothing between the comment and header.from.
    part = "dmarc=pass (p=NONE dis=NONE) policy.odd=a header.from=example.com"
    found = traits(gmail(part))
    assert {Dmarc.PASS, Domain.SAME, App.UNKNOWN} <= found
    assert App.PASSED not in found


def test_a_pass_that_only_the_code_sees_stands_out(monkeypatch):
    sender = sender_check.Sender(
        frozenset({"ana@example.com"}), "ana@example.com", True
    )
    monkeypatch.setattr(sender_check, "read_sender", lambda _: sender)
    for raw in (mail(), gmail(SPF), gmail("dmarc=fail header.from=example.com")):
        assert {App.PASSED, App.SURPRISE} <= traits(raw)
    assert App.SURPRISE not in traits(gmail(*USUAL))


@pytest.mark.parametrize(
    ("part", "there"),
    [
        (ARC, {Arc.EXPECTED, Arc.KNOWN_PARTS}),
        ("arc=pass (i=1 dmarc=pass odd=a)", {Arc.EXPECTED}),
        ("arc=pass", {Arc.NO_COMMENT}),
        ("arc=none (i=1)", {Arc.WITHOUT_DMARC}),
        ("arc=pass (i=1; dmarc=pass)", {Arc.OTHER_FORM}),
        ("arc=pass (i=1 dmarc=pass dmarc=pass)", {Arc.OTHER_FORM}),
        ("arc=pass (i=1 (x) dmarc=pass)", {Arc.OTHER_FORM}),
        ("arc=pass (i=1 dmarc=pass) (x)", {Arc.OTHER_FORM}),
        ("arc=pass a.b=c (i=1 dmarc=pass)", {Arc.OTHER_FORM}),
    ],
)
def test_the_arc_result_agrees_with_the_code(part, there):
    found = traits(gmail(part, SPF, DMARC))
    assert found & set(Arc) == there
    assert (App.PASSED in found) == (Arc.OTHER_FORM not in there)
    assert not found & {App.UNKNOWN, App.SURPRISE}


def spf(result, comment, envelope):
    return f"spf={result} (google.com: {comment}) smtp.mailfrom={envelope}"


B = "b@example.com"


@pytest.mark.parametrize(
    ("part", "there"),
    [
        (
            spf("softfail", f"domain of transitioning {B} does not designate 1", B),
            {Spf.SOFTFAIL, Spf.AGREES},
        ),
        (
            spf("neutral", f"1 is neither permitted by record for domain of {B}", B),
            {Spf.NEUTRAL, Spf.AGREES},
        ),
        (
            spf("fail", "domain of c@example.com does not designate 1", B),
            {Spf.FAIL, Spf.DISAGREES},
        ),
        (spf("none", "odd", B), {Spf.NONE, Spf.OTHER_COMMENT}),
        (f"spf=odd smtp.mailfrom={B}", {Spf.ANOTHER, Spf.OTHER_COMMENT}),
        ("spf=pass smtp.helo=a", {Spf.PASS, Spf.NO_MAILFROM}),
        (spf("pass", f"domain of {B} designates 1", "b@exam"), {Spf.SHORTENED}),
        (spf("pass", f"domain of {B} designates 1", "b@exam..."), {Values.DOTS}),
        (spf("pass", "odd", "c@example.com"), {Spf.NOT_RETURN_PATH}),
        (
            spf("pass", 'domain of "b c"@a designates 1', '"b c"@a'),
            {Spf.AGREES, Values.QUOTED_MAILFROM, Values.QUOTED_COMMENT},
        ),
    ],
)
def test_the_spf_result(part, there):
    assert there <= traits(gmail(DKIM, part, DMARC))


def test_an_empty_return_path():
    lines = f"Return-Path: <>\r\n{results(*USUAL)}\r\n{FROM}\r\n\r\n"
    assert Spf.NO_RETURN_PATH in traits(lines.encode())


@pytest.mark.parametrize(
    ("part", "there"),
    [
        ("dkim=pass header.i=a@example.com", {Values.WITH_NAME}),
        ('dkim=pass header.i="a b"@example.com', {Values.QUOTED_IDENTITY}),
        ('dkim=pass header.i="a\\"b"@example.com', {Values.BACKSLASH}),
        ("dkim=pass header.i=odd", {Values.ODD_IDENTITY}),
        ("dkim=pass header.i=a b@example.com", {Values.LEFT_OVER}),
        ("dkim=pass header.i=@é.example", {Values.NOT_ASCII, Values.ODD_IDENTITY}),
        ("dkim=pass (odd", {Values.UNCLEAN, App.UNCLEAN}),
        ("dkim=pass odd)", {Values.UNCLEAN, App.UNCLEAN}),
        ('dkim=pass header.i="odd', {Values.UNCLEAN, App.UNCLEAN}),
        ("dkim=pass header.i=" + "a" * 20_000, {Values.UNCLEAN}),
        ("dkim=pass\x01", {Values.CONTROL}),
        ("dkim=pass\r\n  header.i=@a", {Values.OTHER_INDENT}),
        ("dkim=pass\r\n\theader.i=@a", {Values.OTHER_INDENT}),
    ],
)
def test_how_values_are_written(part, there):
    assert there <= traits(gmail(part, SPF))


@pytest.mark.parametrize(
    ("raw", "there"),
    [
        (gmail(*USUAL, subject="a\rb"), Odd.BARE_CR),
        (gmail(*USUAL, subject="a\0b"), Odd.NULL),
        (b" odd\r\n" + gmail(*USUAL), Odd.FOLDED_START),
        (mail("odd"), Odd.MALFORMED),
        (gmail(*USUAL).replace(b"\r\n", b"\n"), Odd.LF),
        (gmail(*USUAL).replace(b"\r\n", b"\n", 1), Odd.MIXED),
        (mail(sender=None), Odd.NO_FROM),
        (mail(FROM), Odd.SEVERAL_FROM),
        (mail(sender="From: Ana"), Odd.FROM_NOBODY),
        (mail(sender=f"{FROM}, b@example.com"), Odd.FROM_SEVERAL),
        (mail(sender="From: Ana <ana@example.com"), Odd.FROM_UNCLEAR),
    ],
)
def test_odd_headers(raw, there):
    assert there in traits(raw)
    assert there not in traits(gmail(*USUAL))


def test_a_folded_first_line_that_extends_gmails_header_shows():
    attack = (
        f"{results(SPF)}\r\n ; dmarc=pass header.from=example.com\r\n{FROM}\r\n\r\n"
    )
    assert {Values.OTHER_INDENT, App.PASSED} <= traits(attack.encode())


# Hostile mail


def test_long_headers_are_not_read():
    assert traits(b"A: " + b"b" * 300_000) == {Reading.TOO_LONG}
    assert Reading.COUNTED in traits(gmail(*USUAL) + b"b" * 300_000)


@pytest.mark.parametrize(
    "piece",
    ["(", ")", '"', "\\", '\\"', ";", " ", "\r", "=", "a.b=", 'a.b="', "a=b;", "\n "]
    + ["(x)", "domain of ", 'domain of "', "spf=pass;", "p=a ", "\r\nA:", "\t", "."],
)
def test_hostile_headers_are_read_quickly(piece):
    started = time.monotonic()
    for size in (15_000, 200_000):
        long = piece * (size // len(piece))
        traits(mail(results(long)))
        traits(gmail(f"spf=pass ({long}) smtp.mailfrom={B}", DMARC))
        traits(gmail(f"spf=pass smtp.mailfrom={long}"))
        traits(gmail(*USUAL, sender=f"From: {long}"))
    assert time.monotonic() - started < 10


def reply(raw, message_id, labels=("INBOX",)):
    data = {
        "id": message_id,
        "raw": base64.urlsafe_b64encode(raw).decode(),
        "labelIds": list(labels),
        "historyId": "77",
        "snippet": "CANARY",
    }
    return 200, data


@pytest.fixture
def mailbox(google):
    """Fills a made-up mailbox."""
    write("client_secret.json", CLIENT)
    write("token.json", {"scope": Scope.MESSAGES.value, "refresh_token": REFRESH})
    google.answers["/token"] = [(200, granted(refresh_token=None))]

    def fill(*answers):
        ids = [f"CANARY{n}" for n in range(len(answers))]
        items = [{"id": i, "threadId": "CANARY"} for i in ids]
        google.answers[LIST] = [(200, {"messages": items})]
        for message_id, answer in zip(ids, answers, strict=True):
            if isinstance(answer, bytes):
                answer = reply(answer, message_id)
            elif callable(answer):
                answer = answer(message_id)
            google.answers[f"{LIST}/{message_id}"] = [answer]
        return google

    return fill


def count_of(output, label):
    """The two numbers in front of a label."""
    [line] = [x for x in output.splitlines() if x.endswith(f"  {label}")]
    return [int(number) for number in line.split()[:2]]


def shape(output):
    """The output without its numbers, except for those in the labels."""
    return re.sub(r"(?m)^ *\d+ +\d+  ", "", output)


# The words in every place of a message. Each has to stay out of the output.
C = "CANARY"
HOSTILE = [
    mail(
        f"X-{C}: {C}",
        f"Authentication-Results: mx.google.com {C}; {C}={C}",
        results(*USUAL),
        above=(f"{C}: {C}", f"{C} {C}"),
        sender=f"From: {C} <{C}@{C}.example>",
        subject=C,
    ),
    mail(results(DMARC, server=C), subject=C),
    gmail(
        f"{C}={C} ({C}) {C}.{C}={C}",
        f"dkim={C} ({C}) header.i={C}@{C} header.{C}={C}",
        f"arc={C} (i=1 {C}={C} dmarc={C} fromdomain={C})",
        f"spf={C} (domain of {C}@{C} designates {C}) smtp.mailfrom={C}@{C} {C}",
        f"dmarc={C} ({C}={C}) header.from={C}.example",
        C,
        sender=f"From: {C}@{C}.example",
    ),
    gmail(f"dmarc=pass (p={C} dis={C}) header.from={C}.example {C}.{C}={C}", sender=C),
    gmail(f'spf=pass "{C}', f"\\{C}", sender=f"From: {C}, <{C}@{C}>\rFrom: {C}"),
    f"{C}\0{C}\r{C}: {C}\n {C}\n\n{C}".encode(),
    C.encode(),
    f" {C}\r\n{C}: {C}\r\n\r\n{C}".encode(),
    C.encode() * 100_000,
]


def run(capsys, *arguments):
    code = script.main(list(arguments))
    captured = capsys.readouterr()
    assert captured.err == ""
    return code, captured.out


def fixed_shape():
    counts = Counts()
    start = "Reading. This can take a few minutes. Stop with Ctrl+C.\n"
    middle = "Messages with each trait. One message can have several.\n\n"
    return shape(f"{start}{middle}{counts.report()}\n")


def test_no_text_from_a_message_reaches_the_output(mailbox, capsys):
    mailbox(*HOSTILE, lambda i: reply(gmail(*USUAL), i, [C, "INBOX"]))
    code, output = run(capsys)
    assert code == 0
    assert count_of(output, Reading.COUNTED) == [len(HOSTILE), len(HOSTILE)]
    assert count_of(output, Reading.TOO_LONG) == [1, 1]
    assert C.lower() not in output.lower()
    # The strongest check: apart from the numbers, it is the same for every mailbox.
    assert shape(output) == fixed_shape()


def test_random_mail_only_changes_the_numbers():
    rng = random.Random(7)
    pieces = [DKIM, ARC, SPF, DMARC, FROM, "Authentication-Results: mx.google.com;"]
    pieces += ["Return-Path: <", C, "dmarc=", "arc=pass (", "header.from=", "\r\n", ";"]
    pieces += list('\r\n\t "\\()<>@,;:.=\0é')
    counts = Counts()
    labels = {label for section in SECTIONS.values() for label in section}
    for _ in range(5_000):
        text = "".join(rng.choices(pieces, k=rng.randrange(30)))
        for raw in (text, f"{results(text)}\r\n{FROM}\r\n\r\n"):
            found = traits(raw.encode())
            assert found <= labels
            counts.add(found)
    assert shape(counts.report()) == shape(Counts().report())


# The script


def test_the_inbox_is_counted_separately(mailbox, capsys):
    failed = gmail("dmarc=fail header.from=example.com")
    google = mailbox(
        gmail(*USUAL),
        failed,
        gmail(SPF),
        lambda i: reply(failed, i, ["SPAM"]),
        lambda i: reply(mail(), i, ["SENT", "INBOX"]),
        lambda i: reply(mail(), i, ["CHAT"]),
    )
    code, output = run(capsys)
    assert code == 0
    assert count_of(output, Reading.COUNTED) == [4, 3]
    assert count_of(output, Dmarc.FAIL) == [2, 1]
    assert count_of(output, Dmarc.MISSING) == [1, 1]
    assert count_of(output, App.PASSED) == [1, 1]
    assert count_of(output, Reading.NOT_RECEIVED) == [2, 0]
    [query] = google.queries(LIST)
    assert query == {
        "q": ["-in:sent -in:draft"],
        "maxResults": ["200"],
        "includeSpamTrash": ["true"],
    }
    sent = {(host, method) for method, host, *_ in google.requests}
    assert sent == {("gmail.googleapis.com", "GET"), ("oauth2.googleapis.com", "POST")}


def test_a_bad_message_is_counted_and_skipped(mailbox, capsys, monkeypatch):
    real = sender_check.read_sender

    def fail_on_one(raw):
        if b"BREAK" in raw:
            raise ValueError(f"{C} in an error")
        return real(raw)

    monkeypatch.setattr(sender_check, "read_sender", fail_on_one)
    mailbox(
        gmail(*USUAL, subject="BREAK"),
        lambda i: (404, {}),
        lambda i: (200, {"id": i, "raw": "!", "historyId": "1"}),
        gmail(*USUAL),
    )
    code, output = run(capsys)
    assert code == 0
    for label in (Reading.FAILED, Reading.GONE, Reading.NOT_FETCHED, Reading.COUNTED):
        assert count_of(output, label)[0] == 1
    assert shape(output) == fixed_shape()


def test_it_gives_up_after_a_few_failures_and_shows_what_it_has(mailbox, capsys):
    bad = [lambda i: (200, {"id": i})] * 5
    google = mailbox(gmail(*USUAL), *bad)
    code, output = run(capsys)
    assert code == 1
    assert output.endswith("\nFailed: Google's reply can't be read\n")
    assert count_of(output, Reading.COUNTED) == [1, 1]
    assert len(google.queries(f"{LIST}/CANARY4")) == 0


def test_an_error_of_the_account_stops_it(mailbox, capsys):
    google = mailbox(gmail(*USUAL))
    google.answers[LIST] = [(403, {"error": {"errors": [], "message": C}})]
    assert run(capsys)[1].endswith("\nFailed: Google refused the request\n")


@pytest.mark.parametrize("data", [{"messages": C}, {"messages": [C]}])
def test_an_odd_list(mailbox, capsys, data):
    mailbox().answers[LIST] = [(200, data)]
    code, output = run(capsys)
    assert (code, C in output) == (1, False)


def test_an_odd_id_is_not_shown(mailbox, capsys):
    mailbox().answers[LIST] = [(200, {"messages": [{"id": f"{C}/../x"}, {}]})]
    code, output = run(capsys)
    assert (code, C in output) == (1, False)


def test_an_empty_mailbox(mailbox, capsys):
    mailbox()
    code, output = run(capsys)
    assert code == 0
    assert output.endswith("\nNo messages were counted.\n")


@pytest.mark.parametrize(
    ("error", "end"),
    [
        (KeyboardInterrupt(C), "Stopped."),
        (RuntimeError(C), "Failed: an unexpected error"),
    ],
)
def test_ctrl_c_and_surprises_show_the_counts_but_no_content(
    mailbox, capsys, monkeypatch, error, end
):
    mailbox(gmail(*USUAL), gmail(*USUAL))
    read = script.Gmail.message
    calls = []

    def stop(box, message_id):
        calls.append(message_id)
        if len(calls) == 2:
            raise error
        return read(box, message_id)

    monkeypatch.setattr(script.Gmail, "message", stop)
    code, output = run(capsys)
    assert code == 1
    assert count_of(output, Reading.COUNTED) == [1, 1]
    assert shape(output) == f"{fixed_shape()}\n{end}\n"


def test_the_time_limit(mailbox, capsys, monkeypatch):
    mailbox(gmail(*USUAL))
    monkeypatch.setattr(sender_check, "MAX_SECONDS", -1)
    code, output = run(capsys)
    assert code == 1
    assert "Stopped at the time limit" in output


@pytest.mark.parametrize("number", ["0", "501", "-1", "x", "1e2", ""])
def test_the_number_of_messages_has_limits(number, capsys):
    with pytest.raises(SystemExit):
        script.main(["--messages", number])
    assert "Traceback" not in capsys.readouterr().err


def test_only_test_emails_are_counted(mailbox, capsys):
    google = mailbox(
        gmail(*USUAL, subject="Re: Inbox-Guard-Test-3"),
        gmail(*USUAL, subject="inbox-guard-test-1"),
        gmail(*USUAL, subject="inbox-guard-test-33"),
        gmail(*USUAL, subject=C),
    )
    code, output = run(capsys, "--test", "3", "--messages", "50")
    assert code == 0
    assert count_of(output, Reading.COUNTED) == [1, 1]
    assert count_of(output, Reading.NOT_A_TEST) == [3, 3]
    assert Dmarc.FAIL not in output  # only what is there
    [query] = google.queries(LIST)
    assert query["q"] == ['-in:sent -in:draft subject:"inbox-guard-test-3"']
    assert query["maxResults"] == ["50"]
    assert count_of(run(capsys, "--test", "all")[1], Reading.COUNTED) == [2, 2]


def test_the_document_lists_every_test_email():
    text = (ROOT / "docs/SENDER_TESTS.md").read_text()
    marks = set(re.findall(rf"{sender_check.TEST_MARK}-(\d+)", text))
    assert marks == {str(number) for number in sender_check.TESTS}


def test_as_a_program_it_shows_no_traceback(tmp_path):
    # With an empty home folder there is no sign-in, so nothing is sent.
    file = ROOT / "scripts/check_sender_header.py"
    environment = os.environ | {"HOME": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, file], env=environment, capture_output=True, text=True
    )
    assert done.returncode == 1
    assert "Failed: " in done.stdout
    assert done.stderr == ""
    assert not list(tmp_path.rglob("*.json"))
