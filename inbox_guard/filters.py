"""The filters that can be scored, by name. Each sees only an email's raw bytes.

A filter never prints or logs email text, or writes it to a file. scripts/score.py also
silences what a filter prints, but the app that runs it may not.
"""

from collections.abc import Callable

from inbox_guard.decision import Decision, Verdict


def keep_everything(raw: bytes) -> Decision:
    """The baseline: what happens without a filter."""
    return Decision(Verdict.KEEP, "keeps all mail")


FILTERS: dict[str, Callable[[bytes], Decision]] = {
    "keep-everything": keep_everything,
}
