"""Checks the scoring core against its requirements, not against how it is written."""

import json
import math
import os
import random
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest

from inbox_guard.decision import Decision, Verdict
from inbox_guard.scoring import Count, Score, Tally, report, score, wilson_interval

ROOT = Path(__file__).parent.parent
Z2 = 1.959963984540054**2  # from a printed normal table, squared


@dataclass(frozen=True)
class Mail:
    id: str
    raw: bytes
    label: str = "good"
    source: str = "made-up"
    era: str = "recent"


def mail(name, word="keep", **fields):
    raw = f"From: ana@example.com\nSubject: {name}\n\n{word}".encode()
    return Mail(str(name), raw, **fields)


def obey(raw):
    word = raw.rsplit(b"\n", 1)[-1].decode()
    if word == "crash":
        raise RuntimeError("SECRET-ERROR ana@example.com")
    return Decision(Verdict(word), "SECRET-REASON ana@example.com")


def words(*counts, **fields):
    """words(("keep", 3), ("crash", 1)) is four emails with their own ids."""
    prefix = "-".join(fields.values())
    expanded = [word for word, count in counts for _ in range(count)]
    return [mail(f"{prefix}-{n}", word, **fields) for n, word in enumerate(expanded)]


def verdict_line(text):
    return next(line for line in text.splitlines() if line.startswith("Target"))


def table(text):
    """The report's rows, as dictionaries keyed by column heading."""
    lines = [line for line in text.splitlines() if line.startswith("|")]
    split = [[cell.strip() for cell in line[1:-1].split("|")] for line in lines]
    heading, _, *rows = split
    assert all(len(row) == len(heading) for row in rows)
    return [dict(zip(heading, row, strict=True)) for row in rows]


# What the filter is given, and what it may return


ODD_MAIL = [
    b"",
    b"\n\n",
    b"no headers at all",
    b"Subject: no sender\n\nhello",
    b"From: ana@example.com\nSubject: empty body\n\n",
    b"From: ana@example.com\r\nSubject: =?utf-8?B?broken\r\n\r\n\xff\xfe\x00\x81",
    b"Content-Type: text/plain; charset=no-such-charset\n\n\xe9\xe8",
]


@pytest.mark.parametrize("raw", ODD_MAIL)
@pytest.mark.parametrize("at_most", [None, 1])
def test_odd_mail_reaches_the_filter_unchanged_and_alone(raw, at_most):
    calls = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return Decision(Verdict.KEEP, "")

    message = Mail("1", raw, "spam", "SOURCE", "ERA")
    result = score([message], spy, good_at_most=at_most, spam_at_most=at_most)
    assert calls == [((raw,), {})]
    assert type(calls[0][0][0]) is bytes
    assert result.overall.spam.scored == 1


@pytest.mark.parametrize("label", ["good", "spam"])
@pytest.mark.parametrize(
    "answer",
    ["filter", "FILTER", "", "maybe?", b"filter", None, True, 1, Verdict.FILTER]
    + [{"verdict": "filter"}, ["filter"], ("filter", "a reason")],
    ids=repr,
)
def test_an_answer_that_is_not_a_decision_is_an_error_and_never_filters(answer, label):
    messages = [mail(n) for n in range(200)] + [mail("x", "odd", label=label)]
    result = score(messages, lambda raw: answer if raw.endswith(b"odd") else obey(raw))
    count = result.overall.of(label)
    assert (count.filtered, count.unsure, count.errors) == (0, 0, 1)
    assert not result.meets_target
    assert "**pass**" not in report(result, "tuning", "made-up filter")


@pytest.mark.parametrize("text", ["filter", "FILTER", "unsure", "nonsense", ""])
def test_a_decision_holding_plain_text_never_filters(text):
    result = score([mail(1), mail(2, label="spam")], lambda raw: Decision(text, ""))
    assert result.overall.good.filtered == result.overall.spam.filtered == 0


# Counts


def test_every_count_matches_a_separate_tally():
    rng = random.Random(7)
    messages = [
        mail(
            n,
            rng.choice(["keep", "filter", "unsure", "crash"]),
            label=rng.choice(["good", "spam"]),
            source=rng.choice(["one", "two", "three"]),
            era=rng.choice(["old", "recent"]),
        )
        for n in range(600)
    ]
    expected = Counter()
    for m in messages:
        word = m.raw.rsplit(b"\n", 1)[-1].decode()
        for group in ((m.source, m.era), ("All", "")):
            expected[group, m.label, word] += 1
            expected[group, m.label, "scored"] += 1

    result = score(messages, obey)
    tallies = {**result.groups, ("All", ""): result.overall}
    assert set(tallies) == {group for group, _, _ in expected}
    for group, tally in tallies.items():
        for label in ("good", "spam"):
            count = tally.of(label)
            assert count.available == count.scored == expected[group, label, "scored"]
            assert count.filtered == expected[group, label, "filter"]
            assert count.unsure == expected[group, label, "unsure"]
            assert count.errors == expected[group, label, "crash"]

    rows = table(report(result, "tuning", "made-up filter"))
    assert {(row["Source"], row["Era"]) for row in rows} == set(tallies)
    for row in rows:
        group = row["Source"], row["Era"]
        for label, rate in (("good", "Good filtered"), ("spam", "Spam caught")):
            name = label.capitalize()
            hits = expected[group, label, "filter"]
            total = expected[group, label, "scored"]
            shown = f"{hits} of {total}, {100 * hits / total:.2f}% ("
            assert row[f"{rate} (95% range)"].startswith(shown)
            assert row[f"{name} unsure"] == str(expected[group, label, "unsure"])
            assert row[f"{name} errors"] == str(expected[group, label, "crash"])


@pytest.mark.parametrize(("label", "other"), [("good", "Spam"), ("spam", "Good")])
def test_a_label_with_no_messages_shows_only_dashes(label, other):
    text = report(score([mail(1, label=label)], obey), "tuning", "made-up filter")
    for row in table(text):
        cells = [value for key, value in row.items() if key.startswith(other)]
        assert cells == ["-", "-", "-"]


def test_a_group_the_sample_missed_shows_dashes_and_not_zero():
    messages = [mail(n, source="one", era=era) for n, era in enumerate(["old", "new"])]
    rows = table(
        report(
            score(messages, obey, good_at_most=1, spam_at_most=1),
            "tuning",
            "made-up filter",
        )
    )
    shown = sorted(row["Good filtered (95% range)"] for row in rows[:2])
    assert shown[0] == "-"
    assert shown[1].startswith("0 of 1")


def test_no_messages_shows_no_rate_and_no_pass():
    text = report(score([], obey), "tuning", "made-up filter")
    assert "%" not in "".join(table(text)[0].values())
    assert "**pass**" not in text


# The target


@pytest.mark.parametrize(
    ("scored", "filtered", "passes"),
    [
        (200 * 10**18, 10**18, True),
        (200 * 10**18 - 1, 10**18, False),  # the same rate, to a float
        (200 * 10**18, 10**18 + 1, False),
    ],
)
def test_the_target_does_not_round(scored, filtered, passes):
    good = Count(available=scored, scored=scored, filtered=filtered)
    result = Score(overall=Tally(good=good))
    assert result.meets_target is passes
    assert result.exceeds_target is not passes


def test_spam_alone_never_passes():
    result = score(words(("filter", 300), label="spam"), obey)
    assert not result.meets_target
    assert "**pass**" not in report(result, "tuning", "made-up filter")


def test_filtered_spam_does_not_count_against_the_target():
    messages = words(("keep", 200), label="good") + words(("filter", 90), label="spam")
    assert score(messages, obey).meets_target


# Errors


@pytest.mark.parametrize("label", ["good", "spam"])
@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("slow"),
        ConnectionRefusedError("down"),
        json.JSONDecodeError("nonsense", "{", 0),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "odd encoding"),
        KeyError("From"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_failing_model_keeps_the_email_and_never_passes(error, label):
    seen = []

    def filter_email(raw):
        seen.append(raw)
        if raw.endswith(b"crash"):
            raise error
        return obey(raw)

    broken = mail("broken", "crash", label=label)
    messages = [broken, *words(("keep", 400), label="good")]
    result = score(messages, filter_email)
    assert seen == [m.raw for m in messages]  # it went on after the error
    count = result.overall.of(label)
    assert (count.filtered, count.unsure, count.errors) == (0, 0, 1)
    assert result.errors == {type(error).__name__: 1}
    assert not result.meets_target
    text = report(result, "tuning", "made-up filter")
    assert "**pass**" not in text
    assert "**fail**" not in text
    assert type(error).__name__ in text


@pytest.mark.parametrize("error_label", ["good", "spam"])
@pytest.mark.parametrize(
    ("kept", "filtered", "fails"),
    [(198, 1, True), (199, 1, False), (397, 2, True), (398, 2, False)],
)
def test_with_an_error_only_an_exceeded_target_fails(
    kept, filtered, fails, error_label
):
    if error_label == "good":
        kept -= 1  # the email with the error counts as kept
    good = words(("keep", kept), ("filter", filtered), label="good")
    result = score([*good, mail("broken", "crash", label=error_label)], obey)
    line = verdict_line(report(result, "tuning", "made-up filter"))
    assert ("**fail**" in line) is fails
    assert "**pass**" not in line
    assert not result.meets_target


def test_stopping_the_run_by_hand_is_not_swallowed():
    def stop(raw):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        score([mail(1)], stop)


# The 95% range


@pytest.mark.parametrize(
    ("hits", "total", "low", "high"),
    [  # the worked examples in Newcombe, 1998, table I, method 3
        (81, 263, 0.2553, 0.3662),
        (15, 148, 0.0624, 0.1605),
        (0, 20, 0.0000, 0.1611),
        (1, 29, 0.0061, 0.1718),
    ],
)
def test_wilson_matches_published_values(hits, total, low, high):
    assert wilson_interval(hits, total) == pytest.approx((low, high), abs=6e-5)


@pytest.mark.parametrize("total", [1, 2, 7, 200, 40_000, 10**7])
def test_wilson_at_none_and_all(total):
    edge = Z2 / (total + Z2)  # what the formula reduces to by hand
    assert wilson_interval(0, total) == pytest.approx((0, edge), abs=1e-9)
    assert wilson_interval(total, total) == pytest.approx((1 - edge, 1), abs=1e-9)


@pytest.mark.parametrize("total", [1, 3, 50, 333, 40_199])
def test_wilson_bounds_solve_the_equation_that_defines_them(total):
    for hits in {0, 1, total // 3, total // 2, total - 1, total}:
        rate = hits / total
        low, high = wilson_interval(hits, total)
        assert 0 <= low < high <= 1
        assert low <= rate + 1e-12
        assert high >= rate - 1e-12
        for bound in (low, high):
            distance = (rate - bound) ** 2
            allowed = Z2 * bound * (1 - bound) / total
            assert math.isclose(distance, allowed, rel_tol=1e-6, abs_tol=1e-12)


# Sampling


def sampled(messages, at_most):
    """The raw emails that were scored, and the score."""
    seen = []

    def spy(raw):
        seen.append(raw)
        return obey(raw)

    return seen, score(messages, spy, good_at_most=at_most, spam_at_most=at_most)


def test_a_sample_is_limited_per_source_and_label_across_eras():
    messages = [
        m
        for source in ("one", "two")
        for label in ("good", "spam")
        for era in ("old", "recent")
        for m in words(("keep", 40), source=source, label=label, era=era)
    ]
    seen, result = sampled(messages, 7)
    assert len(seen) == len(set(seen)) == 28
    for source in ("one", "two"):
        for label in ("good", "spam"):
            counts = [result.groups[source, era].of(label) for era in ("old", "recent")]
            assert sum(count.scored for count in counts) == 7
            assert [count.available for count in counts] == [40, 40]


def test_a_sample_and_its_report_do_not_depend_on_input_order():
    messages = [
        m
        for label in ("good", "spam")
        for m in words(("keep", 60), ("filter", 30), ("crash", 9), label=label)
    ]
    first, result = sampled(messages, 20)
    text = report(result, "tuning", "made-up filter")
    for seed in range(5):
        random.Random(seed).shuffle(messages)
        again, result = sampled(messages, 20)
        assert set(again) == set(first)
        assert report(result, "tuning", "made-up filter") == text


def test_a_sample_is_chosen_by_id_and_not_by_content_or_position():
    def chosen(word):
        by_raw = {m.raw: m.id for m in words((word, 200), label="good")}
        messages = [Mail(name, raw) for raw, name in by_raw.items()]
        return {by_raw[raw] for raw in sampled(messages, 20)[0]}

    ids = [m.id for m in words(("keep", 200), label="good")]
    assert chosen("keep") == chosen("filter")
    assert chosen("keep") not in (set(ids[:20]), set(ids[-20:]))
    assert chosen("keep") not in (set(sorted(ids)[:20]), set(sorted(ids)[-20:]))


def test_a_sample_is_the_same_in_every_run():
    """Python's own hash() changes between runs, so it can't be what chooses."""
    code = (
        "from tests.test_scoring_requirements import sampled, words\n"
        "print(sorted(sampled(words(('keep', 200), label='good'), 20)[0]))"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    }
    assert len(outputs) == 1
    assert "example.com" in outputs.pop()


@pytest.mark.parametrize("extra", ["keep", "filter", "crash"])
def test_a_sample_is_always_labelled_whatever_the_result(extra):
    messages = words((extra, 9), label="good") + words(("filter", 9), label="spam")
    result = score(messages, obey, good_at_most=3, spam_at_most=3)
    text = report(result, "tuning", "made-up filter")
    assert result.is_sample
    assert "**This is a sample**" in text
    assert "doesn't estimate the full-set rate" in text
    assert "3 of 9 good and 3 of 9 spam" in text
    line = verdict_line(text)
    assert "**no result**, because only a sample of the good emails" in line
    *groups, total = table(text)
    assert total["Source"] == "All"
    for column in ("Good filtered (95% range)", "Spam caught (95% range)"):
        assert "sampled, unweighted" in total[column]
        assert " to " not in total[column]
        assert all(" to " in row[column] for row in groups)


def test_a_sample_of_only_one_label_is_still_labelled():
    messages = words(("keep", 3), label="good") + words(("filter", 9), label="spam")
    text = report(
        score(messages, obey, good_at_most=3, spam_at_most=3),
        "tuning",
        "made-up filter",
    )
    assert "**This is a sample**" in text
    # Every good email was scored, so there is a verdict.
    assert "**pass**. Spam caught: 100.00% (sampled, unweighted)." in verdict_line(text)
    total = table(text)[-1]
    assert " to " in total["Good filtered (95% range)"]
    assert "sampled, unweighted" in total["Spam caught (95% range)"]


# Privacy


@pytest.mark.parametrize("at_most", [None, 3])
def test_nothing_private_is_in_the_report_the_score_or_the_output(at_most, capsys):
    messages = [
        Mail(
            f"SECRET-ID-{label}-{n}",
            f"From: SECRET@example.com\nSubject: SECRET\n\nSECRET\n{word}".encode(),
            label,
        )
        for label in ("good", "spam")
        for n, word in enumerate(["keep", "filter", "unsure", "crash", "SECRET"])
    ]
    result = score(messages, obey, good_at_most=at_most, spam_at_most=at_most)
    text = report(result, "tuning", "made-up filter")
    out, err = capsys.readouterr()
    for place in (text, repr(result), out, err):
        assert "SECRET" not in place
        assert "example.com" not in place


def test_the_report_names_errors_by_type_only():
    class ModelDown(Exception):
        pass

    def fail(raw):
        try:
            raise ValueError("SECRET-CAUSE")
        except ValueError as cause:
            error = ModelDown("SECRET-MESSAGE", raw)
            error.add_note("SECRET-NOTE")
            raise error from cause

    text = report(score([mail("SECRET-ID")], fail), "tuning", "made-up filter")
    assert "ModelDown 1" in text
    assert "SECRET" not in text
