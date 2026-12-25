"""The filters that can be scored, by name. Each sees only an email's raw bytes.

A filter never prints or logs email text, or writes it to a file. scripts/score.py also
silences what a filter prints, but the app that runs it may not. A filter also uses no
network, except to reach the local model.

A filter is made of steps. A step returns a Decision, or None if it has no opinion.
"""

from collections.abc import Callable
from functools import partial

from inbox_guard.decision import Decision, Verdict
from inbox_guard.header_signals import check_headers
from inbox_guard.lists import Lists, check_lists
from inbox_guard.local_model import check_model

Step = Callable[[bytes], Decision | None]


def keep_everything(raw: bytes) -> Decision:
    """The baseline: what happens without a filter."""
    return Decision(Verdict.KEEP, "keeps all mail")


def first_sure(*steps: Step) -> Callable[[bytes], Decision]:
    """A filter that runs the steps in order. The first sure one wins.

    A step isn't sure if it returns None or UNSURE. If no step is sure, neither is the
    filter, so the email stays in the inbox. An error in a step is not hidden.
    """

    def filter_email(raw: bytes) -> Decision:
        for step in steps:
            decision = step(raw)
            if decision is not None and decision.verdict is not Verdict.UNSURE:
                return decision
        return Decision(Verdict.UNSURE, "no step was sure")

    filter_email.steps = steps
    return filter_email


def uses_model(filter_email: Callable[[bytes], Decision]) -> bool:
    return check_model in getattr(filter_email, "steps", ())


# Empty, because public email has no owner whose lists could be used.
_no_lists = partial(check_lists, Lists())

# These are for scoring, so they use the form of the model step that raises if the model
# can't be used. The app builds its own filter in guard.py, with the user's lists.
FILTERS: dict[str, Callable[[bytes], Decision]] = {
    "keep-everything": keep_everything,
    "lists": first_sure(_no_lists),
    "headers": first_sure(check_headers),
    "lists+headers": first_sure(_no_lists, check_headers),
    "model": first_sure(check_model),
    "lists+headers+model": first_sure(_no_lists, check_headers, check_model),
}
