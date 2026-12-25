"""The second step of the filter: signs in the headers that an email is unwanted.

There are two, and both are text that is made to look different to a filter than to a
person. docs/DECISIONS.md lists what was left out, and why. A sender can write any
header, so this step never keeps an email. Reasons are fixed text.
"""

import re

from inbox_guard.decision import Decision, Verdict
from inbox_guard.headers import decoded_text, headers, is_reply, limited_headers

# Characters with no width, inside a word of plain Latin letters. Joiners, soft hyphens
# and direction marks aren't here, because some languages and emoji need them.
_HIDDEN = re.compile(r"(?<=[A-Za-z])[\u200b\u2060\ufeff]+(?=[A-Za-z])")
HIDDEN_AT_LEAST = 3  # one or two can come along with copied text

_WORD = re.compile(r"[^\W\d_]+")
_FOREIGN = re.compile(r"[\u0370-\u052f\u1f00-\u1fff]+")  # Greek and Cyrillic
# Cyrillic and Greek letters that look like Latin ones, written as codes because they
# can't be told apart here: a e o p c y x s i j h and A B E K M H O P C T X S I J, then
# o and A B E Z H I K M N O P T Y X.
_LOOK_ALIKES = frozenset(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0455\u0456\u0458\u04bb"
    "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0425\u0405\u0406\u0408"
    "\u03bf"
    "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7"
)


def check_headers(raw: bytes) -> Decision | None:
    """FILTER if the subject or the sender's name is disguised, otherwise None."""
    top, complete = limited_headers(raw)
    if not complete:
        return None  # what wasn't read could show that this is a reply
    found: dict[str, bytes] = {}
    for name, value in headers(top):
        found.setdefault(name, value)
    # A friend may answer or forward a disguised email, to ask whether it is real.
    if is_reply(found):
        return None
    sender_name = found.get("from", b"").rpartition(b"<")[0]
    for value in (found.get("subject", b""), sender_name):
        text = decoded_text(value)
        if len(_HIDDEN.findall(text)) >= HIDDEN_AT_LEAST:
            return Decision(Verdict.FILTER, "hidden characters inside words")
        words = _WORD.findall(text)
        if any(map(_is_disguised, words)) and not _has_foreign_word(words):
            return Decision(Verdict.FILTER, "foreign letters posing as Latin ones")
    return None


def _has_foreign_word(words: list[str]) -> bool:
    """Whether the text is partly in Cyrillic or Greek, where mixed words are normal.

    A single letter that looks like a Latin one is no proof, as it may be a fake "a".
    """
    return any(
        _FOREIGN.fullmatch(word) and (len(word) > 1 or word not in _LOOK_ALIKES)
        for word in words
    )


def _is_disguised(word: str) -> bool:
    """Whether a Latin word has look-alikes in it, and nothing else that is foreign.

    It takes two different ones. A single one can be a slip on a Russian keyboard, where
    the Latin and the Cyrillic C share a key. Look-alikes that are only at the end don't
    count, because Russian adds its own endings to foreign words, as in "PDF" with -akh.
    """
    foreign = [letter for letter in word if not letter.isascii()]
    return (
        len(set(foreign)) >= 2
        and len(foreign) < len(word) / 2
        and _LOOK_ALIKES.issuperset(foreign)
        and not word.startswith(re.sub(r"[^\x00-\x7f]+", "", word))
    )
