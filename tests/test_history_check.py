"""Made-up history only. How Gmail really writes it is what the script finds out."""

import re

import pytest
from test_sender_check import C as CANARY
from test_sender_check import mailbox  # noqa: F401

from inbox_guard import history_check
from inbox_guard.history_check import Answer, History
from scripts import check_sender_header as script

ROOT = "/gmail/v1/users/me/"
LIST, HISTORY = ROOT + "messages", ROOT + "history"


def message(name, labels=None):
    data = {"id": f"{CANARY}{name}", "threadId": CANARY}
    return data if labels is None else data | {"labelIds": labels}


def added(name, labels=("INBOX", CANARY)):
    labels = labels if labels is None else list(labels)
    return {"messagesAdded": [{"message": message(name, labels)}]}


def put(name, *labels):
    return {"labelsAdded": [{"message": message(name), "labelIds": list(labels)}]}


def removed(name, *labels):
    return {"labelsRemoved": [{"message": message(name), "labelIds": list(labels)}]}


def ordinary(count, *more):
    """Records of new mail, each with the entries that `more` makes for it."""
    return [r for n in range(count) for r in (added(n), *(m(n) for m in more))]


@pytest.fixture
def check(mailbox, capsys):  # noqa: F811
    google = mailbox()

    def run(*records, answers=None, starts=("70", "50", "60")):
        items = [{"id": f"m{n}"} for n in range(len(starts))]
        google.answers[LIST] = [(200, {"messages": items})]
        for n, start in enumerate(starts):
            data = {"id": f"m{n}", "historyId": start, "snippet": CANARY}
            google.answers[f"{LIST}/m{n}"] = [(200, data)]
        page = {"history": list(records), "historyId": "900"}
        google.answers[HISTORY] = answers or [(200, page)]
        code = script.main(["--history"])
        output = capsys.readouterr().out
        assert CANARY not in output
        return code, output

    run.google = google
    return run


def numbers(output, label):
    [line] = [x for x in output.splitlines() if x.endswith(f"  {label}")]
    return [int(number) for number in line.split()[:2]]


def answer(output):
    [found] = [a for a in Answer if a in output]
    assert output.endswith(f"\n{found}\n\n{script.SHARING}\n")
    return found


def test_ordinary_mail_without_entries_fits(check):
    code, output = check(*ordinary(12))
    assert code == 0
    assert answer(output) is Answer.FITS
    for label in (History.ADDED, History.IN_INBOX, History.JUDGED, History.RECORDS):
        assert numbers(output, label) == [12, 12]


@pytest.mark.parametrize("label", [History.SAME, History.LATER])
def test_an_entry_for_every_delivery_means_that_mail_would_be_dropped(check, label):
    records = ordinary(12, lambda n: put(n, "INBOX"))
    if label is History.SAME:
        records = [added(n) | put(n, "INBOX") for n in range(12)]
    output = check(*records)[1]
    assert numbers(output, label) == [12, 12]
    assert numbers(output, History.UNEXPLAINED) == [12, 12]
    assert answer(output) is Answer.DROPS


def test_mail_that_only_gets_the_inbox_afterwards_would_be_dropped_too(check):
    records = [r for n in range(12) for r in (added(n, ["UNREAD"]), put(n, "INBOX"))]
    output = check(*records)[1]
    assert numbers(output, History.NOT_IN_INBOX) == [12, 12]
    assert answer(output) is Answer.DROPS


def test_a_few_entries_in_the_same_record_are_enough(check):
    same = [added(f"s{n}") | put(f"s{n}", "INBOX") for n in range(3)]
    assert answer(check(*ordinary(40), *same)[1]) is Answer.DROPS
    assert answer(check(*ordinary(40), *same[:2])[1]) is Answer.UNCLEAR


def test_rescued_mail_is_told_apart(check):
    rescued = [
        added("a", ["SPAM"]),
        removed("a", "SPAM") | put("a", "INBOX"),
        added("b"),  # with today's labels
        put("b", "INBOX"),
        removed("b", "TRASH"),
        added("c"),
        removed("c", "INBOX"),
        put("c", "INBOX"),
    ]
    output = check(*ordinary(12), *rescued)[1]
    assert numbers(output, History.LATER) == [3, 3]
    assert numbers(output, History.EXPLAINED) == [3, 3]
    assert numbers(output, History.JUDGED) == [12, 12]
    assert answer(output) is Answer.FITS


def test_archiving_new_mail_does_not_explain_an_entry(check):
    records = ordinary(12, lambda n: put(n, "INBOX"), lambda n: removed(n, "INBOX"))
    output = check(*records)[1]
    assert numbers(output, History.EXPLAINED) == [0, 0]
    assert answer(output) is Answer.DROPS


def test_an_entry_without_labels_counts_as_the_client_counts_it(check):
    entry = {"labelsAdded": [{"message": message("a")}]}
    output = check(*ordinary(12), added("a"), entry)[1]
    assert numbers(output, History.UNNAMED) == [1, 1]
    assert numbers(output, History.UNEXPLAINED) == [1, 1]


def test_a_few_unexplained_entries_give_no_answer(check):
    output = check(*ordinary(12), added("a"), put("a", "INBOX"))[1]
    assert numbers(output, History.UNEXPLAINED) == [1, 1]
    assert answer(output) is Answer.UNCLEAR


def test_other_entries(check):
    records = [
        *ordinary(9),
        added("a", None),
        added("b", ["SENT"]),
        put("a", "STARRED", CANARY),
        put("old", "INBOX"),
        put("old", "INBOX"),
        put("c", "INBOX"),
        added("c"),
    ]
    output = check(*records)[1]
    for label, count in (
        (History.ADDED, 12),
        (History.NO_LABELS, 1),
        (History.NOT_IN_INBOX, 1),
        (History.EARLIER, 1),
        (History.LATER, 0),
        (History.MOVED, 1),
    ):
        assert numbers(output, label) == [count, count]


@pytest.mark.parametrize("records", [[], ordinary(9), [added(1, ["SENT"])] * 20])
def test_too_little_mail(check, records):
    assert answer(check(*records)[1]) is Answer.UNCLEAR


def test_much_mail_without_the_inbox_gives_no_answer(check):
    others = [added(f"x{n}", ["UNREAD"]) for n in range(13)]
    assert answer(check(*ordinary(12), *others)[1]) is Answer.UNCLEAR


def test_it_asks_once_for_everything_and_once_as_the_client_does(check):
    check(*ordinary(1))
    everything, asked = check.google.queries(HISTORY)
    assert everything == {
        "startHistoryId": ["50"],
        "historyTypes": ["messageAdded", "labelAdded", "labelRemoved"],
        "maxResults": ["500"],
    }
    assert asked == {
        "startHistoryId": ["50"],
        "historyTypes": ["messageAdded", "labelAdded"],
        "labelId": ["INBOX"],
        "maxResults": ["500"],
    }


def test_the_answer_goes_by_what_the_client_sees(check):
    full = {"history": ordinary(12, lambda n: put(n, "INBOX"))}
    answers = [(200, full), (200, {"history": ordinary(12)})]
    output = check(answers=answers)[1]
    assert numbers(output, History.UNEXPLAINED) == [12, 0]
    assert answer(output) is Answer.FITS


def test_a_history_that_is_too_old(check):
    page = (200, {"history": ordinary(12)})
    output = check(answers=[(404, {}), page])[1]
    assert numbers(output, History.TOO_OLD) == [1, 1]
    assert answer(output) is Answer.FITS
    starts = [q["startHistoryId"] for q in check.google.queries(HISTORY)]
    assert starts == [["50"], ["60"], ["60"]]
    output = check(answers=[(404, {})])[1]
    assert numbers(output, History.TOO_OLD) == [3, 3]
    assert answer(output) is Answer.UNCLEAR


def test_pages_and_their_limit(check, monkeypatch):
    def page(n, **more):
        return 200, {"history": [added(n)]} | more

    monkeypatch.setattr(history_check, "MAX_PAGES", 2)
    first, last = page(1, nextPageToken="p1"), page(2)
    output = check(answers=[first, last, first, page(2, nextPageToken="p2")])[1]
    assert numbers(output, History.ADDED) == [2, 2]
    assert numbers(output, History.CUT_OFF) == [0, 1]
    assert check.google.queries(HISTORY)[1]["pageToken"] == ["p1"]
    many = (200, {"history": ordinary(12)})
    cut = (200, {"history": ordinary(12), "nextPageToken": "p1"})
    more = (200, {"nextPageToken": "p2"})
    assert answer(check(answers=[cut, more, many])[1]) is Answer.UNCLEAR


def test_an_empty_mailbox(check):
    assert answer(check(starts=())[1]) is Answer.UNCLEAR
    assert check.google.queries(HISTORY) == []


@pytest.mark.parametrize(
    "page",
    [
        {"history": CANARY},
        {"history": [CANARY]},
        {"history": [{"messagesAdded": [{}]}]},
        {"history": [{"messagesAdded": [{"message": CANARY}]}]},
        {"history": [{"messagesAdded": [{"message": {"id": 1}}]}]},
        {"history": [{"labelsAdded": [{"labelIds": CANARY}]}]},
        {"history": [{"labelsRemoved": [{"labelIds": [1]}]}]},
        {"nextPageToken": 1},
    ],
)
def test_an_odd_reply_is_refused_without_showing_it(check, page):
    code, output = check(answers=[(200, page)])
    assert code == 1
    assert output.endswith("\nFailed: Google's reply can't be read\n")


@pytest.mark.parametrize("start", [None, CANARY, 7, "1" * 21])
def test_an_odd_history_id_is_refused(check, start):
    assert check(starts=(start,))[0] == 1


def test_only_the_numbers_and_the_answer_depend_on_the_mailbox(check):
    def shape(output):
        fixed = re.sub(r"(?m)^ *\d+ +\d+  ", "", output)
        return fixed.replace(answer(output), "")

    odd = [added(CANARY, [CANARY]), put(CANARY, CANARY), {CANARY: CANARY}]
    hostile = check(*odd, *ordinary(20))[1]
    assert shape(hostile) == shape(check()[1])


def test_the_representation_of_a_window_holds_no_id():
    window = history_check._Window()
    history_check._add_record(window, added(1) | put(1, "INBOX"))
    assert CANARY not in repr(window)


def test_history_and_test_do_not_go_together():
    with pytest.raises(SystemExit):
        script.main(["--history", "--test", "1"])
