"""Public email datasets: what they are, how they are read, and how they are split.

The messages are real people's email. Nothing here prints or logs their content,
and errors name a dataset file, never a message.
"""

import bz2
import codecs
import hashlib
import io
import json
import re
import subprocess
import tarfile
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.errors import MessageError
from email.header import decode_header
from email.parser import BytesParser
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DATASETS = REPO / "datasets"
LOCK = REPO / "datasets.lock.json"

GOOD, SPAM = "good", "spam"
OLD, RECENT = "old", "recent"
TUNING, TEST = "tuning", "test"

MAX_MESSAGE_BYTES = 25_000_000
SHORT_BODY_BYTES = 40  # bodies up to this long don't tie messages together

# Limits that keep a hostile message from taking long to compare.
MAX_SUBJECT_BYTES = 2_000
MAX_PARSED_BYTES = 1_000_000
MAX_COMPARED_BYTES = (
    500_000  # less, as the same content can be parsed up to another point
)
MAX_PARTS = 50
MAX_BOUNDARY_LINES = 1_000


class DatasetError(Exception):
    """A dataset file is missing, changed or unreadable."""


@dataclass(frozen=True)
class DataFile:
    """One download, saved as `name` under datasets/."""

    name: str
    url: str
    kind: str  # "tar", "7z" or "mbox"
    source: str
    label: str
    era: str
    mboxrd: bool = False  # body lines starting "From " were saved with an extra ">"


@dataclass(frozen=True)
class Message:
    id: str
    raw: bytes = field(repr=False)  # so that a traceback or failed test can't show it
    label: str
    source: str
    era: str


@dataclass
class Counts:
    kept: Counter = field(default_factory=Counter)  # (source, label, era, split)
    skipped: Counter = field(default_factory=Counter)  # (source, reason)
    duplicates: Counter = field(default_factory=Counter)  # source
    conflicts: Counter = field(default_factory=Counter)  # source
    groups: Counter = field(default_factory=Counter)  # (label, group)


def _spamassassin(archive: str, source: str, label: str) -> DataFile:
    url = f"https://spamassassin.apache.org/old/publiccorpus/{archive}.tar.bz2"
    return DataFile(f"{archive}.tar.bz2", url, "tar", source, label, OLD)


def _untroubled(period: str) -> DataFile:
    url = f"https://untroubled.org/spam/{period}.7z"
    return DataFile(f"untroubled-{period}.7z", url, "7z", "untroubled", SPAM, RECENT)


def _nazario(year: int) -> DataFile:
    url = f"https://monkey.org/~jose/phishing/phishing-{year}"
    return DataFile(f"nazario-{year}.mbox", url, "mbox", "nazario", SPAM, RECENT)


def _apache(mailing_list: str, month: str) -> DataFile:
    name, domain = mailing_list.split("@")
    url = f"https://lists.apache.org/api/mbox.lua?list={name}&domain={domain}&d={month}"
    project = domain.split(".")[0]
    file_name = f"apache-{name}-{project}-{month}.mbox"
    return DataFile(file_name, url, "mbox", "apache", GOOD, RECENT, mboxrd=True)


# The busiest two lists get fewer months, so that they don't outweigh the rest.
_APACHE_MONTHS = {
    "users@tomcat.apache.org": ("2025-03", "2025-08", "2026-01", "2026-05", "2026-10"),
    "users@kafka.apache.org": ("2025-03", "2025-08", "2026-01", "2026-05", "2026-10"),
    "user@flink.apache.org": ("2025-03", "2025-08", "2026-01", "2026-05", "2026-10"),
    "users@solr.apache.org": ("2025-03", "2025-08", "2026-01", "2026-05", "2026-10"),
    "users@maven.apache.org": ("2025-03", "2025-08", "2026-01", "2026-05", "2026-10"),
    "users@airflow.apache.org": ("2025-03", "2025-08", "2026-01", "2026-05", "2026-10"),
    "users@camel.apache.org": ("2025-03", "2025-08", "2026-01", "2026-05", "2026-10"),
    "users@netbeans.apache.org": (
        "2025-03",
        "2025-08",
        "2026-01",
        "2026-05",
        "2026-10",
    ),
    "users@cloudstack.apache.org": ("2025-08", "2026-10"),
    "announce@apache.org": ("2025-08", "2026-10"),
}

FILES = (
    _spamassassin("20030228_easy_ham", "spamassassin-easy", GOOD),
    _spamassassin("20030228_easy_ham_2", "spamassassin-easy", GOOD),
    _spamassassin("20030228_hard_ham", "spamassassin-hard", GOOD),
    _spamassassin("20030228_spam", "spamassassin-spam", SPAM),
    _spamassassin("20050311_spam_2", "spamassassin-spam", SPAM),
    _untroubled("2025"),
    *(_untroubled(f"2026-{month:02}") for month in range(1, 12)),
    _nazario(2024),
    _nazario(2025),
    *(
        _apache(name, month)
        for name, months in _APACHE_MONTHS.items()
        for month in months
    ),
)


# Files on disk


def read_pins(lock: Path = LOCK) -> dict[str, str]:
    try:
        pins = json.loads(lock.read_text()) if lock.exists() else {}
        if not isinstance(pins, dict):
            raise ValueError
    except (OSError, ValueError) as error:
        kind = type(error).__name__
        raise DatasetError(f"{lock.name} could not be read ({kind})") from None
    return pins


def sha256_of(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def check_file(path: Path, pins: dict[str, str]) -> None:
    """Raise unless the file is present and is the one the lock file pins."""
    try:
        if not path.is_file():
            raise DatasetError(f"{path.name} is missing. Run scripts/get_datasets.py")
        if path.name not in pins:
            raise DatasetError(f"{path.name} has no SHA-256 in the lock file")
        found = sha256_of(path)
    except OSError as error:
        kind = type(error).__name__
        raise DatasetError(f"{path.name} could not be read ({kind})") from None
    if found != pins[path.name]:
        raise DatasetError(f"{path.name} does not match its SHA-256 in the lock file")


# Reading messages. Archives are read in memory and never unpacked to disk.


def _tar_members(data: bytes) -> Iterator[bytes | str]:
    """Each regular file's bytes, or the reason it was skipped."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for member in tar:
            if member.isdir():
                continue
            if not member.isreg():
                yield "not a regular file"
            elif member.name.rsplit("/", 1)[-1] == "cmds":
                yield "not a message"
            elif member.size > MAX_MESSAGE_BYTES:
                yield "too large"
            else:
                yield tar.extractfile(member).read()
        # tarfile stops without an error at a damaged header. A real end is all zeros.
        end = data[tar.offset :]
    if len(end) < tarfile.BLOCKSIZE or end.strip(b"\0"):
        raise tarfile.ReadError("damaged or cut off")


def _unpack_7z(path: Path) -> bytes:
    """Python can't read .7z, so bsdtar turns it into a tar."""
    # bsdtar detects the format itself, and some formats can name any local file.
    with path.open("rb") as file:
        if file.read(6) != b"7z\xbc\xaf\x27\x1c":
            raise DatasetError(f"{path.name} is not a 7z file")
    command = ["bsdtar", "-cf", "-", "--format=pax", f"@{path.resolve()}"]
    try:
        done = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except FileNotFoundError:
        raise DatasetError("bsdtar is needed to read .7z files") from None
    if done.returncode:
        raise DatasetError(f"bsdtar could not read all of {path.name}")
    return done.stdout


# The date in a separator line. Everything in it is bounded, so searching is linear.
_SEPARATOR_DATE = re.compile(
    rb"\d{1,2} \d\d:\d\d(?::\d\d)?(?: [A-Za-z0-9+-]{1,6}){0,2} \d{4}"
)
_FROM_LINE = re.compile(rb"^From [^\n]*\n?", re.MULTILINE)
_BLANK_LINE = (b"\n\n", b"\n\r\n")
_HEADER_START = re.compile(rb"[!-9;-~]+[ \t]*:")


def _separators(data: bytes, mboxrd: bool) -> list[re.Match]:
    """The separator lines.

    Each starts the file or follows a blank line, and has a date. Unless the file
    escapes body lines that start with "From ", it also needs a header after it.
    """
    return [
        line
        for line in _FROM_LINE.finditer(data)
        if (not line.start() or data.endswith(_BLANK_LINE, 0, line.start()))
        and _SEPARATOR_DATE.search(line[0])
        and (mboxrd or _HEADER_START.match(data, line.end()))
    ]


def split_mbox(data: bytes, mboxrd: bool = False) -> Iterator[bytes | str]:
    """Each message without its separator line, or the reason it was skipped."""
    separators = _separators(data, mboxrd)
    if not data.strip():
        yield "empty"
    elif data[: separators[0].start() if separators else None].strip():
        yield "text before the first message"
    ends = [separator.start() for separator in separators[1:]] + [len(data)]
    for separator, end in zip(separators, ends, strict=False):
        raw = data[separator.end() : end]
        # The blank line before the next separator belongs to the mbox.
        if raw.endswith(b"\n\r\n"):
            raw = raw[:-2]
        elif raw.endswith(b"\n\n"):
            raw = raw[:-1]
        if len(raw) > MAX_MESSAGE_BYTES:
            yield "too large"
        elif mboxrd:
            yield re.sub(rb"^>(>*From )", rb"\1", raw, flags=re.MULTILINE)
        else:
            yield raw


def _read(file: DataFile, path: Path) -> Iterator[bytes | str]:
    try:
        if file.kind == "tar":
            yield from _tar_members(bz2.decompress(path.read_bytes()))
        elif file.kind == "7z":
            yield from _tar_members(_unpack_7z(path))
        else:
            yield from split_mbox(path.read_bytes(), file.mboxrd)
    except DatasetError:
        raise
    except Exception as error:
        # The original error can quote a message, so only its type is kept.
        kind = type(error).__name__
        raise DatasetError(f"{path.name} could not be read ({kind})") from None


_HEADERS_END = re.compile(rb"^\r*\n", re.MULTILINE)
_HEADER = re.compile(rb"([!-9;-~]+)[ \t]*:(.*)", re.DOTALL)


def split_headers(raw: bytes) -> tuple[bytes, bytes]:
    """The headers and the body. Only a truly empty line separates them."""
    end = _HEADERS_END.search(raw)
    return (raw[: end.start()], raw[end.end() :]) if end else (raw, b"")


def headers(raw: bytes) -> list[tuple[str, bytes]]:
    """Lower-case names with unfolded values.

    A malformed line is left out, together with the lines that continue it.
    """
    found: list[tuple[str, list[bytes]]] = []
    lines: list[bytes] = []  # of the current header
    for line in split_headers(raw)[0].split(b"\n"):
        if line[:1] in (b" ", b"\t"):
            lines.append(line.strip())
        elif match := _HEADER.fullmatch(line.rstrip(b"\r")):
            lines = [match[2].strip()]
            found.append((match[1].decode("ascii").lower(), lines))
        else:
            lines = []
    return [(name, b" ".join(lines).strip()) for name, lines in found]


def _clean(raw: bytes) -> bytes | str:
    """The message without a leftover mbox separator, or the reason to skip it."""
    if raw.startswith(b"From "):
        raw = raw.partition(b"\n")[2]
    if not raw.strip():
        return "empty"
    if not _HEADER.fullmatch(raw.partition(b"\n")[0]):
        return "no headers"
    if any(name == "x-imap" for name, _ in headers(raw)):
        return "mailbox bookkeeping"
    return raw


# Splitting


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def message_id(raw: bytes) -> str:
    """A hash of the content that ignores line-ending style and final blank lines."""
    return _sha256(raw.replace(b"\r\n", b"\n").rstrip(b"\n"))


def _decode(data: bytes, charset: str | None) -> str:
    """Never fails, and never turns different bytes into the same replacement mark."""
    for name in (charset, "utf-8"):
        try:
            # These two are for domain names, and are slow on long input.
            if name and codecs.lookup(name).name not in ("idna", "punycode"):
                return data.decode(name)
        except (LookupError, ValueError):  # an unknown charset, or bytes that don't fit
            continue
    return data.decode("latin-1")


def _decoded_subject(value: bytes) -> str:
    text = _decode(value[:MAX_SUBJECT_BYTES], None)
    try:
        parts = decode_header(text)
    except (MessageError, ValueError):
        return text
    decoded = ""
    for part, charset in parts:
        if isinstance(part, str):
            decoded += part
        elif charset is None:  # how decode_header returns text between encoded words
            decoded += part.decode("raw-unicode-escape", "replace")
        else:
            decoded += _decode(part, charset)
    return decoded


# A reply or forward marker in common languages, and a mailing list tag.
_REPLY = r"\s*(?:re|fwd?|aw|wg|sv|antw|tr|rif|res|enc)\s*(?:\[\d+\])?\s*:"
_REPLIES = re.compile(f"(?:{_REPLY})*")
_REPLIES_AND_TAGS = re.compile(rf"(?:{_REPLY}|\s*\[[^\]]*\])*")
_ADDRESS = re.compile(r"[A-Za-z0-9.+_-]{1,64}@[A-Za-z0-9.-]{1,255}")


def _letters(text: str) -> str:
    return re.sub(r"[\W\d_]+", "", text)


def normalised_subject(subject: bytes) -> str:
    text = unicodedata.normalize("NFKC", _decoded_subject(subject)).casefold()
    # Spam often puts the receiver's address in the subject.
    words = text[_REPLIES_AND_TAGS.match(text).end() :].split()
    if letters := _letters("".join(word for word in words if "@" not in word[1:-1])):
        return letters
    # Nothing is left, so keep what is in brackets or touches an address.
    return _letters(_ADDRESS.sub("", text[_REPLIES.match(text).end() :]))


def _decoded_body(raw: bytes) -> bytes:
    """The decoded content, so that encoding and MIME boundaries don't matter.

    It is the text, and the other parts too if the text is short. It is empty if the
    body can't be read safely.
    """
    body = split_headers(raw)[1].replace(b"\r\r\n", b"\n").replace(b"\r\n", b"\n")
    if len(body) > MAX_PARSED_BYTES:
        # Cut between lines, because base64 cut within one may not decode.
        body = body[: body.rfind(b"\n", 0, MAX_PARSED_BYTES) + 1 or MAX_PARSED_BYTES]
    # Only these headers matter, and headers() has already settled where they end.
    kept: dict[str, bytes] = {}
    for name, value in headers(raw):
        if name in ("content-type", "content-transfer-encoding"):
            kept.setdefault(name, value[:MAX_SUBJECT_BYTES].replace(b"\r", b" "))
    lines = [name.encode() + b": " + value + b"\n" for name, value in kept.items()]
    data = b"".join(lines) + b"\n" + body
    lower = data.lower()
    if (
        lower.count(b"content-type") > MAX_PARTS
        or data.count(b"\n--") > MAX_BOUNDARY_LINES
        # The parser makes a part of every blank line in this type.
        or b"message/delivery-status" in lower
    ):
        return b""
    text, other = [], []
    try:
        for part in BytesParser().parsebytes(data).walk():
            if part.is_multipart():
                continue
            content = part.get_payload(decode=True)
            if part.get_content_maintype() == "text":
                decoded = _decode(content, part.get_content_charset())
                text.append(" ".join(decoded.split()).encode("utf-8", "replace"))
            else:
                other += content.split()
    except Exception:  # the parser can fail in many ways on hostile mail
        return b""
    found = b" ".join(filter(None, text))
    if len(found) <= SHORT_BODY_BYTES:
        found = b" ".join(filter(None, [found, *other]))
    return found[:MAX_COMPARED_BYTES]


def _compared_body(raw: bytes) -> bytes:
    return _decoded_body(raw) or b" ".join(split_headers(raw)[1].split())


def group_keys(raw: bytes) -> list[str]:
    """What ties a message to others: its subject, and its body unless that is short."""
    keys = []
    subject = next((value for name, value in headers(raw) if name == "subject"), b"")
    if normalised := normalised_subject(subject):
        keys.append(f"subject:{_sha256(normalised.encode('utf-8', 'replace'))}")
    body = _compared_body(raw)
    if len(body) > SHORT_BODY_BYTES:
        keys.append(f"body:{_sha256(body)}")
    return keys or [f"alone:{message_id(raw)}"]


class Groups:
    """Joins keys seen in one message, so that chains of shared keys form one group."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def join(self, keys: list[str]) -> None:
        first, *rest = (self.find(key) for key in keys)
        for other in rest:
            # The smallest key leads, so the name of a group doesn't depend on order.
            first, other = sorted((self.find(first), other))
            self._parent[other] = first

    def find(self, key: str) -> str:
        """The smallest key in the group."""
        root = key
        while (parent := self._parent.setdefault(root, root)) != root:
            root = parent
        while key != root:
            self._parent[key], key = root, self._parent[key]
        return root


def split_of(group: str) -> str:
    return (
        TUNING
        if int(_sha256(f"inbox-guard-split-1:{group}".encode())[:2], 16) < 128
        else TEST
    )


# Loading


def _messages(files, root: Path, counts: Counts) -> Iterator[Message]:
    for file in files:
        for raw in _read(file, root / file.name):
            cleaned = raw if isinstance(raw, str) else _clean(raw)
            if isinstance(cleaned, str):
                counts.skipped[file.source, cleaned] += 1
            else:
                yield Message(
                    message_id(cleaned), cleaned, file.label, file.source, file.era
                )


def _load(
    split: str, root: Path, files, lock: Path, counts: Counts
) -> Iterator[Message]:
    pins = read_pins(lock)
    for file in files:
        check_file(root / file.name, pins)
    # Groups depend on every message, so a partial set would change the split.
    if left_out := pins.keys() - {file.name for file in files}:
        raise DatasetError(
            f"All files are needed for the split. Left out: {min(left_out)}"
        )
    # The first pass builds the groups, and finds content that has both labels.
    groups = Groups()
    labels: dict[str, set[str]] = {}
    group_key: dict[str, str] = {}
    for message in _messages(files, root, Counts()):
        labels.setdefault(message.id, set()).add(message.label)
        if message.id not in group_key:
            keys = group_keys(message.raw)
            groups.join(keys)
            group_key[message.id] = keys[0]
    seen: set[str] = set()
    for message in _messages(files, root, counts):
        if len(labels[message.id]) > 1:
            counts.conflicts[message.source] += 1
        elif message.id in seen:
            counts.duplicates[message.source] += 1
        else:
            seen.add(message.id)
            group = groups.find(group_key[message.id])
            side = split_of(group)
            counts.groups[message.label, group] += 1
            counts.kept[message.source, message.label, message.era, side] += 1
            if side == split:
                yield message


def load_tuning(
    root: Path = DATASETS, files=FILES, lock: Path = LOCK, counts: Counts | None = None
) -> Iterator[Message]:
    """The messages to build and tune with.

    `counts` is complete once all have been read. It also counts the final test set.
    """
    return _load(TUNING, root, files, lock, counts if counts is not None else Counts())


def load_final_test_set_to_score_once(
    root: Path = DATASETS, files=FILES, lock: Path = LOCK
) -> Iterator[Message]:
    """Only for the single final score at the end of phase 2. Never tune on it."""
    return _load(TEST, root, files, lock, Counts())
