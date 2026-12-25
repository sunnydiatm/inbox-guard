"""Made-up history only. How Gmail really writes it is what the script finds out."""

import re
import time

import pytest
from test_sender_check import C as CANARY
from test_sender_check import mailbox  # noqa: F401

from inbox_guard import history_check, sender_check
from inbox_guard.history_check import Answer, Client, History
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


def page(*records, **more):
    return 200, {"history": list(records), "historyId": "900"} | more


@pytest.fixture
def check(mailbox, capsys):  # noqa: F811
    google = mailbox()

    def run(*records, answers=None, starts=("70", "50", "60")):
        items = [{"id": f"m{n}"} for n in range(len(starts))]
        google.answers[LIST] = [(200, {"messages": items})]
        for n, start in enumerate(starts):
            data = {"id": f"m{n}", "historyId": start, "snippet": CANARY}
            google.answers[f"{LIST}/m{n}"] = [(200, data)]
        google.answers[HISTORY] = answers or [page(*records)]
        code = script.main(["--history"])
        output = capsys.readouterr().out
        assert CANARY not in output
        return code, output

    run.google = google
    return run


def numbers(output, label):
    [line] = [x for x in output.splitlines() if x.endswith(f"  {label}")]
    return [int(number) for number in line.split()[:2]]


def client(output):
    """What the client does with the messages, without the zeros."""
    found = {}
    for label in Client:
        [line] = [x for x in output.splitlines() if x.endswith(f"  {label}")]
        found[label] = int(line.split()[0])
    return {label: number for label, number in found.items() if number}


def answer(output):
    [found] = [a for a in Answer if a in output]
    assert output.endswith(f"\n{found}\n\n{script.SHARING}\n")
    return found


def test_ordinary_mail_without_entries_fits(check):
    code, output = check(*ordinary(12))
    assert code == 0
    assert answer(output) is Answer.FITS
    for label in (History.ADDED, History.IN_INBOX, History.RECORDS):
        assert numbers(output, label) == [12, 12]
    assert client(output) == {Client.LISTED: 12}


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
    assert client(output) == {Client.LISTED: 12, Client.EXCUSED: 3}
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


# In the tests with two pages, the client gets the first and the second is everything.


@pytest.mark.parametrize("labels", [["INBOX"], ["UNREAD"]])
@pytest.mark.parametrize(
    ("count", "expected"), [(8, Answer.UNCLEAR), (40, Answer.DROPS)]
)
def test_mail_that_the_client_only_sees_being_moved(check, labels, count, expected):
    names = [f"x{n}" for n in range(count)]
    late = [r for x in names for r in (added(x, labels), put(x, "INBOX"))]
    moves = [put(x, "INBOX") for x in names]
    usual = ordinary(12)
    output = check(answers=[page(*usual, *moves), page(*usual, *late)])[1]
    assert client(output) == {Client.LISTED: 12, Client.MISSED: count}
    assert answer(output) is expected


def test_mail_that_gmail_leaves_out_for_the_client_is_missed(check):
    output = check(answers=[page(*ordinary(12)), page(*ordinary(100))])[1]
    assert client(output) == {Client.LISTED: 12, Client.MISSED: 88}
    assert answer(output) is Answer.DROPS
    output = check(answers=[page(*ordinary(12)), page(*ordinary(13))])[1]
    assert answer(output) is Answer.UNCLEAR


def test_mail_that_the_client_gets_without_the_inbox_label_is_not_ignored(check):
    without = [added(f"x{n}", ["UNREAD"]) for n in range(12)]
    output = check(*ordinary(12), *without)[1]
    assert client(output) == {Client.LISTED: 12, Client.MAYBE: 12}
    assert answer(output) is Answer.UNCLEAR
    # If the whole history has the label, it is clear.
    within = [added(f"x{n}") for n in range(12)]
    usual = ordinary(12)
    output = check(answers=[page(*usual, *without), page(*usual, *within)])[1]
    assert client(output) == {Client.LISTED: 12, Client.MISSED: 12}
    assert answer(output) is Answer.DROPS


def test_mail_without_labels_that_the_client_does_not_get(check):
    full = page(*ordinary(12), added("x", None))
    output = check(answers=[page(*ordinary(12)), full])[1]
    assert client(output) == {Client.LISTED: 12, Client.MAYBE: 1}
    assert answer(output) is Answer.UNCLEAR


@pytest.mark.parametrize(
    "reason",
    [
        removed("x", "INBOX"),
        put("x", "TRASH"),
        put("x", "SPAM"),
        {"messagesDeleted": [{"message": message("x")}]},
    ],
)
def test_a_known_reason_is_no_alarm(check, reason):
    full = page(*ordinary(12), added("x"), reason)
    output = check(answers=[page(*ordinary(12)), full])[1]
    assert client(output) == {Client.LISTED: 12, Client.EXCUSED: 1}
    assert answer(output) is Answer.FITS


def test_mail_that_arrives_between_the_readings_is_no_alarm(check):
    new = [added(f"x{n}") | {"id": "901"} for n in range(11)]
    old = added("y") | {"id": "900"}
    usual = ordinary(12)
    output = check(answers=[page(*usual), page(*usual, *new)])[1]
    assert client(output) == {Client.LISTED: 12, Client.LATE: 11}
    assert answer(output) is Answer.FITS
    output = check(answers=[page(*usual), page(*usual, old)])[1]
    assert client(output) == {Client.LISTED: 12, Client.MISSED: 1}


@pytest.mark.parametrize("label", ["SPAM", "TRASH"])
def test_an_entry_in_the_record_of_the_delivery_is_never_explained(check, label):
    names = [f"x{n}" for n in range(3)]
    own = [added(x) | put(x, "INBOX") for x in names]
    later = [removed(x, label) for x in names]
    output = check(*ordinary(12), *own, *later)[1]
    assert numbers(output, History.UNEXPLAINED) == [3, 3]
    assert answer(output) is Answer.DROPS


def test_a_later_rescue_does_not_explain_an_older_entry(check):
    records = [
        *(added("x"), put("x", "INBOX")),
        put("x", "SPAM") | removed("x", "INBOX"),
        removed("x", "SPAM") | put("x", "INBOX"),
    ]
    output = check(*ordinary(12), *records)[1]
    assert client(output) == {Client.LISTED: 12, Client.MISSED: 1}


def test_rescued_mail_that_the_client_lists_does_not_fit(check):
    rescue = removed("x", "SPAM")
    asked = page(*ordinary(12), added("x"))
    output = check(answers=[asked, page(*ordinary(12), added("x"), rescue)])[1]
    assert client(output) == {Client.LISTED: 12, Client.RESCUED: 1}
    assert answer(output) is Answer.UNCLEAR
    later = page(*ordinary(12), added("x"), rescue | {"id": "901"})
    assert answer(check(answers=[asked, later])[1]) is Answer.FITS


def test_sent_mail_drafts_and_spam_are_not_missed(check):
    sent = [added(f"x{n}", ["SENT", "INBOX"]) for n in range(30)]
    replies = [added(f"y{n}", ["SENT"]) for n in range(30)]
    others = [added(f"{x}{n}", [x]) for x in ("DRAFT", "SPAM") for n in range(30)]
    full = page(*ordinary(12), *sent, *replies, *others)
    output = check(answers=[page(*ordinary(12)), full])[1]
    assert client(output) == {Client.LISTED: 12, Client.SENT: 60}
    assert answer(output) is Answer.FITS


@pytest.mark.parametrize(
    "records",
    [
        lambda x: [added(x, ["UNREAD"])],  # noted without the inbox
        lambda x: [put(x, "INBOX")],  # only an entry, and no delivery
        lambda x: [added(x) | {"id": "901"}],  # late
        lambda x: [added(x), removed(x, "INBOX")],  # archived
    ],
)
def test_usual_things_prevent_a_good_answer_only_if_there_are_many(check, records):
    for count, expected in ((11, Answer.FITS), (12, Answer.UNCLEAR)):
        more = [r for n in range(count) for r in records(f"x{n}")]
        full = page(*ordinary(12), *more)
        output = check(answers=[page(*ordinary(12)), full])[1]
        assert answer(output) is expected


def test_a_rescue_does_not_explain_an_entry_from_before_the_trash(check):
    records = [added("x"), put("x", "INBOX"), put("x", "TRASH"), removed("x", "TRASH")]
    output = check(*ordinary(12), *records)[1]
    assert client(output) == {Client.LISTED: 12, Client.MISSED: 1}


def test_there_is_one_time_limit_for_the_whole_run(check, monkeypatch):
    monkeypatch.setattr(history_check, "MAX_SECONDS", 0.5)
    check.google.drip = True  # each reply goes on for ever
    started = time.monotonic()
    code, output = check()
    assert code == 1
    assert output.endswith("\nFailed: Google can't be reached, or took too long\n")
    assert time.monotonic() - started < 5


def test_slow_answers_that_the_history_is_too_old_share_that_limit(check, monkeypatch):
    limits = []

    def slow(path, query, token, *rest, seconds):
        limits.append(seconds)
        return real(path, query, token, *rest, seconds=seconds)

    real = sender_check.get_gmail
    monkeypatch.setattr(sender_check, "get_gmail", slow)
    monkeypatch.setattr(history_check, "MAX_SECONDS", 30)
    check(answers=[page(), (404, {})])
    assert len(limits) == 5  # the list, three messages and the whole history
    assert limits == sorted(limits, reverse=True)
    assert limits[0] <= 30


def test_it_asks_as_the_client_does_and_then_for_everything(check):
    check(*ordinary(1))
    asked, everything = check.google.queries(HISTORY)
    assert everything == {
        "startHistoryId": ["50"],
        "historyTypes": [
            "messageAdded",
            "labelAdded",
            "labelRemoved",
            "messageDeleted",
        ],
        "maxResults": ["500"],
    }
    assert asked == {
        "startHistoryId": ["50"],
        "historyTypes": ["messageAdded", "labelAdded"],
        "labelId": ["INBOX"],
        "maxResults": ["500"],
    }


def test_entries_that_the_client_does_not_get_do_no_harm(check):
    full = page(*ordinary(12, lambda n: put(n, "INBOX")))
    output = check(answers=[page(*ordinary(12)), full])[1]
    assert numbers(output, History.UNEXPLAINED) == [12, 0]
    assert client(output) == {Client.LISTED: 12}
    assert answer(output) is Answer.FITS


def test_a_history_that_is_too_old(check):
    output = check(answers=[(404, {}), page(*ordinary(12))])[1]
    assert numbers(output, History.TOO_OLD) == [1, 1]
    assert answer(output) is Answer.FITS
    starts = [q["startHistoryId"] for q in check.google.queries(HISTORY)]
    assert starts == [["50"], ["60"], ["60"]]
    output = check(answers=[(404, {})])[1]
    assert numbers(output, History.TOO_OLD) == [3, 3]
    assert answer(output) is Answer.UNCLEAR


def test_pages_and_their_limit(check, monkeypatch):
    monkeypatch.setattr(history_check, "MAX_PAGES", 2)
    first, last = page(added(1), nextPageToken="p1"), page(added(2))
    more = page(added(2), nextPageToken="p2")
    output = check(answers=[first, more, first, last])[1]
    assert numbers(output, History.ADDED) == [2, 2]
    assert numbers(output, History.CUT_OFF) == [0, 1]
    assert check.google.queries(HISTORY)[1]["pageToken"] == ["p1"]
    many, cut = page(*ordinary(12)), page(*ordinary(12), nextPageToken="p1")
    assert answer(check(answers=[many, cut, more])[1]) is Answer.UNCLEAR
    assert answer(check(answers=[cut, more, many])[1]) is Answer.UNCLEAR


def test_an_empty_mailbox(check):
    assert answer(check(starts=())[1]) is Answer.UNCLEAR
    assert check.google.queries(HISTORY) == []


@pytest.mark.parametrize(
    "odd",
    [
        {"history": [{"id": CANARY}]},
        {"history": [{"messagesDeleted": [{"message": {"id": [CANARY]}}]}]},
        {"history": [{"labelsAdded": {CANARY: CANARY}}]},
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
def test_an_odd_reply_is_refused_without_showing_it(check, odd):
    # Once for the client, and once for the whole history.
    code, output = check(answers=[page(**odd)])
    assert code == 1
    assert output.endswith("\nFailed: Google's reply can't be read\n")
    code, output = check(answers=[page(), page(**odd)])
    assert code == 1
    assert output.endswith("\nFailed: Google's reply can't be read\n")


@pytest.mark.parametrize(
    "odd", [{"historyId": CANARY}, {"nextPageToken": f"{CANARY}\ud800"}]
)
def test_an_odd_page_shows_nothing(check, odd):
    for answers in ([page(**odd)], [page(), page(**odd)]):
        check(answers=answers)  # which looks for the word in the output


@pytest.mark.parametrize("start", [None, CANARY, 7, "1" * 21])
def test_an_odd_history_id_is_refused(check, start):
    assert check(starts=(start,))[0] == 1


def test_only_the_numbers_and_the_answer_depend_on_the_mailbox(check):
    def shape(output):
        fixed = re.sub(r"(?m)^ *\d+( +\d+)?  ", "", output)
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
