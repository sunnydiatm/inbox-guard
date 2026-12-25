"""Reads the headers of a raw email. It never fails, whatever the bytes are."""

import codecs
import re
from collections.abc import Container
from email.errors import MessageError
from email.header import decode_header

# How much header text the lists and the header signals read. Honest mail has far less.
MAX_HEADERS = 500_000
MAX_TEXT_BYTES = 2_000  # of a header that is decoded, as a hostile one can be long

# Python can decode these, but they aren't for email. The first two are for domain names
# and slow on long input. The others turn a written "\u200b" into the character itself.
_NOT_CHARSETS = {"idna", "punycode", "unicode-escape", "raw-unicode-escape"}

_HEADERS_END = re.compile(rb"^\r*\n", re.MULTILINE)
# Up to the last line that surely starts a new header. The header before it is whole.
_WHOLE_HEADERS = re.compile(rb".*\n(?=[^ \t\r])", re.DOTALL)
HEADER = re.compile(rb"([!-9;-~]+)[ \t]*:(.*)", re.DOTALL)


def split_headers(raw: bytes) -> tuple[bytes, bytes]:
    """The headers and the body. Only a truly empty line separates them."""
    end = _HEADERS_END.search(raw)
    return (raw[: end.start()], raw[end.end() :]) if end else (raw, b"")


def limited_headers(raw: bytes) -> tuple[bytes, bool]:
    """The headers, and whether that is all of them.

    Above MAX_HEADERS it is only the whole headers at the start. The one that the limit
    cuts is left out, because half an address can be somebody else's.
    """
    end = _HEADERS_END.search(raw, 0, MAX_HEADERS)
    if end:
        return raw[: end.start()], True
    if len(raw) <= MAX_HEADERS:
        return raw, True
    whole = _WHOLE_HEADERS.match(raw, 0, MAX_HEADERS)
    return whole[0] if whole else b"", False


def headers(raw: bytes) -> list[tuple[str, bytes]]:
    """Lower-case names with unfolded values.

    A malformed line is left out, together with the lines that continue it.
    """
    found: list[tuple[str, list[bytes]]] = []
    lines: list[bytes] = []  # of the current header
    for line in split_headers(raw)[0].split(b"\n"):
        if line[:1] in (b" ", b"\t"):
            lines.append(line.strip())
        elif match := HEADER.fullmatch(line.rstrip(b"\r")):
            lines = [match[2].strip()]
            found.append((match[1].decode("ascii").lower(), lines))
        else:
            lines = []
    return [(name, b" ".join(lines).strip()) for name, lines in found]


def is_reply(names: Container[str]) -> bool:
    """Whether the headers tie an email to an earlier one. Anybody can add them."""
    return "in-reply-to" in names or "references" in names


def decode_bytes(data: bytes, charset: str | None) -> str:
    """Never fails, and never turns different bytes into the same replacement mark."""
    for name in (charset, "utf-8"):
        try:
            if name and codecs.lookup(name).name not in _NOT_CHARSETS:
                return data.decode(name)
        except (LookupError, ValueError):  # an unknown charset, or bytes that don't fit
            continue
    return data.decode("latin-1")


def decoded_text(value: bytes) -> str:
    """A subject or a name with its encoded words decoded. Only the start is read."""
    text = decode_bytes(value[:MAX_TEXT_BYTES], None)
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
            decoded += decode_bytes(part, charset)
    return decoded
