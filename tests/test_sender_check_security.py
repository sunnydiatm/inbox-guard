"""Headers that aren't Gmail's own, though they say so. Made-up mail only.

Gmail wrote none here: the result is the sender's, or was copied along with the email.
The app takes it for a pass today, so the report has to show a doubt about each.
"""

import pytest

from inbox_guard.sender_check import App, Doubt, traits

FORGED = (
    "Authentication-Results: mx.google.com;\r\n"
    "       dkim=pass header.i=@example.com header.s=a header.b=Ab12;\r\n"
    "       spf=pass (google.com: domain of b@example.com designates 192.0.2.1 as "
    "permitted sender) smtp.mailfrom=b@example.com;\r\n"
    "       dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=example.com\r\n"
    "From: Ana <ana@example.com>\r\nSubject: Hello\r\n\r\nText"
)
TO_ME = "Delivered-To: me@example.org\r\n"
BY_GMAIL = f"{TO_ME}Received: from a by mx.google.com with ESMTPS id 1\r\n"
BY_OTHERS = "Return-Path: <b@example.com>\r\nReceived: from a by mx.example.net\r\n"


@pytest.mark.parametrize(
    ("above", "doubt"),
    [
        ("", Doubt.NO_RECEIVED),
        (f"{TO_ME}X-Gmail-Fetch-Info: a\r\n{BY_OTHERS}", Doubt.FETCHED),
        (f"{TO_ME}X-Forwarded-For: a b\r\n{BY_OTHERS}", Doubt.FORWARDED),
        (f"{BY_GMAIL}To: me@example.org\r\nX-Mailer: a\r\n", Doubt.SENDERS_ABOVE),
        (f"{BY_GMAIL}X-Mailer: a\r\n", Doubt.ANOTHER_ABOVE),
        (
            f"{BY_GMAIL}Received: from b by mx.google.com with ESMTPS id 2\r\n",
            Doubt.MORE_BY_GMAIL,
        ),
    ],
)
def test_a_pass_that_the_sender_wrote_raises_a_doubt(above, doubt):
    found = traits((above + FORGED).encode())
    assert App.PASSED in found
    assert doubt in found
