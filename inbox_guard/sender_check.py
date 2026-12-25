"""Counts how Gmail writes its sender check, without showing anything from an email.

`traits` turns an email into a set of fixed labels, and `Counts` only counts labels. So
no text from an email can get into the report: it is made of the labels below, which are
all written here, and whole numbers. Anything unexpected has a label such as "another
form".

Small counts are not merged, because the rare forms are what this is for. The counts do
say a little about the mailbox, such as how much of its mail is from gmail.com, so the
script tells the user to look at them before sharing them.

A header with Gmail's name isn't surely Gmail's. If Gmail added none, the topmost one
can be the sender's own or an old one. No label can prove which it is.
"""

import re
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import pairwise

from inbox_guard.gmail import Gmail, MessageGone, _left, _problem
from inbox_guard.google_http import TIMEOUT_SECONDS, GoogleError, Problem, get_gmail
from inbox_guard.google_sign_in import access_token
from inbox_guard.headers import MAX_HEADERS
from inbox_guard.sender import GMAIL, Sender, normalise_address, read_sender

DEFAULT_MESSAGES = 200
MAX_MESSAGES = 500  # what Gmail lists in one go
MAX_SECONDS = 1800  # looked at before each message
MAX_RESULTS_CHARS = 16_000  # of the Authentication-Results header that is read
MAX_FAILURES = 3  # in a row, before it stops trying

TEST_MARK = "inbox-guard-test"  # in the subject, as in "inbox-guard-test-3"
TESTS = range(1, 12)  # docs/SENDER_TESTS.md lists them


class Reading(StrEnum):
    COUNTED = "messages counted below"
    TOO_LONG = "not counted: headers too long"
    FAILED = "not counted: this script failed on it"
    NOT_FETCHED = "not counted: Gmail's reply was too long, too slow or unreadable"
    GONE = "not counted: deleted in the meantime"
    NOT_RECEIVED = "not counted: sent mail, a draft or a chat"
    NOT_A_TEST = "not counted: no test mark in the subject"


class Header(StrEnum):
    MISSING = "no Authentication-Results header"
    GMAIL_TOP = "the topmost one has Gmail's name (can be forged or copied)"
    OTHER_TOP = "the topmost one has another name, but a lower one has Gmail's"
    NO_GMAIL = "there are some, but none has Gmail's name"
    SEVERAL = "several of them, with any name"
    SEVERAL_GMAIL = "several with Gmail's name"
    VERSION = "Gmail's name on top is followed by a version number"
    ODD_NAME = "the topmost one has Gmail's name in another form"


class Sign(StrEnum):
    BY_GMAIL = 'the nearest Received above it says "by mx.google.com" (a good sign)'
    MORE_BY_GMAIL = 'several Received above it say "by mx.google.com" (one is usual)'
    NOT_BY_GMAIL = "the nearest Received above it doesn't say that"
    NO_RECEIVED = "there is no Received above it"
    SENDERS_ABOVE = "a header that senders write is above it, such as From or Subject"
    ANOTHER_ABOVE = "a header that we didn't expect is above it"


class Doubt(StrEnum):
    NOT_BY_GMAIL = 'pass, but the nearest Received doesn\'t say "by mx.google.com"'
    NO_RECEIVED = "pass, but no Received above it, as may be so for imported mail"
    SENDERS_ABOVE = "pass, but a header that senders write is above it"
    ANOTHER_ABOVE = "pass, but a header that we didn't expect is above it"
    MORE_BY_GMAIL = 'pass, but several Received above it say "by mx.google.com"'
    FETCHED = "pass, on mail fetched from another account"
    FORWARDED = "pass, on mail that was forwarded automatically"


class Kind(StrEnum):
    FETCHED = "fetched from another account (X-Gmail-Fetch-Info)"
    FETCHED_BAD = "fetched, without Gmail's name on top"
    FORWARDED = "forwarded automatically (X-Forwarded-For)"
    FORWARDED_BAD = "forwarded, without Gmail's name on top"
    NO_RECEIVED = "no Received header (imported mail can't be recognised for sure)"
    NO_RECEIVED_BAD = "no Received header, without Gmail's name on top"
    GMAIL = "from an address at gmail.com"
    GMAIL_BAD = "from an address at gmail.com, without Gmail's name on top"


class Methods(StrEnum):
    DKIM = "dkim is there"
    ARC = "arc is there"
    SPF = "spf is there"
    DMARC = "dmarc is there"
    DARA = "dara is there"
    ANOTHER = "another method is there"
    ARC_AGAIN = "arc more than once"
    SPF_AGAIN = "spf more than once"
    DMARC_AGAIN = "dmarc more than once"
    IN_ORDER = "dkim, arc, spf and dmarc are in this order, as far as they are there"
    OTHER_ORDER = "they are in another order"
    DMARC_LAST = "dmarc is the last result"
    KNOWN_AFTER = "dkim, arc or spf after dmarc"
    DARA_AFTER = "dara after dmarc"
    ANOTHER_AFTER = "another method after dmarc"
    NOT_A_RESULT = "a part that isn't written as a result"


class Dmarc(StrEnum):
    PASS = "dmarc=pass"
    FAIL = "dmarc=fail"
    NONE = "dmarc=none"
    ANOTHER = "dmarc with another result"
    MISSING = "Gmail's result has no dmarc, as may be so without a DMARC record"
    NO_HEADER = "no header with Gmail's name on top"
    POLICY = "its comment is (p=... sp=... dis=...), with or without sp"
    NO_COMMENT = "it has no comment"
    OTHER_COMMENT = "it has a comment in another form"
    ELSEWHERE = 'the word "dmarc" is also outside of dmarc results and ARC comments'


class Domain(StrEnum):
    SAME = "header.from is the From domain"
    PARENT = "header.from is a parent of the From domain"
    OTHER = "header.from is something else"
    MISSING = "the dmarc result has no header.from"
    UNCLEAR = "there is a header.from, but no clear sender to compare it with"


class Arc(StrEnum):
    NO_COMMENT = "arc without a comment"
    WITHOUT_DMARC = 'arc with a comment that has no "dmarc"'
    EXPECTED = 'arc with "dmarc" in its comment, in the form that the code expects'
    KNOWN_PARTS = "that form, with only the parts we remember (i, spf, spfdomain, ...)"
    OTHER_FORM = 'arc with "dmarc" in its comment, in another form'


class Spf(StrEnum):
    PASS = "spf=pass"
    FAIL = "spf=fail"
    SOFTFAIL = "spf=softfail"
    NEUTRAL = "spf=neutral"
    NONE = "spf=none"
    ANOTHER = "spf with another result"
    NO_MAILFROM = "spf without smtp.mailfrom"
    AGREES = "the comment and smtp.mailfrom name the same sender"
    QUOTES_DIFFER = "the comment and smtp.mailfrom differ only in quote marks"
    DISAGREES = "the comment and smtp.mailfrom differ"
    OTHER_COMMENT = "no comment, or one in another form"
    IS_RETURN_PATH = "smtp.mailfrom is the address in Return-Path"
    QUOTED_RETURN_PATH = "smtp.mailfrom and Return-Path differ only in quote marks"
    SHORTENED = "smtp.mailfrom is only the start of the address in Return-Path"
    NOT_RETURN_PATH = "smtp.mailfrom isn't the address in Return-Path"
    NO_RETURN_PATH = "no address in a Return-Path above it"


class Values(StrEnum):
    ONLY_DOMAIN = "a DKIM identity (header.i) that is only @ and a domain"
    WITH_NAME = "a DKIM identity with something before the @"
    ODD_IDENTITY = "a DKIM identity in another form"
    QUOTED_MAILFROM = "a quote mark in smtp.mailfrom"
    QUOTED_IDENTITY = "a quote mark in header.i"
    QUOTED_FROM = "a quote mark in header.from"
    QUOTED_COMMENT = "a quote mark in a comment"
    BACKSLASH = "a backslash anywhere"
    DOTS = "three dots anywhere, as in a shortened value"
    NOT_ASCII = "a byte that isn't ASCII"
    CONTROL = "a control character other than a tab"
    LEFT_OVER = "a result with loose text next to its values"
    UNCLEAN = "a quote or comment that never ends or is out of place, or it is too long"
    OTHER_INDENT = "a folded line that doesn't start with exactly 7 spaces"
    SEMICOLON = 'a folded line with a ";" before its end. MAY BE ADDED BY THE SENDER'
    NO_SEMICOLON = 'a folded line after a line that doesn\'t end with ";"'


class Odd(StrEnum):
    BARE_CR = "a bare carriage return in the headers"
    NULL = "a null byte in the headers"
    FOLDED_START = "the first line is a folded one"
    MALFORMED = "a line that is no header"
    CRLF = "every header line ends with CR LF"
    LF = "every header line ends with LF only"
    MIXED = "header lines end in both ways"
    NO_FROM = "no From header"
    SEVERAL_FROM = "several From headers"
    FROM_NOBODY = "one From header, which names no usable address"
    FROM_SEVERAL = "one From header, which may name several addresses"
    FROM_UNCLEAR = "one From header with one address, but malformed"


class App(StrEnum):
    ESTABLISHED = "a clear sender"
    PASSED = "a clear sender and a DMARC pass, if the header is really Gmail's"
    NO_SENDER = "no pass: no clear sender"
    NO_HEADER = "no pass: no header with Gmail's name on top"
    UNCLEAN = "no pass: Gmail's result can't be read"
    NO_DMARC = "no pass: Gmail's result has no dmarc"
    NOT_PASSED = "no pass: dmarc isn't a pass"
    OTHER_DOMAIN = "no pass: header.from isn't the From domain"
    REPEATED = 'no pass: "dmarc" is there too often'
    # tests/test_sender_check.py shows what causes these two.
    UNKNOWN = "no pass: written in another way. THE CODE MAY EXPECT THE WRONG FORMAT"
    SURPRISE = "pass, though oddly written. THE CODE MAY BE TOO TRUSTING"


SECTIONS = {
    "Messages": Reading,
    "The Authentication-Results header": Header,
    "If the topmost one has Gmail's name: is it really Gmail's?": Sign,
    "Kinds of mail": Kind,
    "The results in it, if it has Gmail's name": Methods,
    "The DMARC result": Dmarc,
    "The domain in the DMARC result": Domain,
    "The ARC result": Arc,
    "The SPF result": Spf,
    "How values are written in it": Values,
    "Odd headers": Odd,
    "What the app's own code (read_sender) finds": App,
    "Passes that may rest on a forged or copied header": Doubt,
}

# What we expect Gmail to write above its results.
_GMAILS = {
    "delivered-to",
    "received",
    "x-received",
    "x-google-smtp-source",
    "arc-seal",
    "arc-message-signature",
    "arc-authentication-results",
    "return-path",
    "received-spf",
}
_SENDERS = {
    *("from", "to", "cc", "subject", "date", "message-id", "reply-to", "sender"),
    *("mime-version", "content-type", "dkim-signature", "list-id"),
}
# By method: it is there, it is there again, it comes after dmarc.
_METHODS = {
    "dkim": (Methods.DKIM, None, Methods.KNOWN_AFTER),
    "arc": (Methods.ARC, Methods.ARC_AGAIN, Methods.KNOWN_AFTER),
    "spf": (Methods.SPF, Methods.SPF_AGAIN, Methods.KNOWN_AFTER),
    "dmarc": (Methods.DMARC, Methods.DMARC_AGAIN, None),
    "dara": (Methods.DARA, None, Methods.DARA_AFTER),
}
_ORDER = ["dkim", "arc", "spf", "dmarc"]
_DMARC = {"pass": Dmarc.PASS, "fail": Dmarc.FAIL, "none": Dmarc.NONE}
_SPF = {
    "pass": Spf.PASS,
    "fail": Spf.FAIL,
    "softfail": Spf.SOFTFAIL,
    "neutral": Spf.NEUTRAL,
    "none": Spf.NONE,
}

_HEADERS_END = re.compile(rb"^\r*\n", re.MULTILINE)
_HEADER = re.compile(rb"([!-9;-~]+)[ \t]*:(.*)", re.DOTALL)
_TOKEN = re.compile(r'[^"()\\;]+|\\.|.', re.DOTALL)
_RESULT = re.compile(
    r"\s*([a-z0-9_-]+)(?:\s*/\s*[0-9]+)?\s*=\s*([a-z]+)(?=\s|$)(.*)",
    re.DOTALL | re.ASCII,
)
_VALUE = r'("(?:[^"\\]|\\.)*"\S*|\S+)'  # one value, which may be quoted
_PROPERTY = re.compile(rf"(?<!\S)([a-z]+\.[a-z0-9_-]+)={_VALUE}")
_POLICY = re.compile(r"\s*p=[a-z]+( sp=[a-z]+)? dis=[a-z]+\s*")
_SPF_SENDER = re.compile(rf"\bdomain of (?:transitioning )?{_VALUE}(?=\s|$)")
_BY_GMAIL = re.compile(r"\bby mx\.google\.com(?=[\s;]|$)", re.IGNORECASE)
_LOWER = {ord(c): ord(c.lower()) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
_ARC_KNOWN = re.compile(
    r"\s*i=[0-9]+( (spf|spfdomain|dkim|dkdomain|dmarc|fromdomain)=[^\s()\"\\;]+)*\s*"
)


@dataclass(frozen=True)
class _Result:
    """One result in the header, in lower case. Kept out of every repr."""

    method: str = field(repr=False)
    result: str = field(repr=False)
    values: dict[str, str] = field(repr=False)
    comments: list[str] = field(repr=False)
    left_over: bool


class Counts:
    """How many messages have each label: all of them, and those in the inbox."""

    def __init__(self):
        self.all: Counter[StrEnum] = Counter()
        self.inbox: Counter[StrEnum] = Counter()

    def add(self, labels: Iterable[StrEnum], in_inbox: bool = False) -> None:
        labels = set(labels)
        self.all.update(labels)
        if in_inbox:
            self.inbox.update(labels)

    def report(self, *, zeros: bool = True) -> str:
        """Only the fixed labels in SECTIONS and whole numbers."""
        lines = [f"{'all':>6} {'inbox':>6}"]
        for title, labels in SECTIONS.items():
            shown = [label for label in labels if zeros or self.all[label]]
            if shown:
                lines += ["", title]
            for label in shown:
                lines.append(f"{self.all[label]:6d} {self.inbox[label]:6d}  {label}")
        return "\n".join(lines)


# Reading the mailbox


def count_messages(
    box: Gmail, counts: Counts, limit: int, test: str | None = None
) -> bool:
    """Add up to `limit` recent messages to the counts. Raises GoogleError.

    The answer is False if there was no time for all of them.
    `test` is "all" or a number, to count only the test emails. What was counted before
    an error, or before the user stopped it, stays in `counts`.
    """
    deadline = time.monotonic() + MAX_SECONDS
    failures = 0
    for message_id in recent_ids(access_token().value, limit, test):
        if time.monotonic() > deadline:
            return False
        try:
            message = box.message(message_id)
        except MessageGone:
            counts.add([Reading.GONE])
            continue
        except GoogleError as error:
            failures += 1
            one_message = (Problem.TOO_LONG, Problem.UNREADABLE, Problem.UNREACHABLE)
            if error.problem not in one_message or failures == MAX_FAILURES:
                raise
            counts.add([Reading.NOT_FETCHED])
            continue
        failures = 0
        if message.labels & {"SENT", "DRAFT", "CHAT"}:
            counts.add([Reading.NOT_RECEIVED])
            continue
        try:
            labels = traits(message.raw, test)
        except Exception:  # whose text may hold a part of the email
            labels = {Reading.FAILED}
        counts.add(labels, "INBOX" in message.labels)
    return True


def ask_gmail(path: str, query: dict, token: str, end: float | None = None) -> dict:
    """One small reply. This tries only once, as the user can start the script again.

    `end` is when the whole run has to be done, as time.monotonic().
    """
    seconds = TIMEOUT_SECONDS if end is None else _left(end, TIMEOUT_SECONDS)
    reply = get_gmail(path, query, token, seconds=seconds)
    if reply.status != 200:
        raise GoogleError(_problem(reply))
    return reply.json()


def items_in(data: dict, name: str) -> list[dict]:
    """A list of objects. Google leaves an empty one out."""
    items = data.get(name, [])
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise GoogleError(Problem.UNREADABLE)
    return items


def recent_ids(
    token: str, limit: int, test: str | None = None, end: float | None = None
) -> list[str]:
    """The newest messages first, with spam and trash, as those are real mail too."""
    search = "-in:sent -in:draft"
    if test:
        search += f' subject:"{TEST_MARK if test == "all" else f"{TEST_MARK}-{test}"}"'
    query = {"q": search, "maxResults": limit, "includeSpamTrash": "true"}
    items = items_in(ask_gmail("messages", query, token, end), "messages")
    ids = [item.get("id") for item in items[:limit]]
    if not all(isinstance(i, str) for i in ids):
        raise GoogleError(Problem.UNREADABLE)
    return ids  # what they may hold is checked before each request


# Reading one message


def traits(raw: bytes, test: str | None = None) -> set[StrEnum]:
    """Every label that fits this email."""
    end = _HEADERS_END.search(raw, 0, MAX_HEADERS)
    if not end and len(raw) > MAX_HEADERS:
        return {Reading.TOO_LONG}
    top = raw[: end.start()] if end else raw
    found, malformed = _headers(top)
    if test and not _is_test(found, test):
        return {Reading.NOT_A_TEST}
    sender = read_sender(raw)
    labels = {Reading.COUNTED} | _odd(top, found, sender)
    if malformed:
        labels.add(Odd.MALFORMED)

    names = [name for name, _ in found]
    results = [_value(lines) for name, lines in found if name == _RESULTS]
    servers = [_server(value) for value in results]
    named_gmail = [server in (GMAIL, f"{GMAIL} 1") for server in servers]
    on_top = named_gmail[:1] == [True]
    if not results:
        labels.add(Header.MISSING)
    elif on_top:
        labels.add(Header.GMAIL_TOP)
        labels |= _signs(found[: names.index(_RESULTS)])
        if servers[0] != GMAIL:
            labels.add(Header.VERSION)
    else:
        labels.add(Header.OTHER_TOP if any(named_gmail) else Header.NO_GMAIL)
        if GMAIL in servers[0].translate(_LOWER):
            labels.add(Header.ODD_NAME)
    if len(results) > 1:
        labels.add(Header.SEVERAL)
    if sum(named_gmail) > 1:
        labels.add(Header.SEVERAL_GMAIL)
    labels |= _kinds(names, sender, on_top)

    if sender.established:
        labels.add(App.ESTABLISHED)
    if not on_top:
        labels.add(Dmarc.NO_HEADER)
        reason = App.NO_HEADER
    else:
        lines = next(lines for name, lines in found if name == _RESULTS)
        more, reason = _topmost(lines, _return_path(found), sender)
        labels |= more
    if sender.passed_dmarc:
        labels.add(App.PASSED)
        labels |= {doubt for sign, doubt in _DOUBTS.items() if sign in labels}
        if reason:
            labels.add(App.SURPRISE)
    elif sender.established:
        labels.add(reason or App.UNKNOWN)
    else:
        labels.add(App.NO_SENDER)
    return labels


_RESULTS = "authentication-results"
_DOUBTS = {
    Sign.NOT_BY_GMAIL: Doubt.NOT_BY_GMAIL,
    Sign.NO_RECEIVED: Doubt.NO_RECEIVED,
    Sign.SENDERS_ABOVE: Doubt.SENDERS_ABOVE,
    Sign.ANOTHER_ABOVE: Doubt.ANOTHER_ABOVE,
    Sign.MORE_BY_GMAIL: Doubt.MORE_BY_GMAIL,
    Kind.FETCHED: Doubt.FETCHED,
    Kind.FORWARDED: Doubt.FORWARDED,
}


def _headers(top: bytes) -> tuple[list[tuple[str, list[bytes]]], bool]:
    """Lower-case names with their lines, and whether any line is no header.

    This finds the same headers as inbox_guard.headers, which doesn't keep the lines.
    """
    found: list[tuple[str, list[bytes]]] = []
    lines: list[bytes] = []  # of the current header
    malformed = False
    for line in top.removesuffix(b"\n").split(b"\n"):
        line = line.rstrip(b"\r")
        if line[:1] in (b" ", b"\t"):
            lines.append(line)
        elif match := _HEADER.fullmatch(line):
            lines = [match[2]]
            found.append((match[1].decode("ascii").lower(), lines))
        else:
            malformed = malformed or bool(line)
            lines = []
    return found, malformed


def _value(lines: list[bytes]) -> str:
    joined = b" ".join(line.strip() for line in lines).strip()
    return joined.decode("utf-8", "surrogateescape")


def _server(value: str) -> str:
    """The name of the server that the header says it is from."""
    parts, _ = _parts(value[:MAX_RESULTS_CHARS])
    return "".join(parts[0][0]).strip()


def _is_test(found: list[tuple[str, list[bytes]]], test: str) -> bool:
    number = "|".join(map(str, TESTS)) if test == "all" else re.escape(test)
    mark = re.compile(rf"{TEST_MARK}-({number})(?![0-9])", re.IGNORECASE)
    return any(mark.search(_value(v)) for name, v in found if name == "subject")


def _odd(
    top: bytes, found: list[tuple[str, list[bytes]]], sender: Sender
) -> set[StrEnum]:
    labels: set[StrEnum] = set()
    if re.search(rb"\r(?!\n)", top):
        labels.add(Odd.BARE_CR)
    if b"\0" in top:
        labels.add(Odd.NULL)
    if top[:1] in (b" ", b"\t"):
        labels.add(Odd.FOLDED_START)
    both, all_ends = top.count(b"\r\n"), top.count(b"\n")
    if all_ends:
        some = Odd.MIXED if both else Odd.LF
        labels.add(Odd.CRLF if both == all_ends else some)
    senders = sum(name == "from" for name, _ in found)
    if senders != 1:
        labels.add(Odd.SEVERAL_FROM if senders else Odd.NO_FROM)
    elif not sender.established and Odd.BARE_CR not in labels:
        # A bare CR anywhere is reason enough for read_sender to find no clear sender.
        addresses = len(sender.addresses)
        several = Odd.FROM_SEVERAL if addresses else Odd.FROM_NOBODY
        labels.add(Odd.FROM_UNCLEAR if addresses == 1 else several)
    return labels


def _signs(above: list[tuple[str, list[bytes]]]) -> set[StrEnum]:
    names = {name for name, _ in above}
    received = [_value(lines) for name, lines in above if name == "received"]
    labels: set[StrEnum] = set()
    by_gmail = [bool(_BY_GMAIL.search(value)) for value in received]
    if not received:
        labels.add(Sign.NO_RECEIVED)
    elif not by_gmail[-1]:
        labels.add(Sign.NOT_BY_GMAIL)
    elif sum(by_gmail) == 1:
        labels.add(Sign.BY_GMAIL)
    if sum(by_gmail) > 1:  # then the nearest one may be the sender's
        labels.add(Sign.MORE_BY_GMAIL)
    if names & _SENDERS:
        labels.add(Sign.SENDERS_ABOVE)
    if names - _SENDERS - _GMAILS:
        labels.add(Sign.ANOTHER_ABOVE)
    return labels


def _kinds(names: list[str], sender: Sender, on_top: bool) -> set[StrEnum]:
    at_gmail = (sender.established or "").endswith("@gmail.com")
    labels = set()
    for fits, kind, bad in (
        ("x-gmail-fetch-info" in names, Kind.FETCHED, Kind.FETCHED_BAD),
        ("x-forwarded-for" in names, Kind.FORWARDED, Kind.FORWARDED_BAD),
        ("received" not in names, Kind.NO_RECEIVED, Kind.NO_RECEIVED_BAD),
        (at_gmail, Kind.GMAIL, Kind.GMAIL_BAD),
    ):
        if fits:
            labels |= {kind} if on_top else {kind, bad}
    return labels


def _return_path(found: list[tuple[str, list[bytes]]]) -> str | None:
    """The envelope sender that is above the results, if there is one."""
    for name, lines in found:
        if name == _RESULTS:
            break
        if name == "return-path":
            return (
                _value(lines).removeprefix("<").removesuffix(">").translate(_LOWER)
                or None
            )
    return None


def _topmost(
    lines: list[bytes], return_path: str | None, sender: Sender
) -> tuple[set[StrEnum], StrEnum | None]:
    """The labels for the topmost header, and why it isn't a pass, or None if it is."""
    value = _value(lines).translate(_LOWER)
    labels = _folds(lines)
    for label, pattern in (
        (Values.BACKSLASH, r"\\"),
        (Values.DOTS, r"\.\.\.|\u2026"),
        (Values.NOT_ASCII, r"[^\x00-\x7f]"),
        (Values.CONTROL, r"[\x00-\x08\x0a-\x1f\x7f]"),
    ):
        if re.search(pattern, value):
            labels.add(label)
    results, whole = _results(value)
    if results is None:
        return labels | {Values.UNCLEAN}, App.UNCLEAN
    if not whole:
        labels.add(Methods.NOT_A_RESULT)
    labels |= _methods([result.method for result in results])
    for result in results:
        labels |= _values(result)
        if result.method == "arc":
            labels |= _arc(result)
        elif result.method == "spf":
            labels |= _spf(result, return_path)

    checks = [result for result in results if result.method == "dmarc"]
    in_arc = [
        count
        for result in results
        if result.method == "arc"
        if (count := " ".join(result.comments).count("dmarc"))
    ]
    if value.count("dmarc") > len(checks) + sum(in_arc):
        labels.add(Dmarc.ELSEWHERE)
    if not checks:
        labels.add(Dmarc.MISSING)
        return labels, App.NO_DMARC
    domain = (sender.established or "").rpartition("@")[2]
    for check in checks:
        labels |= _dmarc(check, domain)
    # The code gives up on any repeat, except in one ARC comment of the right form.
    repeated = len(checks) > 1 or len(in_arc) > 1
    if repeated or labels & {Dmarc.ELSEWHERE, Arc.OTHER_FORM}:
        return labels, App.REPEATED
    if checks[0].result != "pass":
        return labels, App.NOT_PASSED
    if not domain or _domain(checks[0].values.get("header.from", "")) != domain:
        return labels, App.OTHER_DOMAIN
    return labels, None


def _folds(lines: list[bytes]) -> set[StrEnum]:
    """Signs that the header goes on with something that Gmail didn't write.

    A sender who knows how Gmail folds can avoid all of them.
    """
    labels: set[StrEnum] = set()
    for before, line in pairwise(lines):
        if not re.match(rb" {7}(?![ \t])", line):
            labels.add(Values.OTHER_INDENT)
        if b";" in line.rstrip()[:-1]:
            labels.add(Values.SEMICOLON)
        if not before.rstrip().endswith(b";"):
            labels.add(Values.NO_SEMICOLON)
    return labels


def _domain(text: str) -> str:
    """The form in which the app compares domains, or "" if it isn't one."""
    return (normalise_address(f"a@{text}") or "").rpartition("@")[2]


def _parts(value: str) -> tuple[list[tuple[list[str], list[str]]], bool]:
    """What is between the ";", as text and comments, and whether all of it is clear."""
    parts: list[tuple[list[str], list[str]]] = [([], [])]
    comment: list[str] = []
    depth, quoted = 0, False
    for token in _TOKEN.findall(value):
        text, comments = parts[-1]
        if quoted:
            text.append(token)
            quoted = token != '"'
        elif depth:
            depth += (token == "(") - (token == ")")
            if depth:
                comment.append(token)
            else:
                comments.append("".join(comment))
                text.append(" ")
        elif token == "(":
            depth, comment = 1, []
        elif token == ";":
            parts.append(([], []))
        elif token == ")" or token[0] == "\\":
            return parts, False
        else:
            text.append(token)
            quoted = token == '"'
    return parts, not quoted and not depth


def _results(value: str) -> tuple[list[_Result] | None, bool]:
    """The results, and whether every part was one. None if it can't be read."""
    if len(value) > MAX_RESULTS_CHARS:
        return None, False
    parts, clean = _parts(value)
    if not clean:
        return None, False
    results, whole = [], True
    for text, comments in parts[1:]:  # the first is the server's name
        joined = "".join(text)
        if match := _RESULT.fullmatch(joined):
            values = dict(_PROPERTY.findall(match[3]))
            left_over = bool(_PROPERTY.sub("", match[3]).strip())
            results.append(_Result(match[1], match[2], values, comments, left_over))
        elif joined.strip() or comments:
            whole = False
    return results, whole


def _methods(methods: list[str]) -> set[StrEnum]:
    labels: set[StrEnum] = set()
    for method, (there, again, _) in _METHODS.items():
        if method in methods:
            labels.add(there)
        if again and methods.count(method) > 1:
            labels.add(again)
    if set(methods) - set(_METHODS):
        labels.add(Methods.ANOTHER)
    places = [_ORDER.index(method) for method in methods if method in _ORDER]
    if places:
        in_order = places == sorted(places)
        labels.add(Methods.IN_ORDER if in_order else Methods.OTHER_ORDER)
    if "dmarc" in methods:
        after = methods[methods.index("dmarc") + 1 :]
        if not after:
            labels.add(Methods.DMARC_LAST)
        for method in after:
            _, _, label = _METHODS.get(method, (None, None, Methods.ANOTHER_AFTER))
            if label:  # a second dmarc has a label of its own
                labels.add(label)
    return labels


def _values(result: _Result) -> set[StrEnum]:
    labels: set[StrEnum] = set()
    for name, label in (
        ("smtp.mailfrom", Values.QUOTED_MAILFROM),
        ("header.i", Values.QUOTED_IDENTITY),
        ("header.from", Values.QUOTED_FROM),
    ):
        if '"' in result.values.get(name, ""):
            labels.add(label)
    if any('"' in comment for comment in result.comments):
        labels.add(Values.QUOTED_COMMENT)
    if result.left_over:
        labels.add(Values.LEFT_OVER)
    identity = result.values.get("header.i")
    if identity is not None:
        name, at, domain = identity.rpartition("@")
        if not at or not _domain(domain):
            labels.add(Values.ODD_IDENTITY)
        else:
            labels.add(Values.WITH_NAME if name else Values.ONLY_DOMAIN)
    return labels


def _arc(result: _Result) -> set[StrEnum]:
    comments = " ".join(result.comments)
    if not result.comments:
        return {Arc.NO_COMMENT}
    if "dmarc" not in comments:
        return {Arc.WITHOUT_DMARC}
    # As in inbox_guard.sender: one plain comment, "dmarc" once, and nothing after it.
    alone = len(result.comments) == 1 and not result.values and not result.left_over
    if not alone or comments.count("dmarc") > 1 or re.search(r'[()"\\;]', comments):
        return {Arc.OTHER_FORM}
    if _ARC_KNOWN.fullmatch(comments):
        return {Arc.EXPECTED, Arc.KNOWN_PARTS}
    return {Arc.EXPECTED}


def _spf(result: _Result, return_path: str | None) -> set[StrEnum]:
    labels: set[StrEnum] = {_SPF.get(result.result, Spf.ANOTHER)}
    envelope = result.values.get("smtp.mailfrom")
    if envelope is None:
        return labels | {Spf.NO_MAILFROM}
    named = _SPF_SENDER.search(" ".join(result.comments))
    if not named:
        labels.add(Spf.OTHER_COMMENT)
    else:
        same = named[1].replace('"', "") == envelope.replace('"', "")
        other = Spf.QUOTES_DIFFER if same else Spf.DISAGREES
        labels.add(Spf.AGREES if named[1] == envelope else other)
    if return_path is None:
        labels.add(Spf.NO_RETURN_PATH)
    elif envelope == return_path:
        labels.add(Spf.IS_RETURN_PATH)
    elif envelope.replace('"', "") == return_path.replace('"', ""):
        labels.add(Spf.QUOTED_RETURN_PATH)
    else:
        kept = envelope.rstrip(".\u2026")
        start = bool(kept) and return_path.startswith(kept)
        labels.add(Spf.SHORTENED if start else Spf.NOT_RETURN_PATH)
    return labels


def _dmarc(result: _Result, domain: str) -> set[StrEnum]:
    """`domain` is the one in From, or "" if there is no clear sender."""
    labels: set[StrEnum] = {_DMARC.get(result.result, Dmarc.ANOTHER)}
    if not result.comments:
        labels.add(Dmarc.NO_COMMENT)
    elif len(result.comments) == 1 and _POLICY.fullmatch(result.comments[0]):
        labels.add(Dmarc.POLICY)
    else:
        labels.add(Dmarc.OTHER_COMMENT)
    checked = result.values.get("header.from")
    if checked is None:
        labels.add(Domain.MISSING)
    elif not domain:
        labels.add(Domain.UNCLEAR)
    elif (known := _domain(checked)) == domain:
        labels.add(Domain.SAME)
    else:
        parent = bool(known) and domain.endswith(f".{known}")
        labels.add(Domain.PARENT if parent else Domain.OTHER)
    return labels
