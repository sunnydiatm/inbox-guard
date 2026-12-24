"""What the local model sees of an email: From, Subject and the readable body.

Nothing else is passed on, because other headers can hold another filter's verdict or
give away which dataset an email is from. Nothing in the result can be read as a control
token or as the end of the email.
"""

import codecs
import re
from email.errors import MessageError
from email.header import decode_header
from email.message import Message
from email.parser import BytesParser

from inbox_guard.headers import headers, split_headers
from inbox_guard.html_text import QUOTE, QUOTE_END, html_text

# In UTF-8 bytes. A model never makes more tokens than bytes, so a text within these
# limits always fits in the model's window, in any language.
MAX_FROM = 200
MAX_SUBJECT = 300
MAX_BODY = 3_000
MIN_LETTERS = 40  # in the body. With fewer, there is too little to judge

# Limits that keep a hostile email from taking long.
MAX_HEADERS_READ = 200_000
MAX_HEADER = 2_000
MAX_BODY_READ = 1_000_000
MAX_CLEANED = 20_000
MAX_PARTS = 50
MAX_BOUNDARY_LINES = 1_000

# Blanks and marks without a shape of their own that Python counts as printable.
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u3164\uffa0\ufe00-\ufe0f\U000e0100-\U000e01ef]"
)
_PART_HEADER = re.compile(
    rb"^content-[a-z-]+[ \t]*:[^\n]*(?:\n[ \t][^\n]*)*", re.MULTILINE | re.IGNORECASE
)
_META_CHARSET = re.compile(
    rb"<meta\b[^>]{0,300}?\bcharset\s{0,9}=\s{0,9}[\"']?([\w.:-]{1,40})", re.IGNORECASE
)

# Mail programs often name a charset and then use its larger successor.
_WIDER = {
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "euc_kr": "cp949",
    "shift_jis": "cp932",
    "big5": "big5hkscs",
    "iso8859-9": "cp1254",
}
_ALSO_CALLED = {
    "iso-8859-8-i": "iso-8859-8",
    "iso-8859-8-e": "iso-8859-8",
    "windows-874": "cp874",
    "x-sjis": "cp932",
}
# These names are often wrong. Text that fits UTF-8 is hardly ever something else.
_DOUBTFUL = {"ascii", "iso8859-1", "cp1252"}
# Python can decode these, but they aren't for email. Some are slow, and others turn a
# written "\u200b" into the character itself.
_NOT_CHARSETS = {"idna", "punycode", "unicode-escape", "raw-unicode-escape"}


def email_text(raw: bytes) -> str | None:
    """The text for the model, or None if there is too little that can be read.

    Python's email parser fails on some odd emails. Callers must expect any exception,
    and that its message holds text from the email.
    """
    found = first_headers(raw)
    message = _parse(found, split_headers(raw)[1])
    text = "" if message is None else _clean(_read_part(message), MAX_BODY)
    if _letters(text) < MIN_LETTERS:
        return None
    sender = _clean(_header_text(found.get("from", b"")), MAX_FROM)
    subject = _clean(_header_text(found.get("subject", b"")), MAX_SUBJECT)
    return f"From: {sender}\nSubject: {subject}\n\n{text}"


def first_headers(raw: bytes) -> dict[str, bytes]:
    """The first header of each name. Only the start of a huge header section counts."""
    found: dict[str, bytes] = {}
    for name, value in headers(split_headers(raw)[0][:MAX_HEADERS_READ]):
        found.setdefault(name, value)
    return found


def _letters(text: str) -> int:
    """How many letters the email has, without the marks that html_text adds."""
    for mark in (QUOTE, QUOTE_END):
        text = text.replace(mark.strip(), "")
    return sum(map(str.isalpha, text))


def _clean(text: str, max_bytes: int) -> str:
    """One line without hidden characters or angle brackets, cut to a fixed length.

    A model's control tokens, such as <|eot_id|>, need the brackets. This comes after
    all decoding, so it doesn't matter how a token was spelled in the email.
    """
    text = " ".join(text.split())
    # With spaces evened out, only control, formatting and unknown characters are left
    # that aren't printable.
    text = _BLANK.sub("", "".join(filter(str.isprintable, text)))[:MAX_CLEANED]
    text = " ".join(text.replace("<", "(").replace(">", ")").split())
    return text.encode()[:max_bytes].decode(errors="ignore")


# Decoding. headers.py has its own, simpler version. The first two steps were scored
# with it, so it doesn't change along with this one.


def _decode(data: bytes, charset: str | None) -> str:
    """Never fails. A byte that doesn't fit is replaced, and the rest stays readable."""
    try:
        name = codecs.lookup(_ALSO_CALLED.get(charset, charset) or "ascii").name
        if name in _NOT_CHARSETS:
            name = "ascii"
        elif name not in _DOUBTFUL:
            return data.decode(_WIDER.get(name, name), "replace")
    except (LookupError, ValueError):  # an unknown charset, or one that isn't for text
        pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def _header_text(value: bytes) -> str:
    text = _decode(value[:MAX_HEADER], None)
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


# The parts of the body


def _parse(found: dict[str, bytes], body: bytes) -> Message | None:
    """The body's MIME parts, or None if it is built to be slow to parse.

    datasets.py has similar guards. They are separate because the split of the datasets
    depends on that copy, so it must not change along with this one.
    """
    # The parser ends a line at a bare CR too, so the limits have to count those.
    body = body.replace(b"\r\r\n", b"\n").replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    if len(body) > MAX_BODY_READ:
        # Cut between lines, because base64 cut within one may not decode.
        body = body[: body.rfind(b"\n", 0, MAX_BODY_READ) + 1 or MAX_BODY_READ]
    lines = [
        name.encode() + b": " + found[name].replace(b"\r", b" ") + b"\n"
        for name in ("content-type", "content-transfer-encoding")
        if name in found
    ]
    # Some versions of Python take very long to read a long header of a part.
    data = _PART_HEADER.sub(
        lambda header: header[0][:MAX_HEADER], b"".join(lines) + b"\n" + body
    )
    lower = data.lower()
    if (
        lower.count(b"content-type") > MAX_PARTS
        or data.count(b"\n--") > MAX_BOUNDARY_LINES
        # The parser makes a part of every blank line in this type.
        or b"message/delivery-status" in lower
    ):
        return None
    return BytesParser().parsebytes(data)


def _read_part(part: Message) -> str:
    """The text a mail program shows for this part and those in it."""
    # Another email's text must not pass for the sender's own, so it is never read. A
    # friend may forward a scam to ask whether it is real.
    if (
        part.get_content_disposition() == "attachment"
        or part.get_content_maintype() == "message"
        or part.get_content_type() == "multipart/digest"
    ):
        return ""
    if part.is_multipart():
        texts = [_read_part(inner) for inner in part.get_payload()]
        if part.get_content_type() == "multipart/alternative":
            # They all say the same, or should, and the last one is the richest. It
            # doesn't count if it says little, for example because it is only an image.
            for text in reversed(texts):
                if _letters(text) >= MIN_LETTERS:
                    return text
        return "\n".join(texts)
    kind = part.get_content_type()
    if kind not in ("text/plain", "text/html"):
        return ""
    data = part.get_payload(decode=True) or b""
    charset = part.get_content_charset()
    if kind == "text/plain":
        return _decode(data, charset)
    if charset is None and (named := _META_CHARSET.search(data[:4_096])):
        charset = named[1].decode().lower()
        # A page that can be searched for its charset like this isn't in one of these.
        if re.match("utf[-_]?(16|32)", charset):
            charset = None
    return html_text(_decode(data, charset))
