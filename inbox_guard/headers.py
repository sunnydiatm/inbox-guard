"""Reads the headers of a raw email. It never fails, whatever the bytes are."""

import re

_HEADERS_END = re.compile(rb"^\r*\n", re.MULTILINE)
HEADER = re.compile(rb"([!-9;-~]+)[ \t]*:(.*)", re.DOTALL)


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
        elif match := HEADER.fullmatch(line.rstrip(b"\r")):
            lines = [match[2].strip()]
            found.append((match[1].decode("ascii").lower(), lines))
        else:
            lines = []
    return [(name, b" ".join(lines).strip()) for name, lines in found]
