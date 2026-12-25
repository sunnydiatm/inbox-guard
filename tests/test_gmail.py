import base64
import inspect
import time

import pytest
from fake_google import error
from test_google_http import fails
from test_google_sign_in import ACCESS, CLIENT, REFRESH, granted, write

from inbox_guard import gmail, google_sign_in
from inbox_guard.gmail import Gmail, Listing, Message, MessageGone
from inbox_guard.google_http import GoogleError, Problem
from inbox_guard.google_sign_in import Scope

ROOT = "/gmail/v1/users/me/"
LIST, HISTORY = ROOT + "messages", ROOT + "history"
RAW = b"From: Bob <b@example.com>\r\nSubject: SECRET\n\r\r\n\x00\xff\xfe SECRET >?\r\n"


def ids(*names, **more):
    items = [{"id": name, "threadId": "SECRET"} for name in names]
    return 200, {"messages": items} | more


def added(*names, labels=("INBOX", "UNREAD"), **more):
    messages = [{"id": name, "threadId": "SECRET"} for name in names]
    for message in messages if labels is not None else ():
        message["labelIds"] = list(labels)
    records = [{"id": "1", "messagesAdded": [{"message": m}]} for m in messages]
    return 200, {"history": records, "historyId": "900"} | more


def full(raw=RAW, message_id="a1", **changes):
    text = base64.urlsafe_b64encode(raw).decode() if isinstance(raw, bytes) else raw
    data = {
        "id": message_id,
        "raw": text,
        "labelIds": ["INBOX", "UNREAD"],
        "historyId": "77",
        "snippet": "SECRET",
    }
    return 200, {name: v for name, v in (data | changes).items() if v is not None}


@pytest.fixture
def mailbox(google):
    write("client_secret.json", CLIENT)
    write("token.json", {"scope": Scope.MESSAGES.value, "refresh_token": REFRESH})
    google.answers["/token"] = [(200, granted(refresh_token=None))]
    return google


def listed(box):
    """What a listing by time gives, without looking for a new history id."""
    box._recent_history_id = lambda _end: ""
    return box.inbox_ids("-1000").ids


# Listing by time


def test_the_inbox_is_read_in_pages(mailbox):
    mailbox.answers[LIST] = [
        ids("a1", "a2", nextPageToken="p/2 +&".replace(" ", "")),
        ids("a2", "a3"),
    ]
    assert listed(Gmail()) == ["a1", "a2", "a3"]
    assert mailbox.queries(LIST) == [
        {"labelIds": ["INBOX"], "q": ["after:1000"], "maxResults": ["500"]} | page
        for page in ({}, {"pageToken": ["p/2+&"]})
    ]


def test_an_empty_inbox(mailbox):
    mailbox.answers[LIST] = [(200, {"resultSizeEstimate": 0})]
    assert listed(Gmail()) == []


def test_pages_that_never_end(mailbox, monkeypatch):
    mailbox.answers[LIST] = [ids("a1", nextPageToken="same")]
    fails(Problem.UNREADABLE, listed, Gmail())
    monkeypatch.setattr(gmail, "MAX_PAGES", 3)
    mailbox.answers[LIST] = [ids("a1", nextPageToken=f"p{n}") for n in range(5)]
    fails(Problem.TOO_LONG, listed, Gmail())


@pytest.mark.parametrize(
    "data",
    [
        {"messages": {}},
        {"messages": None},
        {"messages": ["a1"]},
        {"messages": [{}]},
        {"messages": [{"id": 1}]},
        {"messages": [{"id": "../labels"}]},
        {"messages": [{"id": "a1\n"}]},
        {"messages": [], "nextPageToken": 7},
        {"messages": [], "nextPageToken": "a b"},
        {"messages": [], "nextPageToken": ""},
    ],
)
def test_an_odd_list_is_refused(mailbox, data):
    mailbox.answers[LIST] = [(200, data)]
    fails(Problem.UNREADABLE, listed, Gmail())


# New mail

NOW = 1_800_000_000


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(gmail.time, "time", lambda: NOW + 0.9)


def test_the_first_start_lists_nothing(mailbox, clock):
    mailbox.answers[LIST] = [ids("a1", "a2")]
    mailbox.answers[LIST + "/a1"] = [full(raw=None)]
    assert Gmail().inbox_ids(None) == Listing([], f"77-{NOW}", False)
    assert mailbox.paths() == ["/token", LIST, LIST + "/a1", LIST]
    newest = {"maxResults": ["1"], "includeSpamTrash": ["true"]}
    assert mailbox.queries(LIST) == [newest] * 2
    assert mailbox.queries(LIST + "/a1") == [{"format": ["minimal"]}]


def test_new_mail_since_the_cursor(mailbox, clock):
    pages = [added("b1", "b2", nextPageToken="p2"), added("b1", "b3", historyId="901")]
    mailbox.answers[HISTORY] = pages
    listing = Gmail().inbox_ids("800-1000")
    # The first page's history id, as mail can arrive while the second is read.
    assert listing == Listing(["b1", "b2", "b3"], f"900-{NOW - 3600}", False)
    first, second = mailbox.queries(HISTORY)
    assert first == {
        "startHistoryId": ["800"],
        "historyTypes": ["messageAdded", "labelAdded"],
        "labelId": ["INBOX"],
        "maxResults": ["500"],
    }
    assert second == first | {"pageToken": ["p2"]}


def test_nothing_new(mailbox, clock):
    mailbox.answers[HISTORY] = [(200, {"historyId": "801"})]
    assert Gmail().inbox_ids(f"800-{NOW - 60}") == Listing([], f"801-{NOW - 60}", False)


def history(*records, **more):
    return 200, {"history": [{"id": "1"} | r for r in records], "historyId": "9"} | more


def delivered(name, labels=("INBOX",)):
    message = {"id": name} | ({} if labels is None else {"labelIds": list(labels)})
    return {"messagesAdded": [{"message": message}], "messages": [{"id": name}]}


def labelled(name, *labels):
    return {"labelsAdded": [{"message": {"id": name}, "labelIds": list(labels)}]}


@pytest.mark.parametrize("labels", [["INBOX"], ["INBOX", "UNREAD"], None])
@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("pages", [1, 2])
def test_mail_that_is_moved_into_the_inbox_is_not_new(mailbox, labels, order, pages):
    """It went to spam first. The labels in the history can be today's."""
    both = [delivered("c1", labels), labelled("c1", "INBOX")][::order]
    other = delivered("b1", labels)
    mailbox.answers[HISTORY] = [history(*both, other)]
    if pages == 2:
        first = history(both[0], nextPageToken="p2")
        mailbox.answers[HISTORY] = [first, history(both[1], other)]
    assert Gmail().inbox_ids("800-1000").ids == ["b1"]


def test_an_added_label_without_a_name_may_be_the_inbox(mailbox):
    unnamed = {"labelsAdded": [{"message": {"id": "c1", "labelIds": ["INBOX"]}}]}
    mailbox.answers[HISTORY] = [history(delivered("c1"), unnamed, delivered("b1"))]
    assert Gmail().inbox_ids("800-1000").ids == ["b1"]


def test_another_label_does_not_matter(mailbox):
    records = [delivered("b1"), labelled("b1", "STARRED"), labelled("c1", "INBOX")]
    mailbox.answers[HISTORY] = [history(*records)]
    assert Gmail().inbox_ids("800-1000").ids == ["b1"]


def test_only_added_mail_that_is_in_the_inbox_counts(mailbox):
    mailbox.answers[HISTORY] = [
        added("sent", labels=["SENT"], nextPageToken="p2"),
        added("none", labels=[], nextPageToken="p3"),
        added("b1"),
    ]
    assert Gmail().inbox_ids("800-1000").ids == ["b1"]
    assert not [path for path in mailbox.paths() if path.startswith(LIST)]


def test_without_labels_in_the_history_the_request_decides(mailbox):
    mailbox.answers[HISTORY] = [added("b1", "b2", labels=None)]
    assert Gmail().inbox_ids("800-1000").ids == ["b1", "b2"]
    assert mailbox.paths() == ["/token", HISTORY]


def test_an_old_history_id_falls_back_to_the_time(mailbox, clock):
    """The new history id comes first, so that mail can't fall in between."""
    mailbox.answers[HISTORY] = [(404, error("notFound"))]
    mailbox.answers[LIST] = [ids("a1"), ids("a1"), ids("a1", "a2")]
    mailbox.answers[LIST + "/a1"] = [full(raw=None)]
    listing = Gmail().inbox_ids("800-1000")
    assert listing == Listing(["a1", "a2"], f"77-{NOW - 3600}", True)
    assert mailbox.paths() == ["/token", HISTORY, LIST, LIST + "/a1"] + [LIST] * 2
    assert mailbox.queries(LIST)[2]["q"] == ["after:1000"]


@pytest.mark.parametrize("limit", ["MAX_REPLY_BYTES", "MAX_PAGES"])
def test_a_history_that_is_too_long_falls_back_too(mailbox, clock, monkeypatch, limit):
    """It would be too long again every time."""
    records = [{"id": "1", "messages": [{"id": "SECRET"}]}] * 100
    long = [history(*records, nextPageToken=f"p{n}") for n in range(3)]
    mailbox.answers[HISTORY] = long
    mailbox.answers[LIST] = [ids("a1")]
    mailbox.answers[LIST + "/a1"] = [full(raw=None)]
    if limit == "MAX_PAGES":
        monkeypatch.setattr(gmail, "MAX_PAGES", 2)
    else:
        real = gmail.get_gmail

        def small(path, query, token, _max_bytes, seconds):
            return real(path, query, token, 1000, seconds)

        monkeypatch.setattr(gmail, "get_gmail", small)
    listing = Gmail().inbox_ids("800-1000")
    assert listing == Listing(["a1"], f"77-{NOW - 3600}", True)


def test_the_time_never_goes_back_to_before_the_first_start(mailbox, clock):
    mailbox.answers[HISTORY] = [(404, error("notFound"))]
    mailbox.answers[LIST] = [ids("a1")]
    mailbox.answers[LIST + "/a1"] = [full(raw=None)]
    assert Gmail().inbox_ids(f"800-{NOW - 60}").cursor == f"77-{NOW - 60}"
    assert mailbox.queries(LIST)[2]["q"] == [f"after:{NOW - 60}"]


def test_a_mailbox_without_messages(mailbox, clock):
    mailbox.answers[LIST] = [ids()]
    listing = Gmail().inbox_ids(None)
    assert listing == Listing([], "-0", False)
    # All mail that comes is new, even if the clock here is ahead.
    assert Gmail().inbox_ids(listing.cursor) == Listing([], "-0", True)
    assert all("q" not in query for query in mailbox.queries(LIST))
    mailbox.answers[LIST] = [ids("a1")]
    mailbox.answers[LIST + "/a1"] = [full(raw=None)]
    assert Gmail().inbox_ids(listing.cursor) == Listing(
        ["a1"], f"77-{NOW - 3600}", True
    )
    assert HISTORY not in mailbox.paths()


def test_the_newest_message_was_just_deleted(mailbox, clock):
    mailbox.answers[LIST] = [ids("a1"), ids("a2")]
    assert Gmail().inbox_ids(None) == Listing([], f"-{NOW}", False)


def test_mail_that_arrives_during_the_first_start_is_not_skipped(mailbox, clock):
    """Both history ids could be too new, so the next listing goes by the time."""
    mailbox.answers[LIST] = [ids("a1"), ids("a2")]
    mailbox.answers[LIST + "/a1"] = [full(raw=None)]
    mailbox.answers[LIST + "/a2"] = [full(raw=None, message_id="a2")]
    listing = Gmail().inbox_ids(None)
    assert listing == Listing([], f"-{NOW}", False)
    assert Gmail().inbox_ids(listing.cursor) == Listing(["a2"], f"77-{NOW}", True)
    assert mailbox.queries(LIST)[-1]["q"] == [f"after:{NOW}"]


@pytest.mark.parametrize("history_id", ["800", ""])
def test_a_time_in_the_future_is_not_carried_on(mailbox, clock, history_id):
    mailbox.answers[HISTORY] = [(200, {"historyId": "801"})]
    mailbox.answers[LIST] = [ids("a1")]
    mailbox.answers[LIST + "/a1"] = [full(raw=None)]
    listing = Gmail().inbox_ids(f"{history_id}-{NOW + 99_999}")
    assert listing.cursor.endswith(f"-{NOW - 3600}")
    if not history_id:
        assert mailbox.queries(LIST)[2]["q"] == [f"after:{NOW - 3600}"]


# The time limit of a whole call


def test_a_call_ends_in_time_however_many_pages_there_are(mailbox, monkeypatch):
    monkeypatch.setattr(gmail, "LISTING_SECONDS", 0.3)
    mailbox.answers[LIST] = [ids("a1", nextPageToken=f"p{n}") for n in range(999)]
    start = time.monotonic()
    fails(Problem.UNREACHABLE, listed, Gmail())
    assert time.monotonic() - start < 3


def test_it_does_not_wait_past_the_time_limit(mailbox, monkeypatch):
    waits = []
    monkeypatch.setattr(gmail, "WAITS_SECONDS", (1, 500))
    monkeypatch.setattr(gmail.time, "sleep", waits.append)
    mailbox.answers[LIST] = [(429, b"")]
    fails(Problem.BUSY, listed, Gmail())
    assert waits == [1]


def test_each_request_gets_what_is_left_of_the_time(monkeypatch):
    given = []

    def refuse(*arguments):
        given.append(arguments[-1])
        raise GoogleError(Problem.UNREACHABLE)

    box = Gmail()
    box._token = google_sign_in.AccessToken(ACCESS, time.time() + 999)
    monkeypatch.setattr(gmail, "get_gmail", refuse)
    fails(Problem.UNREACHABLE, box.inbox_ids, None)
    fails(Problem.UNREACHABLE, box.labels, "a1")
    fails(Problem.UNREACHABLE, box.read, "a1")
    monkeypatch.setattr(gmail, "LISTING_SECONDS", 20)
    fails(Problem.UNREACHABLE, box.labels, "a1")
    assert given == pytest.approx([60, 60, 180, 20], abs=5)


def test_renewing_the_access_counts_for_the_time_limit(mailbox, monkeypatch):
    monkeypatch.setattr(gmail, "LISTING_SECONDS", 0.3)
    mailbox.drip = True
    start = time.monotonic()
    fails(Problem.UNREACHABLE, Gmail().labels, "a1")
    assert time.monotonic() - start < 3


@pytest.mark.parametrize(
    "cursor",
    ["", "800", "-", "800-", "abc-1", "1&q=x-1", "1-1\n", "٣-1", "1" * 30 + "-1"]
    + ["1--1", 800],
)
def test_an_odd_cursor_is_not_sent(mailbox, cursor):
    fails(Problem.BAD_ID, Gmail().inbox_ids, cursor)
    assert not mailbox.requests


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"historyId": 900},
        {"historyId": "x"},
        {"historyId": "900", "history": {}},
        {"historyId": "900", "history": [{"messagesAdded": [{}]}]},
        {"historyId": "900", "history": [{"messagesAdded": [{"message": "a1"}]}]},
        added("a1", labels=[1])[1],
    ],
)
def test_an_odd_history_is_refused(mailbox, data):
    mailbox.answers[HISTORY] = [(200, data)]
    fails(Problem.UNREADABLE, Gmail().inbox_ids, "800-1000")


def test_another_error_does_not_fall_back(mailbox):
    mailbox.answers[HISTORY] = [(403, error("SECRET"))]
    fails(Problem.REFUSED, Gmail().inbox_ids, "800-1000")
    assert LIST not in mailbox.paths()


# One message


@pytest.mark.parametrize("extra", range(4))
@pytest.mark.parametrize("padding", [True, False])
def test_the_bytes_are_exact(mailbox, extra, padding):
    raw = RAW + bytes(range(256)) + b"x" * extra
    text = base64.urlsafe_b64encode(raw).decode()
    mailbox.answers[LIST + "/a1"] = [full(text if padding else text.rstrip("="))]
    message = Gmail().message("a1")
    assert message == Message("a1", raw, frozenset({"INBOX", "UNREAD"}), "77")
    assert mailbox.queries(LIST + "/a1") == [{"format": ["raw"]}]
    assert "SECRET" not in repr(message)


def test_a_large_message(mailbox):
    raw = b"0123456789abcdef" * 200_000  # over the limit for other replies
    mailbox.answers[LIST + "/a1"] = [full(raw)]
    assert Gmail().message("a1").raw == raw


def test_a_message_over_the_limit(mailbox, monkeypatch):
    monkeypatch.setattr(gmail, "MAX_MESSAGE_REPLY_BYTES", 50)
    mailbox.answers[LIST + "/a1"] = [full()]
    fails(Problem.TOO_LONG, Gmail().read, "a1")


def test_the_limit_fits_the_largest_documented_email():
    assert gmail.MAX_MESSAGE_REPLY_BYTES > 70 * 1024 * 1024 * 4 / 3


def test_a_message_without_labels(mailbox):
    mailbox.answers[LIST + "/a1"] = [full(labelIds=None)]
    assert Gmail().message("a1").labels == frozenset()


def test_a_deleted_message(mailbox):
    for method in (Gmail().message, Gmail().read, Gmail().labels):
        fails(Problem.NOT_FOUND, method, "a1")
        with pytest.raises(MessageGone):
            method("a1")


def test_only_a_missing_message_is_gone(mailbox):
    mailbox.answers[LIST] = [(404, error("notFound"))]
    with pytest.raises(GoogleError) as caught:
        Gmail().inbox_ids(None)
    assert not isinstance(caught.value, MessageGone)


def test_reading_the_bytes_or_the_labels_alone(mailbox):
    mailbox.answers[LIST + "/a1"] = [full(), full(raw=None)]
    assert Gmail().read("a1") == RAW
    assert Gmail().labels("a1") == {"INBOX", "UNREAD"}
    forms = [query["format"] for query in mailbox.queries(LIST + "/a1")]
    assert forms == [["raw"], ["minimal"]]


@pytest.mark.parametrize(
    "message_id",
    ["", "a/modify", "..", "a?x=1", "a#", "a%2F", "a b", "a\r\nX: y", "é", None, 5]
    + ["a" * 65, "a1\n"],
)
def test_an_odd_message_id_is_not_sent(mailbox, message_id):
    fails(Problem.BAD_ID, Gmail().message, message_id)
    assert not mailbox.requests


@pytest.mark.parametrize(
    "changes",
    [
        {"raw": None},
        {"raw": ""},
        {"raw": "===="},
        {"raw": 5},
        {"raw": "SECRET SECRET"},
        {"raw": "ab+/"},
        {"raw": "abcde"},
        {"raw": "ab=c"},
        {"raw": "é"},
        {"id": "a2"},
        {"id": None},
        {"labelIds": "INBOX"},
        {"labelIds": [1]},
        {"historyId": None},
        {"historyId": "-1"},
    ],
)
def test_an_odd_message_is_refused(mailbox, changes):
    mailbox.answers[LIST + "/a1"] = [full(**changes)]
    fails(Problem.UNREADABLE, Gmail().message, "a1")


# Tokens and errors


def test_the_access_token_is_used_until_shortly_before_it_ends(mailbox):
    mailbox.answers[LIST] = [ids("a1")]
    box = Gmail()
    listed(box)
    listed(box)
    assert mailbox.paths() == ["/token", LIST, LIST]
    assert mailbox.requests[-1][4]["Authorization"] == f"Bearer {ACCESS}"
    box._token = google_sign_in.AccessToken(ACCESS, time.time() + 30)
    listed(box)
    assert mailbox.paths()[3:] == ["/token", LIST]


def test_a_refused_access_token_is_renewed_once(mailbox):
    mailbox.answers[LIST] = [(401, error("authError")), ids("a1")]
    assert listed(Gmail()) == ["a1"]
    assert mailbox.paths() == ["/token", LIST, "/token", LIST]
    mailbox.requests.clear()
    mailbox.answers[LIST] = [(401, error("authError"))]
    fails(Problem.REVOKED, listed, Gmail())
    assert mailbox.paths() == ["/token", LIST, "/token", LIST]


def test_a_revoked_sign_in(mailbox):
    mailbox.answers["/token"] = [(400, {"error": "invalid_grant"})]
    fails(Problem.REVOKED, listed, Gmail())
    assert mailbox.paths() == ["/token"]


BUSY = [
    (429, b"SECRET"),
    (403, error("rateLimitExceeded")),
    (403, error("userRateLimitExceeded")),
    (403, error(details=["RATE_LIMIT_EXCEEDED"])),
]


@pytest.mark.parametrize(
    ("answer", "problem"),
    [(answer, Problem.BUSY) for answer in BUSY]
    + [(answer, Problem.SERVER) for answer in ((500, b"SECRET"), (503, b""))],
)
def test_it_waits_and_tries_again_a_few_times(mailbox, monkeypatch, answer, problem):
    waits = []
    monkeypatch.setattr(gmail, "WAITS_SECONDS", (1, 2, 3))
    monkeypatch.setattr(gmail.time, "sleep", waits.append)
    mailbox.answers[LIST] = [answer, answer, ids("a1")]
    assert listed(Gmail()) == ["a1"]
    assert waits == [1, 2]
    mailbox.requests.clear()
    mailbox.answers[LIST] = [answer]
    fails(problem, listed, Gmail())
    assert mailbox.paths().count(LIST) == 4


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ((403, error("accessNotConfigured")), Problem.API_OFF),
        ((403, error("forbidden", details=["SERVICE_DISABLED"])), Problem.API_OFF),
        ((403, error("insufficientPermissions")), Problem.LACKS_ACCESS),
        (
            (403, error(details=["ACCESS_TOKEN_SCOPE_INSUFFICIENT"])),
            Problem.LACKS_ACCESS,
        ),
        ((403, error("domainPolicy")), Problem.ADMIN),
        ((403, error("dailyLimitExceeded")), Problem.QUOTA),
        ((403, error("SECRET")), Problem.REFUSED),
        ((403, b"SECRET"), Problem.REFUSED),
        ((400, error("badRequest")), Problem.REFUSED),
        ((302, b""), Problem.REFUSED),
        ((204, b""), Problem.REFUSED),
    ],
)
def test_other_errors_are_not_tried_again(mailbox, answer, problem):
    mailbox.answers[LIST] = [answer]
    fails(problem, listed, Gmail())
    assert mailbox.paths().count(LIST) == 1


def test_the_client_can_only_read():
    methods = {n for n, _ in inspect.getmembers(Gmail, inspect.isfunction)}
    public = {name for name in methods if not name.startswith("_")}
    assert public == {"inbox_ids", "message", "read", "labels"}
