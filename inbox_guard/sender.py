"""Works out who an email is from, and whether Gmail's sender check (DMARC) passed.

All of it is hostile input. Nothing here fails on a malformed email: a sender that isn't
clear counts as not established, and a result that isn't clear counts as no pass.
"""

import re
import unicodedata
from dataclasses import dataclass, field

from inbox_guard.headers import headers, limited_headers

MAX_ADDRESS = 320  # 64 before the @ and 255 after it
GMAIL = "mx.google.com"  # the name Gmail gives itself in the results it adds

# What an address can't hold without quotes. The last range is bytes that aren't UTF-8.
_SPECIAL = r"\s<>()\[\],;:@\\\"\x00-\x1f\x7f\ud800-\udfff"
_ATOM = rf"[^{_SPECIAL}.]+"
_DOTTED = rf"{_ATOM}(?:\.{_ATOM})*"
_ADDRESS = re.compile(rf"({_DOTTED})@({_DOTTED})")
_ONE_SENDER = re.compile(r"[^<>,;:@\\]*<([^<>]*)>\s*|([^<>]*)")
_NEXT_HEADER = re.compile(r"\r[!-9;-~]+[ \t]*:")
# An encoded display name. Inside an address, encoded text is left as it is.
_ENCODED_NAME = re.compile(
    r"(?<![^\s,;:>)])=\?[^?<>]*\?[bq]\?[^?<>]*\?=(?=[\s<]|$)", re.IGNORECASE
)
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")

_Q = '"'  # stands for quoted text that was left out
_MARKS = re.compile(r'["()\\]')
_TOKEN = re.compile(r'[^"()\\]+|\\.|.', re.DOTALL)
_DMARC_PASS = re.compile(r"\s*dmarc\s*=\s*pass\s+header\s*\.\s*from\s*=\s*(\S+)\s*")

_ARC_COMMENT = re.compile(r";\s*arc\s*=\s*[a-z]+\s*\(([^()\"\\;]*)\)\s*(?=;|$)")


@dataclass(frozen=True)
class Sender:
    # Kept out of the repr, so that no error message can show an address.
    addresses: frozenset[str] = field(repr=False)  # all in From, for the block list
    established: str | None = field(repr=False)  # the sender, if clearly exactly one
    passed_dmarc: bool  # never true unless the sender is established


def read_sender(raw: bytes) -> Sender:
    """If there are too many headers to read, the sender is never established.

    What wasn't read could be a second From. The block list still gets the addresses in
    the part that was read.
    """
    top, complete = limited_headers(raw)
    found = headers(top)
    senders = [_text(value) for name, value in found if name == "from"]
    # Some programs end a line at a bare CR, and could see another From after it.
    bare_cr = re.search(rb"\r[^\r\n]", top)
    named = {_before_next_header(value) for value in senders}
    if bare_cr:
        # Those already read are renamed. A CR in a quoted name would cut them short.
        top = re.sub(rb"(?im)^from(?=[ \t]*:)", b"x-read", top)
        lines = b"\n".join(filter(None, re.split(rb"[\r\n]+", top)))
        named |= {_text(value) for name, value in headers(lines) if name == "from"}
    found_addresses = {a for value in named for a in _all_addresses(value)}
    established = None
    if complete and len(senders) == 1 and not bare_cr:
        established = _only_address(senders[0])
    if established is not None:  # the looser reading can miss it in a crafted name
        found_addresses.add(established)
    ascii_form = _ascii_domains({domain for _, domain in found_addresses})
    addresses = frozenset(f"{name}@{ascii_form[d]}" for name, d in found_addresses)
    results = next((v for name, v in found if name == "authentication-results"), b"")
    domain = _dmarc_domain(_text(results))
    if established is None:
        return Sender(addresses, None, False)
    name, own = established[0], ascii_form[established[1]]
    return Sender(addresses, f"{name}@{own}", own == domain)


def _before_next_header(value: str) -> str:
    """The value up to a bare CR that starts another header, unless that is quoted."""
    cut = _NEXT_HEADER.search(value)
    before = value[: cut.start()] if cut else value
    return before if _without_comments_and_quotes(before)[1] else value


def normalise_address(text: str) -> str | None:
    """The form in which addresses are compared, or None if it isn't one address.

    Case and the space around it are ignored. An international domain becomes its ASCII
    form, as in DMARC results. Nothing else changes, so dots and plus tags count.
    """
    address = _split_address(text)
    return address and f"{address[0]}@{_ascii_domain(address[1])}"


def _split_address(text: str) -> tuple[str, str] | None:
    """The same, as a name and a domain that isn't in its ASCII form yet."""
    text = _lower(text.strip())
    if len(text) <= MAX_ADDRESS:  # as this can be slow on long text
        # After _lower, so that a look-alike of K gives a capital, which never matches.
        text = unicodedata.normalize("NFC", text)
    match = _ADDRESS.fullmatch(text)
    # Encoded text isn't allowed in an address, and programs disagree on what it means.
    if not match or "=?" in match[1]:
        return None
    return None if _has_long_label(match[2]) else (match[1], match[2])


def _text(value: bytes) -> str:
    return value.decode("utf-8", "surrogateescape")


def _lower(text: str) -> str:
    """Lower case, but a foreign letter never turns into an ASCII one."""
    return "".join(
        low if (low := c.lower()).isascii() == c.isascii() else c for c in text
    )


def _has_long_label(domain: str) -> bool:
    return any(len(label) > 63 for label in domain.split("."))  # the limit in DNS


def _ascii_domains(domains: set[str]) -> dict[str, str]:
    """The ASCII form of each domain. Check `_has_long_label` first, as this is slow.

    Each label is converted only once. An odd From can give one label in many domains.
    """
    labels = {label for domain in domains for label in domain.split(".")}
    ascii_form = {label: _ascii_label(label) for label in labels}
    return {d: ".".join(ascii_form[label] for label in d.split(".")) for d in domains}


def _ascii_domain(domain: str) -> str:
    return _ascii_domains({domain})[domain]


def _ascii_label(label: str) -> str:
    """Python's own "idna" codec is not used: it turns some domains into others."""
    return label if label.isascii() else f"xn--{label.encode('punycode').decode()}"


def _without_comments_and_quotes(
    value: str, *, loose: bool = False
) -> tuple[str, bool]:
    """Comments become a space and quoted text a lone quote mark.

    Quotes that aren't needed around the first part of an address are only dropped. If
    `loose`, so are all other quotes around plain text, such as in `"ana" @example.com`.

    The answer is False if one never ends, or if a backslash or ")" is out of place.
    What follows the mark that never ends is then kept as plain text.
    """
    kept: list[str] = []
    quoted: list[str] | None = None
    depth = 0
    opened = 0  # where the last quote or outer comment starts
    clean = True
    tokens = _TOKEN.findall(value)
    for index, token in enumerate(tokens):
        if quoted is not None:
            if token != '"':
                quoted.append(token.removeprefix("\\") if len(token) == 2 else token)
                continue
            content, quoted = "".join(quoted), None
            starts = not kept or kept[-1][-1] in " \t<,;:"
            following = "".join(tokens[index + 1 : index + 2])
            plain = re.fullmatch(_DOTTED, content)
            if loose:
                goes_on = plain and following.lstrip().startswith(("@", "."))
                kept.append(content if goes_on else f" {content if plain else _Q} ")
                continue
            plain = plain and starts and following.startswith("@")
            kept.append(content if plain else _Q)
        elif token == "(":
            opened = opened if depth else index
            depth += 1
        elif depth:
            if token == ")":
                depth -= 1
                kept.append(" ")
        elif token == '"':
            opened = index
            quoted = []
        elif token == ")" or token[0] == "\\":
            clean = False
            kept.append(" " + _MARKS.sub(" ", token[1:]))
        else:
            kept.append(token)
    if quoted is not None or depth:
        clean = False
        kept.append(_MARKS.sub(" ", "".join(tokens[opened:])))
    return "".join(kept), clean


def _only_address(value: str) -> tuple[str, str] | None:
    """The address, if the whole value is one address with or without a name."""
    text, clean = _without_comments_and_quotes(value)
    match = _ONE_SENDER.fullmatch(text)
    if not clean or not match or _CONTROL.search(value):
        return None
    return _split_address(match[1] if match[1] is not None else match[2])


def _all_addresses(value: str) -> set[tuple[str, str]]:
    """Every address that the value may name as a sender, for the block list only.

    This is looser than `_only_address`. It reads old and malformed spellings, and if it
    is unclear which address is the sender, it gives them all. But if there is a sender,
    an address in its display name, a quote or a comment doesn't count.
    """
    value = _ENCODED_NAME.sub(" ", value)
    text, clean = _without_comments_and_quotes(value, loose=True)
    in_brackets = [c for c in re.findall("<([^<>]*)", text) if _names_a_sender(c)]
    if not in_brackets and "@" not in text:
        # No sender at all, so an address in a quote or comment is the best there is.
        return _loose_addresses(_MARKS.sub(" ", value))
    found = {a for content in in_brackets for a in _bracket_addresses(content)}
    if in_brackets and not clean:
        return found  # what is outside them could be part of a name
    # Brackets with a sender leave a "<", so that the name before them is skipped.
    rest = re.sub("<([^<>]*)>?", lambda m: "<" if _names_a_sender(m[1]) else " ", text)
    outside = [
        part
        for part, end in re.findall("([^,;:]*)([,;:]?)", rest)
        # What comes before a colon is the name of a group.
        if "<" not in part and not (end == ":" and in_brackets)
    ]
    return found | _loose_addresses(" , ".join(outside))


def _names_a_sender(content: str) -> bool:
    """Whether brackets hold a sender, even one that can't be compared.

    <MAILER-DAEMON> does. <>, <.> and <x@> don't.
    """
    before, at, after = content.rpartition("@")
    if at:
        return bool(before.strip() and after.strip())
    return bool(re.search(r"\w", content))


def _loose_addresses(text: str) -> set[tuple[str, str]]:
    """The addresses in the text, also those with space around an @ or a dot."""
    text = _CONTROL.sub(" ", text)
    return _addresses_in(text) | _addresses_in(_joined(text))


def _bracket_addresses(content: str) -> set[tuple[str, str]]:
    """The same for brackets, where <a. b@example.com> can only be a.b@example.com."""
    content = _CONTROL.sub(" ", content)
    return _addresses_in(_joined(content)) or _addresses_in(content)


def _joined(text: str) -> str:
    return re.sub(" ?([@.]) ?", r"\1", " ".join(text.split()))


def _addresses_in(text: str) -> set[tuple[str, str]]:
    # Any route before the address, as in <@example.net:ana@example.com>, falls away.
    parts = re.split(r"[\s,;:<>]+", text)
    return {a for part in parts if (a := _split_address(part.rstrip(".")))}


def _dmarc_domain(value: str) -> str | None:
    """The domain that passed DMARC, if this is Gmail's own result and says so.

    The format is in RFC 8601. This accepts only the plain form that Gmail writes.
    """
    # Gmail repeats parts of an email here, such as the envelope sender. A second
    # "dmarc" may be a result that somebody slipped in that way.
    if _without_arc_comment(_lower(value)).count("dmarc") != 1:
        return None
    text, clean = _without_comments_and_quotes(value)
    server, *results = text.split(";")
    if not clean or server.strip() not in (GMAIL, f"{GMAIL} 1"):
        return None
    for result in results:
        if match := _DMARC_PASS.fullmatch(_lower(result)):
            # RFC 7489 says this is the From domain itself, so it must be the same.
            return None if _has_long_label(match[1]) else _ascii_domain(match[1])
    return None


def _without_arc_comment(value: str) -> str:
    """Leaves out the one comment in which Gmail itself repeats a DMARC result.

    It follows an ARC result, as in "arc=pass (i=1 spf=pass dmarc=pass fromdomain=...)".
    That format is from memory. It is to be checked on real mail in phase 3.
    """
    arc = _ARC_COMMENT.search(value)
    if not arc or arc[1].count("dmarc") > 1:
        return value
    before = value[: arc.start()]
    # The result must be a real one, not text in another comment or a quote.
    if not _without_comments_and_quotes(before)[1]:
        return value
    return before + value[arc.end() :]
