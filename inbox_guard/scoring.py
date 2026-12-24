"""Scores a filter on labelled messages.

The report holds counts, rates, source names and exception type names. It never holds
message ids, email text, a decision's reason or an exception's message.

In the app, a model that is down means "unsure". A filter that uses a model must raise
instead when it is scored. If it hides an outage as unsure, nothing is filtered and the
run can pass without the model having read anything.
"""

import hashlib
import re
from bisect import insort
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from math import sqrt
from statistics import NormalDist
from typing import Protocol

from inbox_guard import local_model
from inbox_guard.decision import Decision, Verdict

TARGET = 200  # at most 1 in this many good emails may be filtered
_Z = NormalDist().inv_cdf(0.975)  # 95%, two-sided


class Message(Protocol):
    id: str
    raw: bytes
    label: str  # "good" or "spam"
    source: str
    era: str


class InvalidDecision(Exception):
    """The filter returned something that isn't a Decision with a real Verdict."""


@dataclass
class Count:
    """The messages with one label."""

    available: int = 0  # before sampling
    scored: int = 0
    filtered: int = 0
    unsure: int = 0
    errors: int = 0
    # What came of the emails that reached the local model step, if there is one.
    model: Counter[str] = field(default_factory=Counter)

    @property
    def is_sample(self) -> bool:
        return self.scored < self.available


@dataclass
class Tally:
    good: Count = field(default_factory=Count)
    spam: Count = field(default_factory=Count)

    def of(self, label: str) -> Count:
        if label not in ("good", "spam"):
            raise ValueError("a message's label must be good or spam")
        return self.good if label == "good" else self.spam


@dataclass
class Score:
    good_at_most: int | None = None  # the sampling limits, for each source
    spam_at_most: int | None = None
    overall: Tally = field(default_factory=Tally)
    groups: dict[tuple[str, str], Tally] = field(  # by source and era
        default_factory=lambda: defaultdict(Tally)
    )
    errors: Counter[str] = field(default_factory=Counter)  # by exception type

    @property
    def is_sample(self) -> bool:
        return self.overall.good.is_sample or self.overall.spam.is_sample

    @property
    def model_never_answered(self) -> bool:
        """The model step ran but judged no good email, so a pass would mean nothing."""
        good, spam = self.overall.good.model, self.overall.spam.model
        return bool(good or spam) and not good[local_model.CLEAR]

    @property
    def exceeds_target(self) -> bool:
        """Like `meets_target`, this is only judged when every good email was scored."""
        good = self.overall.good
        return not good.is_sample and good.filtered * TARGET > good.scored

    @property
    def meets_target(self) -> bool:
        """Never true after an error, as a filter that fails also filters nothing."""
        good = self.overall.good
        measured = good.scored > 0 and not good.is_sample and not self.errors
        answered = not self.model_never_answered
        return measured and answered and not self.exceeds_target

    def counts_for(self, message: Message) -> tuple[Count, Count]:
        group = self.groups[message.source, message.era]
        return self.overall.of(message.label), group.of(message.label)


def score(
    messages: Iterable[Message],
    filter_email: Callable[[bytes], Decision],
    *,
    good_at_most: int | None = None,
    spam_at_most: int | None = None,
) -> Score:
    """Run the filter on each message, or on a limited number from each source.

    Limiting the good mail means that the target can't be judged.
    """
    limits = {"good": good_at_most, "spam": spam_at_most}
    if any(limit is not None and limit < 1 for limit in limits.values()):
        raise ValueError("a sampling limit must be 1 or more")
    result = Score(good_at_most, spam_at_most)
    for message in _sample(_counted(messages, result), limits):
        filtered = unsure = error = False
        before = local_model.answers.copy()
        try:
            decision = filter_email(message.raw)
            # A subclass could change its answer between one look and the next.
            if type(decision) is not Decision or not any(
                decision.verdict is verdict for verdict in Verdict
            ):
                raise InvalidDecision
            filtered = decision.leaves_inbox  # the rule that the app uses
            unsure = decision.verdict is Verdict.UNSURE
        except Exception as exception:  # the email is kept, as in the app
            error = True
            result.errors[safe_type_name(exception)] += 1
        for count in result.counts_for(message):
            count.scored += 1
            count.filtered += filtered
            count.unsure += unsure
            count.errors += error
            count.model += local_model.answers - before
    return result


def safe_type_name(error: BaseException) -> str:
    """The error's type, unless the name is odd enough to have been made from text."""
    name = type(error).__name__
    return name if is_safe_name(name) else "other"


def is_safe_name(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,49}", name))


def _counted(messages: Iterable[Message], result: Score) -> Iterator[Message]:
    seen: set[str] = set()
    for message in messages:
        if message.id in seen:
            raise ValueError("two messages have the same id")
        seen.add(message.id)
        for count in result.counts_for(message):
            count.available += 1
        yield message


def _sample(
    messages: Iterable[Message], limits: dict[str, int | None]
) -> Iterator[Message]:
    """All messages with an unlimited label, and those whose ids hash lowest if not."""
    lowest: dict[tuple[str, str], list[Message]] = defaultdict(list)
    for message in messages:
        limit = limits[message.label]
        if limit is None:
            yield message
            continue
        kept = lowest[message.source, message.label]
        insort(kept, message, key=_sample_rank)
        del kept[limit:]
    for kept in lowest.values():
        yield from kept


def _sample_rank(message: Message) -> str:
    return hashlib.sha256(f"inbox-guard-sample-1:{message.id}".encode()).hexdigest()


def wilson_interval(hits: int, total: int) -> tuple[float, float] | None:
    """The 95% range for a rate, or None if there is nothing to measure."""
    if total == 0:
        return None
    rate, z2 = hits / total, _Z**2
    centre = rate + z2 / (2 * total)
    margin = _Z * sqrt(rate * (1 - rate) / total + z2 / (4 * total**2))
    scale = 1 + z2 / total
    return max(0.0, (centre - margin) / scale), min(1.0, (centre + margin) / scale)


# The report


def report(result: Score, split: str, filter_name: str) -> str:
    """Markdown for docs/RESULTS.md. `split` names the messages that were scored."""
    overall = result.overall
    lines = [
        f"## Filter: {filter_name}",
        "",
        f"Split: {split}",
        "",
        f"Scored: {_scored(overall.good)} good and {_scored(overall.spam)} spam",
        "",
    ]
    for name, count, limit in (
        ("good mail", overall.good, result.good_at_most),
        ("spam", overall.spam, result.spam_at_most),
    ):
        if count.is_sample:
            lines += [
                f"**This is a sample** of the {name}, with at most {limit:,} messages "
                f"from each source. For {name}, the bottom row mixes sources in "
                "different proportions from the full set, so it doesn't estimate the "
                "full-set rate. Read the rate for each source.",
                "",
            ]
    lines += [
        f"Target, at most 1 in {TARGET} good emails filtered: {_verdict(result)}. "
        f"Spam caught: {_share(overall.spam, overall.spam.filtered)}. "
        f"Unsure: {_share(overall.good, overall.good.unsure)} of good and "
        f"{_share(overall.spam, overall.spam.unsure)} of spam",
        "",
        "| Source | Era | Good filtered (95% range) | Spam caught (95% range) "
        "| Good unsure | Spam unsure | Good errors | Spam errors |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for (source, era), tally in sorted(result.groups.items()):
        lines.append(_row(source, era, tally))
    lines.append(_row("All", "", overall, mixes_sources=True))
    if result.errors:
        names = ", ".join(f"{name} {n:,}" for name, n in sorted(result.errors.items()))
        lines += ["", f"Errors, counted as kept: {names}"]
    for name, count in (("good", overall.good), ("spam", overall.spam)):
        if count.model:
            counts = ", ".join(f"{k} {n:,}" for k, n in sorted(count.model.items()))
            lines += ["", f"Local model step, {name}: {counts}"]
    if overall.good.model or overall.spam.model:
        lines += [
            "",
            "| Source | Era | Good judged by the model | Good skipped "
            "| Spam judged by the model | Spam skipped |",
            "|---|---|---|---|---|---|",
        ]
        for (source, era), tally in sorted(result.groups.items()):
            lines.append(_model_row(source, era, tally))
        lines.append(_model_row("All", "", overall))
    return "\n".join(lines) + "\n"


def _verdict(result: Score) -> str:
    if result.meets_target or result.exceeds_target:
        verdict = "**pass**" if result.meets_target else "**fail**"
    elif result.overall.good.is_sample:
        verdict = "**no result**, because only a sample of the good emails was scored"
    elif result.errors or result.model_never_answered:
        verdict = "**no result**"
    else:
        verdict = "**not measured**, as no good emails were scored"
    if stopped := result.errors.total():
        emails = "email" if stopped == 1 else "emails"
        verdict += (
            ". This score isn't valid, because the filter stopped with an error on "
            f"{stopped:,} {emails}"
        )
    if result.model_never_answered:
        verdict += (
            ". This score isn't valid, because the model gave no clear answer "
            "on any good email"
        )
    return verdict


def _share(count: Count, number: int) -> str:
    if count.scored == 0:
        return "-"
    share = f"{number / count.scored:.2%}"
    return f"{share} (sampled, unweighted)" if count.is_sample else share


def _row(source: str, era: str, tally: Tally, mixes_sources: bool = False) -> str:
    good, spam = tally.good, tally.spam
    cells = [
        source,
        era,
        _rate(good, mixes_sources),
        _rate(spam, mixes_sources),
        *(_or_dash(count, count.unsure) for count in (good, spam)),
        *(_or_dash(count, count.errors) for count in (good, spam)),
    ]
    return f"| {' | '.join(cells)} |"


def _model_row(source: str, era: str, tally: Tally) -> str:
    """Skipped emails can't be filtered by the model, so they say nothing about it."""
    cells = [source, era]
    for count in (tally.good, tally.spam):
        judged = count.model[local_model.CLEAR] + count.model[local_model.UNCLEAR]
        skipped = count.model.total() - judged
        cells += [_or_dash(count, judged), _or_dash(count, skipped)]
    return f"| {' | '.join(cells)} |"


def _scored(count: Count) -> str:
    if count.scored == count.available:
        return f"{count.scored:,}"
    return f"{count.scored:,} of {count.available:,}"


def _or_dash(count: Count, number: int) -> str:
    return f"{number:,}" if count.scored else "-"


def _rate(count: Count, mixes_sources: bool) -> str:
    interval = wilson_interval(count.filtered, count.scored)
    if interval is None:
        return "-"
    rate = count.filtered / count.scored
    text = f"{count.filtered:,} of {count.scored:,}, {rate:.2%}"
    # A range here would suggest that the mix of samples estimates the full set.
    if mixes_sources and count.is_sample:
        return f"{text} (all sampled, unweighted)"
    low, high = interval
    return f"{text} ({low:.2%} to {high:.2%})"
