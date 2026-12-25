"""Turns the HTML of an email into the text that a reader would see.

This covers what is simple to tell: code, comments, and elements that are hidden by
their own attributes. Classes, colours and tiny letters aren't looked at. It is one pass
that only moves forward, so the time grows with the length and no faster.
"""

import html
import re
from collections import defaultdict
from typing import NamedTuple

_TAG = re.compile(r"<(?:(/?)([a-zA-Z][^\s/>]*)|!--|[!?/])")
_COMMENT_END = re.compile(r"--!?>")
_TAG_END_OR_QUOTE = re.compile(r">|=\s*([\"'])")
_ATTRIBUTE = re.compile(r"([^\s=/\"'>]+)(?:\s*=\s*(\"[^\"]*\"?|'[^']*'?|[^\s>]*))?")
_ZERO = re.compile(r"(?=[.]?0)0*[.]?0*(?:[a-z]+|%)?")
_FONT_SIZE = re.compile(
    r"(?:^|\s)([\d.]+(?:[a-z]+|%)|0|(?:x+-)?(?:small|large)|medium)(?=[\s/]|$)"
)
MAX_ATTRIBUTES = 2_000  # characters that are looked at in one tag

# What is in these isn't HTML, so a "<" means nothing, and only the end tag ends them.
_CODE_END = {
    name: re.compile(rf"</{name}\b", re.IGNORECASE)
    for name in ("script", "style", "title", "textarea")
}
_NOT_SHOWN = {"template", "noscript", "select"}


def _names(names: str) -> list[str]:
    return names.split()


# These don't separate words, and the second group never holds anything.
_INLINE = set(_names("a abbr b big code em font i s small span strong sub sup tt u"))
_EMPTY = set(_names("area base br col embed hr img input link meta source wbr"))
_BLOCKS = _names(
    "address article aside blockquote center div dl footer form h1 h2 h3 h4 h5 h6 "
    "header hr main nav ol p pre section table ul"
)

# Elements whose end tag may be left out. A new one of the first names ends an open one
# of the second, unless one of the third was opened in between.
_ENDS = {
    **dict.fromkeys(_BLOCKS, (("p",), ("table", "td", "th"))),
    **dict.fromkeys(("td", "th"), (("td", "th"), ("table",))),
    "tr": (("tr", "td", "th"), ("table",)),
    "li": (("li", "p"), ("ul", "ol", "table", "td", "th")),
}
_TABLE_PARTS = {"table", "tbody", "thead", "tfoot", "tr", "td", "th"}

QUOTE, QUOTE_END = " [quoted] ", " [end of quote] "

_LEADING_ZEROS = re.compile(r"(&#[xX]?)0+(?=[0-9a-fA-F])")
_HUGE_NUMBER = re.compile(r"&#(?:[0-9]{8,}|[xX][0-9a-fA-F]{7,});?")


class _Element(NamedTuple):
    name: str
    hidden: bool  # with everything in it
    unseen: bool = False  # visibility:hidden, unless something in it is visible
    tiny: bool = False  # letters of size 0, unless something in it sets another size


def html_text(source: str) -> str:
    """The text that is shown. Something that never ends, as in a browser, hides all
    that follows, for example an open comment."""
    shown: list[str] = []
    page = _Page(shown)
    at = 0
    while tag := _TAG.search(source, at):
        if page.is_visible:
            shown.append(source[at : tag.start()])
        end = _tag_end(source, tag)
        if end is None:
            return _unescape("".join(shown))
        at = end
        if not tag[2]:
            continue
        name = tag[2].lower()
        if name not in _INLINE:
            shown.append(" ")
        if tag[1]:
            page.close(name)
        elif name in _CODE_END:
            code_end = _CODE_END[name].search(source, at)
            if not code_end:
                return _unescape("".join(shown))
            at = code_end.start()
        else:
            page.open(name, source[tag.end() : at - 1])
    if page.is_visible:
        shown.append(source[at:])
    return _unescape("".join(shown))


def _tag_end(source: str, tag: re.Match) -> int | None:
    """Where the text goes on, or None if the tag or comment never ends."""
    at = tag.end()
    if tag[0] == "<!--":
        for at_once in (">", "->"):
            if source.startswith(at_once, at):
                return at + len(at_once)
        end = _COMMENT_END.search(source, at)
        return end.end() if end else None
    if not tag[2]:
        return source.find(">", at) + 1 or None
    while found := _TAG_END_OR_QUOTE.search(source, at):
        if not found[1]:
            return found.end()
        at = source.find(found[1], found.end()) + 1  # a ">" in quotes ends nothing
        if not at:
            return None
    return None


class _Page:
    """The elements that are open at one point in the page."""

    def __init__(self, shown: list[str]) -> None:
        self._shown = shown
        self._open: list[_Element] = []
        # Where each name is in the list, so that nothing has to be searched.
        self._places: defaultdict[str, list[int]] = defaultdict(list)

    @property
    def is_visible(self) -> bool:
        return not self._open or not any(self._open[-1][1:])

    def open(self, name: str, attributes: str) -> None:
        if name in _ENDS:
            ended, unless = _ENDS[name]
            after = max(map(self._last, unless))
            places = [place for place in map(self._last, ended) if place > after]
            if places:
                self._end(min(places))
        in_drawing = self._places["svg"] or self._places["math"]
        if name in _EMPTY or (in_drawing and attributes.endswith("/")):
            return
        hidden, unseen, tiny = _look(name, attributes[:MAX_ATTRIBUTES])
        parent = self._open[-1] if self._open else _Element("", False)
        self._places[name].append(len(self._open))
        self._open.append(
            _Element(
                name,
                parent.hidden or hidden or name in _NOT_SHOWN,
                parent.unseen if unseen is None else unseen,
                parent.tiny if tiny is None else tiny,
            )
        )
        if name == "blockquote" and self.is_visible:
            self._shown.append(QUOTE)

    def close(self, name: str) -> None:
        place = self._last(name)
        # Within a table cell, a browser ignores an end tag of something around it.
        in_cell = max(self._last("td"), self._last("th")) > place
        if place >= 0 and (name in _TABLE_PARTS or not in_cell):
            self._end(place)

    def _last(self, name: str) -> int:
        places = self._places.get(name)
        return places[-1] if places else -1

    def _end(self, place: int) -> None:
        """End the element at this place, and all in it."""
        while len(self._open) > place:
            if self._open[-1].name == "blockquote" and self.is_visible:
                self._shown.append(QUOTE_END)
            self._places[self._open.pop().name].pop()


def _look(name: str, attributes: str) -> tuple[bool, bool | None, bool | None]:
    """What an element says of itself: hidden, unseen and tiny, as in _Element.

    The last two are None if it doesn't say, and then it is as what it is in.
    """
    lower = attributes.lower()
    if not any(word in lower for word in ("hidden", "style", "size")):
        return False, None, None
    found: dict[str, str] = {}
    for attribute, value in _ATTRIBUTE.findall(lower):
        found.setdefault(attribute, value.strip("\"'"))
    style = {}
    size = "medium" if name == "font" and "size" in found else ""
    for rule in _unescape(found.get("style", "")).split(";"):
        key, _, value = rule.partition(":")
        key = key.strip()
        value = " ".join(value.replace("!", " !").split())
        value = value.removesuffix("!important").strip()
        style[key] = value
        if key == "font-size":
            size = value
        elif key == "font" and (named := _FONT_SIZE.search(value)):
            size = named[1]

    def is_zero(key: str) -> bool:
        return bool(_ZERO.fullmatch(style.get(key, "")))

    hidden = (
        "hidden" in found
        or style.get("display") == "none"
        or is_zero("opacity")
        or (is_zero("max-height") and style.get("overflow") == "hidden")
    )
    unseen = {"hidden": True, "visible": False}.get(style.get("visibility", ""))
    if _ZERO.fullmatch(size):
        return hidden, unseen, True
    # A relative size, such as 100%, is still 0 in an element of size 0.
    says_nothing = size in ("", "inherit") or re.search(r"(?<!r)em$|%$", size)
    return hidden, unseen, None if says_nothing else False


def _unescape(text: str) -> str:
    """Like html.unescape, which fails on a number with thousands of digits."""
    text = _HUGE_NUMBER.sub("\ufffd", _LEADING_ZEROS.sub(r"\1", text))
    return html.unescape(text)
