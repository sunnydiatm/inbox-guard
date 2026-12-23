"""Works out who an email is from, and whether Gmail's sender check (DMARC) passed.

All of it is hostile input. Nothing here fails on a malformed email: a sender that isn't
clear counts as not established, and a result that isn't clear counts as no pass.
"""

import re
from dataclasses import dataclass, field

from inbox_guard.headers import headers, split_headers

GMAIL = "mx.google.com"  # the name Gmail gives itself in the results it adds

# What an address can't hold without quotes. The last range is bytes that aren't UTF-8.
_SPECIAL = r"\s<>()\[\],;:@\\\"\x00-\x1f\x7f\ud800-\udfff"
_ATOM = rf"[^{_SPECIAL}.]+"
_DOTTED = rf"{_ATOM}(?:\.{_ATOM})*"
_ADDRESS = re.compile(rf"({_DOTTED})@({_DOTTED})")
_ONE_SENDER = re.compile(r"[^<>,;:@\\]*<([^<>]*)>\s*|([^<>]*)")
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")

_TOKEN = re.compile(r'[^"()\\]+|\\.|.', re.DOTALL)
_DMARC_PASS = re.compile(r"\s*dmarc\s*=\s*pass\s+header\s*\.\s*from\s*=\s*(\S+)\s*")


@dataclass(frozen=True)
class Sender:
    # Kept out of the repr, so that no error message can show an address.
    addresses: frozenset[str] = field(repr=False)  # all in From, for the block list
    established: str | None = field(repr=False)  # the sender, if clearly exactly one
    passed_dmarc: bool  # never true unless the sender is established


def read_sender(raw: bytes) -> Sender:
    found = headers(raw)
    senders = [_text(value) for name, value in found if name == "from"]
    addresses = frozenset(a for value in senders for a in _all_addresses(value))
    established = None
    # Some programs end a line at a bare CR, and could see another From after it.
    bare_cr = re.search(rb"\r[^\r\n]", split_headers(raw)[0])
    if len(senders) == 1 and not bare_cr:
        established = _only_address(senders[0])
    results = next((v for name, v in found if name == "authentication-results"), b"")
    domain = _dmarc_domain(_text(results))
    passed = established is not None and established.rpartition("@")[2] == domain
    return Sender(addresses, established, passed)


def normalise_address(text: str) -> str | None:
    """The form in which addresses are compared, or None if it isn't one address.

    Case and the space around it are ignored. An international domain becomes its ASCII
    form, as in DMARC results. Nothing else changes, so dots and plus tags count.
    """
    match = _ADDRESS.fullmatch(_lower(text.strip()))
    # Encoded text isn't allowed in an address, and programs disagree on what it means.
    if not match or "=?" in match[1]:
        return None
    domain = _ascii_domain(match[2])
    return domain and f"{match[1]}@{domain}"


def _text(value: bytes) -> str:
    return value.decode("utf-8", "surrogateescape")


def _lower(text: str) -> str:
    """Lower case, but a foreign letter never turns into an ASCII one."""
    return "".join(
        low if (low := c.lower()).isascii() == c.isascii() else c for c in text
    )


def _ascii_domain(domain: str) -> str | None:
    """Python's own "idna" codec is not used: it turns some domains into others."""
    labels = domain.split(".")
    if any(len(label) > 63 for label in labels):  # the limit in DNS
        return None
    return ".".join(
        label if label.isascii() else f"xn--{label.encode('punycode').decode()}"
        for label in labels
    )


def _without_comments_and_quotes(value: str) -> tuple[str, bool]:
    """Comments become a space and quoted text a lone quote mark.

    Quotes that aren't needed around the first part of an address are only dropped.
    The answer is False if one never ends, or if a backslash or ")" is out of place.
    """
    kept: list[str] = []
    quoted: list[str] | None = None
    depth = 0
    clean = True
    tokens = _TOKEN.findall(value)
    for index, token in enumerate(tokens):
        if quoted is not None:
            if token != '"':
                quoted.append(token.removeprefix("\\") if len(token) == 2 else token)
                continue
            content, quoted = "".join(quoted), None
            starts = not kept or kept[-1][-1] in " \t<,;:"
            before_at = tokens[index + 1 : index + 2] and tokens[index + 1][0] == "@"
            plain = starts and before_at and re.fullmatch(_DOTTED, content)
            kept.append(content if plain else '"')
        elif token == "(":
            depth += 1
        elif depth:
            if token == ")":
                depth -= 1
                kept.append(" ")
        elif token == '"':
            quoted = []
        else:
            clean = clean and token != ")" and token[0] != "\\"
            kept.append(token)
    return "".join(kept), clean and quoted is None and not depth


def _only_address(value: str) -> str | None:
    """The address, if the whole value is one address with or without a name."""
    text, clean = _without_comments_and_quotes(value)
    match = _ONE_SENDER.fullmatch(text)
    if not clean or not match or _CONTROL.search(value):
        return None
    return normalise_address(match[1] if match[1] is not None else match[2])


def _all_addresses(value: str) -> set[str]:
    """Every address the value names as a sender, as far as it can be read.

    An address in a display name, a quote or a comment is not a sender.
    """
    text, clean = _without_comments_and_quotes(value)
    if not clean:
        text = re.sub(r'["()\\]', " ", value)
    found = set()
    for mailbox in re.split("[,;:]", text):
        in_brackets = re.findall("<([^<>]*)", mailbox)
        found.update(normalise_address(a) for a in in_brackets or mailbox.split())
    return found - {None}


def _dmarc_domain(value: str) -> str | None:
    """The domain that passed DMARC, if this is Gmail's own result and says so.

    The format is in RFC 8601. This accepts only the plain form that Gmail writes.
    """
    # Gmail repeats parts of an email here, such as the envelope sender. A second
    # "dmarc" may be a result that somebody slipped in that way.
    if value.lower().count("dmarc") != 1:
        return None
    text, clean = _without_comments_and_quotes(value)
    server, *results = text.split(";")
    if not clean or server.strip() not in (GMAIL, f"{GMAIL} 1"):
        return None
    for result in results:
        if match := _DMARC_PASS.fullmatch(_lower(result)):
            # RFC 7489 says this is the From domain itself, so it must be the same.
            return _ascii_domain(match[1])
    return None
