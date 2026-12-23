"""Scores a filter on labelled messages.

The report holds counts, rates, source names and exception type names. It never holds
message ids, email text, a decision's reason or an exception's message.
"""

import hashlib
from bisect import insort
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from math import sqrt
from statistics import NormalDist
from typing import Protocol

from inbox_guard.decision import Decision, Verdict

TARGET = 200  # at most 1 in this many good emails may be filtered
_Z = NormalDist().inv_cdf(0.975)  # 95%, two-sided


class Message(Protocol):
    id: str
    raw: bytes
    label: str  # "good" or "spam"
    source: str
    era: str


@dataclass
class Count:
    """The messages with one label."""

    available: int = 0  # before sampling
    scored: int = 0
    filtered: int = 0
    unsure: int = 0
    errors: int = 0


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
    at_most: int | None = None  # the sampling limit per source and label
    overall: Tally = field(default_factory=Tally)
    groups: dict[tuple[str, str], Tally] = field(  # by source and era
        default_factory=lambda: defaultdict(Tally)
    )
    errors: Counter[str] = field(default_factory=Counter)  # by exception type

    @property
    def is_sample(self) -> bool:
        return any(
            count.scored < count.available
            for count in (self.overall.good, self.overall.spam)
        )

    @property
    def exceeds_target(self) -> bool:
        good = self.overall.good
        return good.filtered * TARGET > good.scored

    @property
    def meets_target(self) -> bool:
        """Never true after an error, as a filter that fails also filters nothing."""
        measured = self.overall.good.scored > 0 and not self.errors
        return measured and not self.exceeds_target

    def counts_for(self, message: Message) -> tuple[Count, Count]:
        group = self.groups[message.source, message.era]
        return self.overall.of(message.label), group.of(message.label)


def score(
    messages: Iterable[Message],
    filter_email: Callable[[bytes], Decision],
    at_most: int | None = None,
) -> Score:
    """Run the filter on each message, or on `at_most` per source and label."""
    if at_most is not None and at_most < 1:
        raise ValueError("at_most must be 1 or more")
    result = Score(at_most)
    chosen = _counted(messages, result)
    if at_most is not None:
        chosen = _sample(chosen, at_most)
    for message in chosen:
        filtered = unsure = error = False
        try:
            decision = filter_email(message.raw)
            filtered = decision.leaves_inbox
            unsure = decision.verdict is Verdict.UNSURE
        except Exception as exception:  # the email is kept, as in the app
            filtered, error = False, True
            result.errors[type(exception).__name__] += 1
        for count in result.counts_for(message):
            count.scored += 1
            count.filtered += filtered
            count.unsure += unsure
            count.errors += error
    return result


def _counted(messages: Iterable[Message], result: Score) -> Iterator[Message]:
    for message in messages:
        for count in result.counts_for(message):
            count.available += 1
        yield message


def _sample(messages: Iterable[Message], at_most: int) -> Iterator[Message]:
    """The messages whose ids hash lowest, whatever order they arrive in."""
    lowest: dict[tuple[str, str], list[Message]] = defaultdict(list)
    for message in messages:
        kept = lowest[message.source, message.label]
        insort(kept, message, key=_sample_rank)
        del kept[at_most:]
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


def report(result: Score, split: str) -> str:
    """Markdown for docs/RESULTS.md. `split` names the messages that were scored."""
    overall = result.overall
    lines = [
        f"Split: {split}",
        "",
        f"Scored: {_scored(overall.good)} good and {_scored(overall.spam)} spam",
        "",
    ]
    total_name = "All"
    if result.is_sample:
        total_name = "All sampled, unweighted"
        lines += [
            f"**This is a sample**, of at most {result.at_most:,} messages for each "
            "source and label. Its bottom row mixes sources in different proportions "
            "from the full set, so it doesn't estimate the full-set rate. Read the "
            "rate for each source.",
            "",
        ]
    lines += [
        f"Target, at most 1 in {TARGET} good emails filtered: {_verdict(result)}",
        "",
        "| Source | Era | Good filtered (95% range) | Spam caught (95% range) "
        "| Good unsure | Spam unsure | Good errors | Spam errors |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for (source, era), tally in sorted(result.groups.items()):
        lines.append(_row(source, era, tally))
    # A range for the bottom row of a sample would suggest it estimates the full set.
    lines.append(_row(total_name, "", overall, with_range=not result.is_sample))
    if result.errors:
        names = ", ".join(f"{name} {n:,}" for name, n in sorted(result.errors.items()))
        lines += ["", f"Errors, counted as kept: {names}"]
    return "\n".join(lines) + "\n"


def _verdict(result: Score) -> str:
    if result.meets_target or result.exceeds_target:
        verdict = "**pass**" if result.meets_target else "**fail**"
        if result.is_sample:
            verdict += ", on this sample only"
    elif result.errors:
        verdict = "**no result**"
    else:
        verdict = "**not measured**, as no good emails were scored"
    if stopped := result.errors.total():
        emails = "email" if stopped == 1 else "emails"
        verdict += (
            ". This score isn't valid, because the filter stopped with an error on "
            f"{stopped:,} {emails}"
        )
    return verdict


def _row(source: str, era: str, tally: Tally, with_range: bool = True) -> str:
    good, spam = tally.good, tally.spam
    cells = [
        source,
        era,
        _rate(good, with_range),
        _rate(spam, with_range),
        *(_or_dash(count, count.unsure) for count in (good, spam)),
        *(_or_dash(count, count.errors) for count in (good, spam)),
    ]
    return f"| {' | '.join(cells)} |"


def _scored(count: Count) -> str:
    if count.scored == count.available:
        return f"{count.scored:,}"
    return f"{count.scored:,} of {count.available:,}"


def _or_dash(count: Count, number: int) -> str:
    return f"{number:,}" if count.scored else "-"


def _rate(count: Count, with_range: bool) -> str:
    interval = wilson_interval(count.filtered, count.scored)
    if interval is None:
        return "-"
    rate = count.filtered / count.scored
    text = f"{count.filtered:,} of {count.scored:,}, {rate:.2%}"
    low, high = interval
    return f"{text} ({low:.2%} to {high:.2%})" if with_range else text
