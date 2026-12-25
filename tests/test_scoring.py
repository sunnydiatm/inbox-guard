import random
from dataclasses import dataclass

import pytest

from inbox_guard.decision import Decision, Verdict
from inbox_guard.scoring import Score, report, score, wilson_interval


@dataclass(frozen=True)
class Mail:
    id: str
    raw: bytes
    label: str = "good"
    source: str = "made-up"
    era: str = "recent"


def mail(number, verdict="keep", **fields):
    """A made-up email. Its body tells the filter below what to do."""
    name = f"{fields.get('source')}-{fields.get('label')}-{number}"
    raw = f"From: ana@example.com\nSubject: {name}\n\n{verdict}".encode()
    return Mail(name, raw, **fields)


def obey(raw):
    word = raw.rsplit(b"\n", 1)[-1].decode()
    if word == "crash":
        raise RuntimeError("could not read: SECRET-ERROR")
    return Decision(Verdict(word), "SECRET-REASON")


def mails(count, filtered=0, **fields):
    return [
        mail(n, "filter" if n < filtered else "keep", **fields) for n in range(count)
    ]


def test_the_filter_gets_only_the_raw_bytes():
    calls = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return Decision(Verdict.KEEP, "")

    message = mail(1)
    score([message], spy)
    assert calls == [((message.raw,), {})]


@pytest.mark.parametrize(
    ("good", "filtered", "passes"),
    [
        (200, 1, True),
        (199, 1, False),
        (400, 2, True),
        (399, 2, False),
        (200, 2, False),
        (40_199, 201, False),  # shown as 0.50%
        (1, 0, True),
        (0, 0, False),
    ],
)
def test_the_target_is_exact(good, filtered, passes):
    result = score(mails(good, filtered), obey)
    assert result.meets_target is passes
    assert ("**pass**" in report(result, "tuning", "made-up filter")) is passes


def test_only_filter_counts_as_filtered_and_unsure_is_counted_apart():
    verdicts = ["keep", "unsure", "unsure", "filter"]
    messages = [
        mail(n, verdict, label=label)
        for label in ("good", "spam")
        for n, verdict in enumerate(verdicts)
    ]
    overall = score(messages, obey).overall
    for count in (overall.good, overall.spam):
        assert (count.scored, count.filtered, count.unsure) == (4, 1, 2)


def test_results_are_split_by_source_and_era():
    messages = [
        *mails(3, 1, source="one", era="old"),
        *mails(2, 2, source="one", era="recent", label="spam"),
        *mails(4, 0, source="two", era="old"),
    ]
    result = score(messages, obey)
    assert set(result.groups) == {("one", "old"), ("one", "recent"), ("two", "old")}
    assert result.groups["one", "old"].good.filtered == 1
    assert result.groups["one", "recent"].spam.filtered == 2
    assert (result.overall.good.scored, result.overall.spam.scored) == (7, 2)


def test_an_empty_group_shows_a_dash_and_not_a_rate():
    text = report(
        score(mails(2, 2, source="one", label="spam"), obey), "tuning", "made-up filter"
    )
    assert "**not measured**" in text
    row = next(line for line in text.splitlines() if line.startswith("| one"))
    assert row.split(" | ")[2] == "-"


def test_no_messages_at_all():
    result = score([], obey)
    assert not result.meets_target
    assert "**not measured**" in report(result, "tuning", "made-up filter")


def test_an_exception_keeps_the_email_and_is_counted():
    messages = [mail(1, "crash"), mail(2, "crash", label="spam"), mail(3)]
    result = score(messages, obey)
    assert result.overall.good.errors == result.overall.spam.errors == 1
    assert result.overall.good.filtered == result.overall.spam.filtered == 0
    assert result.errors == {"RuntimeError": 2}
    assert "RuntimeError 2" in report(result, "tuning", "made-up filter")


def test_a_filter_that_always_fails_does_not_pass_and_still_sees_every_email():
    messages = [
        mail(n, "crash", label=label) for label in ("good", "spam") for n in range(3)
    ]
    result = score(messages, obey)
    assert (result.overall.good.errors, result.overall.spam.errors) == (3, 3)
    assert not result.meets_target
    text = report(result, "tuning", "made-up filter")
    assert "isn't valid, because the filter stopped with an error on 6 emails" in text
    assert "**pass**" not in text
    assert "**fail**" not in text


def test_one_error_on_spam_stops_a_pass():
    messages = [mail(9, "crash", label="spam"), *mails(200), *mails(2, 2, label="spam")]
    result = score(messages, obey)
    assert result.overall.good.filtered == 0
    assert result.overall.spam.filtered == 2  # scoring went on after the error
    assert not result.meets_target
    text = report(result, "tuning", "made-up filter")
    assert (
        "isn't valid, because the filter stopped with an error on 1 email. Spam" in text
    )
    assert "**pass**" not in text


def test_too_many_good_emails_filtered_is_a_fail_even_with_errors():
    messages = [*mails(200, 2), mail(0, "crash", label="spam")]
    result = score(messages, obey)
    assert not result.meets_target
    text = report(result, "tuning", "made-up filter")
    assert "**fail**" in text
    assert (
        "isn't valid, because the filter stopped with an error on 1 email. Spam" in text
    )


def test_a_filter_that_returns_no_decision_is_an_error():
    result = score([mail(1)], lambda raw: None)
    assert result.overall.good.errors == 1
    assert result.overall.good.filtered == 0


def test_an_unknown_label_is_refused():
    with pytest.raises(ValueError):
        score([mail(1, label="ham")], obey)


def test_a_failure_to_read_the_messages_is_not_a_filter_error():
    def broken():
        yield mail(1)
        raise OSError

    with pytest.raises(OSError):
        score(broken(), obey)


def scored_by(messages, at_most):
    seen = []

    def spy(raw):
        seen.append(raw)
        return obey(raw)

    return score(messages, spy, good_at_most=at_most, spam_at_most=at_most), seen


def test_a_sample_ignores_input_order():
    messages = mails(50, source="one") + mails(50, source="two", label="spam")
    _, first = scored_by(messages, 10)
    random.Random(1).shuffle(messages)
    _, second = scored_by(messages, 10)
    assert len(first) == 20
    assert set(first) == set(second)


def test_a_larger_sample_contains_the_smaller_one():
    messages = mails(50)
    assert set(scored_by(messages, 5)[1]) < set(scored_by(messages, 10)[1])


def test_a_sample_is_limited_per_source_and_label_and_says_so():
    messages = [
        *mails(30, source="one"),
        *mails(30, source="one", label="spam"),
        *mails(4, source="two", label="spam"),
    ]
    result, _ = scored_by(messages, 10)
    assert result.is_sample
    assert result.groups["one", "recent"].good.scored == 10
    assert result.groups["one", "recent"].spam.scored == 10
    assert result.groups["two", "recent"].spam.scored == 4
    text = report(result, "tuning", "made-up filter")
    assert "Scored: 10 of 30 good and 14 of 34 spam" in text
    assert "**This is a sample**" in text
    bottom = text.splitlines()[-1]
    assert bottom.startswith("| All |")
    assert bottom.count("(all sampled, unweighted)") == 2
    assert " to " not in bottom


def test_spam_can_be_sampled_while_all_good_mail_gives_a_verdict():
    spam = mails(30, 15, source="one", label="spam")
    for filtered, verdict in ((1, "**pass**"), (2, "**fail**")):
        messages = mails(200, filtered, source="one") + spam
        result = score(messages, obey, spam_at_most=10)
        assert (result.overall.good.scored, result.overall.spam.scored) == (200, 10)
        assert result.meets_target is (verdict == "**pass**")
        text = report(result, "tuning", "made-up filter")
        assert f"filtered: {verdict}. Spam caught: " in text
        assert "**This is a sample** of the spam" in text
        assert "**This is a sample** of the good mail" not in text
        good, spam_cell = text.splitlines()[-1].split(" | ")[2:4]
        assert " to " in good
        assert spam_cell.endswith("(all sampled, unweighted)")


@pytest.mark.parametrize("filtered", [0, 300])
def test_sampled_good_mail_gives_no_verdict_and_says_why(filtered):
    messages = mails(300, filtered, source="one")
    result = score(messages, obey, good_at_most=250)
    assert not result.meets_target
    assert not result.exceeds_target
    text = report(result, "tuning", "made-up filter")
    assert "**no result**, because only a sample of the good emails was scored" in text
    assert "**pass**" not in text
    assert "**fail**" not in text
    row = next(line for line in text.splitlines() if line.startswith("| one"))
    assert " of 250, " in row
    assert " to " in row


@pytest.mark.parametrize("limits", [{}, {"good_at_most": 5, "spam_at_most": 5}])
def test_two_messages_with_one_id_are_refused_without_showing_it(limits):
    messages = [Mail("SECRET-ID", b"one"), Mail("SECRET-ID", b"two", label="spam")]
    with pytest.raises(ValueError, match="same id") as caught:
        score(messages, obey, **limits)
    assert "SECRET" not in str(caught.value)


@pytest.mark.parametrize("verdict", ["filter", "keep", "SECRET-VERDICT", "", None])
def test_a_decision_without_a_real_verdict_is_an_error(verdict):
    result = score(mails(200), lambda raw: Decision(verdict, "SECRET-REASON"))
    assert result.overall.good.errors == 200
    assert result.errors == {"InvalidDecision": 200}
    assert not result.meets_target
    text = report(result, "tuning", "made-up filter")
    assert "SECRET" not in text
    assert "**pass**" not in text


def test_the_report_names_the_filter():
    assert report(Score(), "tuning", "lists").startswith("## Filter: lists\n")


def test_a_limit_that_leaves_nothing_out_is_not_a_sample():
    result, _ = scored_by(mails(5), 5)
    assert not result.is_sample
    assert "sample" not in report(result, "tuning", "made-up filter")


@pytest.mark.parametrize("at_most", [0, -1])
@pytest.mark.parametrize("name", ["good_at_most", "spam_at_most"])
def test_a_sample_needs_a_positive_limit(name, at_most):
    with pytest.raises(ValueError):
        score([mail(1)], obey, **{name: at_most})


def test_wilson_interval():
    assert wilson_interval(0, 0) is None
    assert wilson_interval(0, 10) == pytest.approx((0, 0.27753), abs=1e-5)
    assert wilson_interval(5, 10) == pytest.approx((0.23659, 0.76341), abs=1e-5)
    assert wilson_interval(10, 10) == pytest.approx((0.72247, 1), abs=1e-5)


def test_the_report_of_a_full_score():
    messages = mails(200, 1, source="one") + mails(4, 3, source="one", label="spam")
    text = report(score(messages, obey), "tuning", "made-up filter")
    assert "Split: tuning" in text
    assert "Scored: 200 good and 4 spam" in text
    assert "1 of 200, 0.50% (0.09% to 2.78%)" in text
    assert "3 of 4, 75.00%" in text
    assert "sample" not in text


@pytest.mark.parametrize("at_most", [None, 2])
def test_nothing_from_an_email_reaches_the_report(at_most):
    verdicts = ["keep", "filter", "unsure", "crash"]
    messages = [
        Mail(
            f"SECRET-ID-{n}",
            f"From: ana@example.com\nSubject: SECRET-SUBJECT\n\n{verdict}".encode(),
        )
        for n, verdict in enumerate(verdicts)
    ]
    text = report(
        score(messages, obey, good_at_most=at_most, spam_at_most=at_most),
        "tuning",
        "made-up filter",
    )
    assert "SECRET" not in text
    assert "@" not in text


def test_the_verdict_line_shows_a_filter_that_is_unsure_or_catches_nothing():
    messages = [
        *[mail(n, "unsure" if n < 150 else "keep") for n in range(200)],
        *[mail(n, "unsure", label="spam") for n in range(4)],
    ]
    text = report(score(messages, obey), "tuning", "made-up filter")
    line = next(line for line in text.splitlines() if line.startswith("Target"))
    assert line.endswith(
        "**pass**. Spam caught: 0.00%. Unsure: 75.00% of good and 100.00% of spam"
    )
    text = report(score(messages, obey, spam_at_most=2), "tuning", "made-up filter")
    assert "Spam caught: 0.00% (sampled, unweighted). Unsure: 75.00% of good" in text
    assert "Spam caught: -. Unsure: - of good" in report(Score(), "tuning", "none")


def test_a_kind_of_decision_that_changes_its_answer_is_an_error():
    class Changing(Decision):
        @property
        def leaves_inbox(self):
            return -100

    result = score(mails(3), lambda raw: Changing(Verdict.FILTER, ""))
    assert result.overall.good.filtered == 0
    assert result.errors == {"InvalidDecision": 3}


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("ModelDown", "ModelDown"),
        ("A" * 50, "A" * 50),
        ("A" * 51, "other"),
        ("Dear ana@example.com", "other"),
        ("two\nlines", "other"),
        ("Zo\u00eb", "other"),
        ("", "other"),
    ],
)
def test_an_odd_error_name_is_not_shown(name, shown):
    def fail(raw):
        raise type(name, (Exception,), {})

    assert score([mail(1)], fail).errors == {shown: 1}


def test_a_made_up_member_of_verdict_is_an_error():
    fake = str.__new__(Verdict, "filter")
    assert isinstance(fake, Verdict)
    result = score(mails(3), lambda raw: Decision(fake, ""))
    assert result.errors == {"InvalidDecision": 3}


def test_filtered_mail_is_counted_with_the_rule_that_the_app_uses(monkeypatch):
    monkeypatch.setattr(Decision, "leaves_inbox", True)
    assert score(mails(3), obey).overall.good.filtered == 3
