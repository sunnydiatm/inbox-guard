"""The first step of the filter: the user's own lists.

Reasons are fixed text. They never hold an address or anything else from an email.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

from inbox_guard.decision import Decision, Verdict
from inbox_guard.sender import normalise_address, read_sender


@dataclass(frozen=True)
class Lists:
    """Exact addresses, normalised here in the same way as those in an email."""

    blocked: Iterable[str] = field(default=frozenset(), repr=False)
    kept: Iterable[str] = field(default=frozenset(), repr=False)
    written_to: Iterable[str] = field(default=frozenset(), repr=False)

    def __post_init__(self) -> None:
        for name in ("blocked", "kept", "written_to"):
            entries = getattr(self, name)
            if isinstance(entries, str):
                raise TypeError("a list must hold addresses, not be one")
            addresses = frozenset(normalise_address(entry) for entry in entries)
            if None in addresses:  # it could never match, so the user should know
                raise ValueError("a list has an entry that isn't an email address")
            object.__setattr__(self, name, addresses)


def check_lists(lists: Lists, raw: bytes) -> Decision | None:
    """The user's own choice about the sender, or None if the lists don't settle it."""
    sender = read_sender(raw)
    # Blocking needs no proof. Forging a blocked sender only gets an email filtered.
    if sender.addresses & lists.blocked:
        return Decision(Verdict.FILTER, "on your block list")
    if not sender.passed_dmarc:
        return None  # may be forged, so it gets no special treatment
    if sender.established in lists.kept:
        return Decision(Verdict.KEEP, "on your keep list")
    if sender.established in lists.written_to:
        return Decision(Verdict.KEEP, "from someone you have written to")
    return None
