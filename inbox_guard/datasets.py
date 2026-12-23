"""Public email datasets: what they are, how they are read, and how they are split.

The messages are real people's email. Nothing here prints or logs their content,
and errors name a dataset file, never a message.
"""

import hashlib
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
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DATASETS = REPO / "datasets"
LOCK = REPO / "datasets.lock.json"

GOOD, SPAM = "good", "spam"
OLD, RECENT = "old", "recent"
TUNING, TEST = "tuning", "test"

MAX_MESSAGE_BYTES = 25_000_000
SHORT_BODY_BYTES = 40  # bodies up to this long don't tie messages together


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
    return json.loads(lock.read_text()) if lock.exists() else {}


def sha256_of(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def check_file(path: Path, pins: dict[str, str]) -> None:
    """Raise unless the file is present and is the one the lock file pins."""
    if not path.is_file():
        raise DatasetError(f"{path.name} is missing. Run scripts/get_datasets.py")
    if path.name not in pins:
        raise DatasetError(f"{path.name} has no SHA-256 in the lock file")
    if sha256_of(path) != pins[path.name]:
        raise DatasetError(f"{path.name} does not match its SHA-256 in the lock file")


# Reading messages. Archives are read in memory and never unpacked to disk.


def _tar_members(tar: tarfile.TarFile) -> Iterator[bytes | str]:
    """Each regular file's bytes, or the reason it was skipped."""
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


def _read_tar(path: Path) -> Iterator[bytes | str]:
    with tarfile.open(path, "r:bz2") as tar:
        yield from _tar_members(tar)


def _read_7z(path: Path) -> Iterator[bytes | str]:
    """Python can't read .7z, so bsdtar turns it into a tar stream."""
    command = ["bsdtar", "-cf", "-", "--format=pax", f"@{path.resolve()}"]
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except FileNotFoundError:
        raise DatasetError("bsdtar is needed to read .7z files") from None
    finished = False
    try:
        with process.stdout, tarfile.open(fileobj=process.stdout, mode="r|") as tar:
            yield from _tar_members(tar)
            while process.stdout.read(1 << 16):
                pass
        finished = True
    except tarfile.TarError:
        raise DatasetError(f"bsdtar could not read {path.name}") from None
    finally:
        if not finished:
            process.kill()
        code = process.wait()
    if code:
        raise DatasetError(f"bsdtar could not read all of {path.name}")


# A separator starts the file or follows a blank line, ends in a date, and has a header
# after it. A body line that only starts with "From " fails at least one of these.
_SEPARATOR = re.compile(
    rb"(?:\A|(?<=\n\n)|(?<=\n\r\n))"
    rb"From [^\n]*\d{1,2} \d\d:\d\d(?::\d\d)?[^\n]* \d{4}[^\n]*\n"
    rb"(?=[!-9;-~]+[ \t]*:)"
)


def split_mbox(data: bytes, mboxrd: bool = False) -> Iterator[bytes | str]:
    """Each message without its separator line, or the reason it was skipped."""
    separators = list(_SEPARATOR.finditer(data))
    start = separators[0].start() if separators else len(data)
    if data[:start].strip():
        yield "text before the first message"
    ends = [separator.start() for separator in separators[1:]] + [len(data)]
    for separator, end in zip(separators, ends, strict=True):
        raw = data[separator.end() : end]
        # The blank line before the next separator belongs to the mbox.
        raw = (
            re.sub(rb"\r?\n\Z", b"", raw) if raw.endswith((b"\n\n", b"\n\r\n")) else raw
        )
        if len(raw) > MAX_MESSAGE_BYTES:
            yield "too large"
            continue
        yield (
            re.sub(rb"^>(>*From )", rb"\1", raw, flags=re.MULTILINE) if mboxrd else raw
        )


def _read(file: DataFile, path: Path) -> Iterator[bytes | str]:
    if file.kind == "tar":
        yield from _read_tar(path)
    elif file.kind == "7z":
        yield from _read_7z(path)
    else:
        yield from split_mbox(path.read_bytes(), file.mboxrd)


_HEADER = re.compile(rb"([!-9;-~]+)[ \t]*:(.*)", re.DOTALL)


def headers(raw: bytes) -> list[tuple[str, bytes]]:
    """Lower-case names with unfolded values. Malformed lines are left out."""
    found: list[tuple[str, bytes]] = []
    for line in raw.splitlines():
        if not line.strip():
            break
        if line[:1] in b" \t" and found:
            name, value = found[-1]
            found[-1] = (name, value + b" " + line.strip())
        elif match := _HEADER.fullmatch(line):
            found.append((match[1].decode("ascii").lower(), match[2].strip()))
    return found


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


def _decoded(value: bytes) -> str:
    text = value.decode("utf-8", "replace")
    try:
        parts = decode_header(text)
    except (MessageError, ValueError):
        return text
    decoded = ""
    for part, charset in parts:
        if isinstance(part, str):
            decoded += part
            continue
        try:
            decoded += part.decode(charset or "utf-8", "replace")
        except (LookupError, ValueError):  # a charset Python doesn't know
            decoded += part.decode("utf-8", "replace")
    return decoded


# A reply or forward marker in common languages, or a mailing list tag.
_PREFIX = re.compile(
    r"\s*(?:\[[^\]]*\]|(?:re|fwd?|aw|wg|sv|antw|tr|rif|res|enc)\s*(?:\[\d+\])?\s*:)"
)


def normalised_subject(subject: bytes) -> str:
    text = unicodedata.normalize("NFKC", _decoded(subject)).casefold()
    while match := _PREFIX.match(text):
        text = text[match.end() :]
    text = re.sub(
        r"\S+@\S+", "", text
    )  # spam often puts the receiver's address in the subject
    return re.sub(r"[\W\d_]+", "", text)


def group_keys(raw: bytes) -> list[str]:
    """What ties a message to others: its subject, and its body unless that is short."""
    keys = []
    subject = next((value for name, value in headers(raw) if name == "subject"), b"")
    if normalised := normalised_subject(subject):
        keys.append(f"subject:{_sha256(normalised.encode('utf-8', 'replace'))}")
    parts = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)
    body = b" ".join(parts[1].split()) if len(parts) > 1 else b""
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
    for message in _messages(files, root, Counts()):
        labels.setdefault(message.id, set()).add(message.label)
        groups.join(group_keys(message.raw))
    seen: set[str] = set()
    for message in _messages(files, root, counts):
        if len(labels[message.id]) > 1:
            counts.conflicts[message.source] += 1
        elif message.id in seen:
            counts.duplicates[message.source] += 1
        else:
            seen.add(message.id)
            group = groups.find(group_keys(message.raw)[0])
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
