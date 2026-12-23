import pytest

from inbox_guard.decision import Decision, Verdict


def test_a_filtered_email_leaves_the_inbox():
    assert Decision(Verdict.FILTER, "on the block list").leaves_inbox


@pytest.mark.parametrize("verdict", [Verdict.KEEP, Verdict.UNSURE])
def test_any_other_email_stays(verdict):
    assert not Decision(verdict, "a reason").leaves_inbox


def test_text_that_only_looks_like_a_verdict_does_not_move_an_email():
    assert not Decision("filter", "unchecked text from a model").leaves_inbox
