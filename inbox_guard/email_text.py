"""What the local model sees of an email: From, Subject and the readable body.

Nothing else is passed on, because other headers can hold another filter's verdict or
give away which dataset an email is from. It never fails, whatever the bytes are, and
nothing in the result can be read as a control token or as the end of the email.
"""

import html
import re
import unicodedata
from email.message import Message
from email.parser import BytesParser

from inbox_guard.headers import decode_bytes, decoded_text, headers, split_headers

# In UTF-8 bytes. A model never makes more tokens than bytes, so a text within these
# limits always fits in the model's window, in any language.
MAX_FROM = 200
MAX_SUBJECT = 300
MAX_BODY = 3_000
MIN_LETTERS = 40  # in the body. With fewer, there is too little to judge

# Limits that keep a hostile email from taking long.
MAX_HEADERS_READ = 200_000
MAX_BODY_READ = 1_000_000
MAX_CLEANED = 20_000
MAX_PARTS = 50
MAX_BOUNDARY_LINES = 1_000

_TAG = re.compile(r"<(?:(/?)([a-zA-Z][a-zA-Z0-9]*)|!--|[!?/])")
# Their content isn't shown to a reader. In the first group it isn't even HTML, so a "<"
# means nothing there, and only the closing tag ends it.
_CODE_END = {
    name: re.compile(rf"</{name}\b", re.IGNORECASE)
    for name in ("script", "style", "title", "textarea")
}
_NOT_SHOWN = {"template", "noscript", "select"}
_HIDDEN_STYLE = re.compile(
    r"display:none|visibility:hidden|mso-hide:all"
    r"|(?:font-size|opacity|max-height):0(?![.\d]*[1-9])"
)
_HIDDEN_ATTRIBUTE = re.compile(r"\shidden(?=[\s=/]|$)")
# These don't separate words, and the second group never holds anything.
_INLINE = set(
    [
        "a",
        "abbr",
        "b",
        "big",
        "code",
        "em",
        "font",
        "i",
        "s",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "tt",
        "u",
    ]
)
_EMPTY = set(["area", "base", "br", "col", "hr", "img", "input", "link", "meta", "wbr"])


def email_text(raw: bytes) -> str | None:
    """The text for the model, or None if there is too little that can be read."""
    try:
        head, body = split_headers(raw)
        found: dict[str, bytes] = {}
        for name, value in headers(head[:MAX_HEADERS_READ]):
            found.setdefault(name, value)
        text = _clean(_body_text(found, body), MAX_BODY)
        if sum(map(str.isalpha, text)) < MIN_LETTERS:
            return None
        sender = _clean(decoded_text(found.get("from", b"")), MAX_FROM)
        subject = _clean(decoded_text(found.get("subject", b"")), MAX_SUBJECT)
    except Exception:  # the parsers can fail in many ways on hostile mail
        return None
    return f"From: {sender}\nSubject: {subject}\n\n{text}"


def _clean(text: str, max_bytes: int) -> str:
    """One line without hidden characters or angle brackets, cut to a fixed length.

    A model's control tokens, such as <|eot_id|>, need the brackets. This comes after
    all decoding, so it doesn't matter how a token was spelled in the email.
    """
    text = " ".join(text.split())[:MAX_CLEANED]
    text = "".join(char for char in text if not _is_hidden(char))
    text = " ".join(text.replace("<", "(").replace(">", ")").split())
    return text.encode()[:max_bytes].decode(errors="ignore")


def _is_hidden(char: str) -> bool:
    """Control and formatting characters, surrogates, and blanks that aren't spaces."""
    return (
        unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co", "Cn")
        or char in "\u034f\u115f\u1160\u17b4\u17b5\u3164\uffa0"
        or "\ufe00" <= char <= "\ufe0f"
    )


def _body_text(found: dict[str, bytes], body: bytes) -> str:
    """The HTML if it says enough, as that is what a mail program shows, or the rest."""
    message = _parse(found, body)
    plain, shown = [], []
    # A message without headers counts as false, so this has to ask for None.
    for part in message.walk() if message is not None else ():
        kind = part.get_content_type()
        if (
            kind not in ("text/plain", "text/html")
            or part.get_content_disposition() == "attachment"
        ):
            continue
        content = decode_bytes(
            part.get_payload(decode=True) or b"", part.get_content_charset()
        )
        if kind == "text/html":
            shown.append(html_text(content))
        else:
            plain.append(content)
    text = "\n".join(shown)
    if sum(map(str.isalpha, text)) < MIN_LETTERS:
        text = "\n".join([*plain, text])
    return text


def _parse(found: dict[str, bytes], body: bytes) -> Message | None:
    """The body's MIME parts, or None if it is built to be slow to parse.

    datasets.py has the same guards. They are separate because the split of the datasets
    depends on that copy, so it must not change along with this one.
    """
    body = body.replace(b"\r\r\n", b"\n").replace(b"\r\n", b"\n")
    if len(body) > MAX_BODY_READ:
        # Cut between lines, because base64 cut within one may not decode.
        body = body[: body.rfind(b"\n", 0, MAX_BODY_READ) + 1 or MAX_BODY_READ]
    lines = [
        name.encode() + b": " + found[name][:2_000].replace(b"\r", b" ") + b"\n"
        for name in ("content-type", "content-transfer-encoding")
        if name in found
    ]
    data = b"".join(lines) + b"\n" + body
    lower = data.lower()
    if (
        lower.count(b"content-type") > MAX_PARTS
        or data.count(b"\n--") > MAX_BOUNDARY_LINES
        # The parser makes a part of every blank line in this type.
        or b"message/delivery-status" in lower
    ):
        return None
    return BytesParser().parsebytes(data)


def html_text(source: str) -> str:
    """The text a reader would see, as far as that is simple to tell.

    One pass that only moves forward, so the time grows with the length and no faster.
    Something that never ends, such as an open comment, hides the rest.
    """
    shown: list[str] = []
    at = 0
    hidden, depth = "", 0  # the hidden element we are in, and how deeply it is nested
    while tag := _TAG.search(source, at):
        if not hidden:
            shown.append(source[at : tag.start()])
        closing, name = tag[1], (tag[2] or "").lower()
        end = source.find("-->" if tag[0] == "<!--" else ">", tag.end())
        if end < 0:
            return html.unescape("".join(shown))
        at = end + (3 if tag[0] == "<!--" else 1)
        if hidden:
            if name == hidden:
                depth += -1 if closing else 1
                if not depth:
                    hidden = ""
        elif name in _CODE_END and not closing:
            if not (code_end := _CODE_END[name].search(source, at)):
                return html.unescape("".join(shown))
            at = code_end.start()
        elif name and not closing and name not in _EMPTY:
            attributes = source[tag.end() : min(end, tag.end() + 2_000)]
            if name in _NOT_SHOWN or _is_hidden_element(attributes):
                hidden, depth = name, 1
        if name and name not in _INLINE:
            shown.append(" ")
    if not hidden:
        shown.append(source[at:])
    return html.unescape("".join(shown))


def _is_hidden_element(attributes: str) -> bool:
    attributes = attributes.lower()
    style = "".join(attributes.split())
    return bool(
        _HIDDEN_STYLE.search(style)
        or _HIDDEN_ATTRIBUTE.search(re.sub(r"\"[^\"]*\"|'[^']*'", "", attributes))
    )
