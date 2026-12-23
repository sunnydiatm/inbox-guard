import pytest

from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS, first_sure
from inbox_guard.lists import Lists, check_lists

ANA, EVE = "ana@example.com", "eve@example.net"
PASS = "Authentication-Results: mx.google.com; dmarc=pass header.from=example.com"
FAIL = PASS.replace("=pass", "=fail")

BLOCK = Decision(Verdict.FILTER, "on your block list")
KEEP = Decision(Verdict.KEEP, "on your keep list")
WRITTEN = Decision(Verdict.KEEP, "from someone you have written to")


def mail(*headers):
    return "\n".join([*headers, "Subject: Hello", "", "Text"]).encode()


@pytest.mark.parametrize("check", [(PASS,), (FAIL,), ()])
@pytest.mark.parametrize(
    "senders",
    [
        [f"From: {ANA}"],
        ["From: ANA@EXAMPLE.COM"],
        [f"From: {EVE}, {ANA}"],
        [f"From: {ANA}", f"From: {EVE}"],
        [f"From: {EVE}", f"From: {ANA}"],
    ],
)
def test_a_blocked_sender_is_filtered_whatever_else_is_true(senders, check):
    both = {ANA, EVE}
    lists = Lists(blocked={ANA}, kept=both, written_to=both)
    assert check_lists(lists, mail(*check, *senders)) == BLOCK


@pytest.mark.parametrize(
    ("lists", "expected"),
    [
        (Lists(kept={ANA}), KEEP),
        (Lists(written_to={ANA}), WRITTEN),
        (Lists(kept={" Ana@Example.com "}), KEEP),
        (Lists(blocked={EVE}, kept={ANA}, written_to={ANA}), KEEP),
        (Lists(kept={EVE}, written_to={EVE}), None),
        (Lists(), None),
    ],
)
def test_a_proven_sender_is_looked_up(lists, expected):
    assert check_lists(lists, mail(PASS, f"From: {ANA}")) == expected


@pytest.mark.parametrize(
    "headers",
    [
        [f"From: {ANA}"],
        [FAIL, f"From: {ANA}"],
        [FAIL, PASS, f"From: {ANA}"],
        [PASS.replace("mx.google.com", "mx.google.com.example.net"), f"From: {ANA}"],
        [FAIL.replace("dmarc", "arc=none (dmarc=pass); dmarc"), f"From: {ANA}"],
        [PASS.replace("example.com", "example.net"), f"From: {ANA}"],
        [PASS, f"From: {ANA}", f"From: {EVE}"],
        [PASS, f"From: {EVE}", f"From: {ANA}"],
        [PASS, f"From: {ANA}, {EVE}"],
        [PASS, f'From: "{ANA}" <{EVE}>'],
        [PASS, f"From: {ANA} <{EVE}>"],
        [PASS, f'From: "{ANA}" <eve@example.com>'],
        [PASS],
    ],
)
def test_a_forged_trusted_sender_gets_no_special_treatment(headers):
    lists = Lists(kept={ANA}, written_to={ANA})
    assert check_lists(lists, mail(*headers)) is None


def test_a_similar_address_is_not_on_the_list():
    lists = Lists(blocked={"a.na@example.com", "ana+x@example.com"}, kept={EVE})
    assert check_lists(lists, mail(PASS, f"From: {ANA}")) is None


@pytest.mark.parametrize("entry", ["example.com", "", "Ana <ana@example.com>"])
def test_an_entry_that_could_never_match_is_refused_without_quoting_it(entry):
    with pytest.raises(ValueError) as error:
        Lists(blocked=[entry])
    assert str(error.value) == "a list has an entry that isn't an email address"


def test_one_address_is_not_a_list():
    with pytest.raises(TypeError):
        Lists(kept=ANA)


def test_the_repr_holds_no_address():
    assert ANA not in repr(Lists(blocked={ANA}, kept={ANA}, written_to={ANA}))


# Running steps in order


def step(answer, calls):
    return lambda raw: calls.append(answer) or answer


def test_the_first_sure_step_wins_and_later_ones_do_not_run():
    unsure = Decision(Verdict.UNSURE, "the model can't tell")
    for sure in (BLOCK, KEEP):
        calls = []
        steps = [step(answer, calls) for answer in (None, unsure, sure, WRITTEN)]
        assert first_sure(*steps)(b"") is sure
        assert calls == [None, unsure, sure]


@pytest.mark.parametrize("answers", [[], [None], [Decision(Verdict.UNSURE, "x")]])
def test_an_email_stays_as_unsure_if_no_step_is_sure(answers):
    decision = first_sure(*(step(answer, []) for answer in answers))(b"")
    assert decision == Decision(Verdict.UNSURE, "no step was sure")
    assert not decision.leaves_inbox


def test_an_error_in_a_step_is_not_hidden():
    def broken(raw):
        raise OSError

    with pytest.raises(OSError):
        first_sure(broken, step(KEEP, []))(b"")


def test_the_registered_filter_has_empty_lists():
    decision = FILTERS["lists"](mail(PASS, f"From: {ANA}"))
    assert decision.verdict is Verdict.UNSURE
