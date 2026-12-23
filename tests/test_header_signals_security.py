import pytest

from inbox_guard.header_signals import check_headers


@pytest.mark.parametrize(
    "subject",
    [
        "\u041f\u0440\u0430\u0432\u043a\u0438 \u0432 PDF\u0430\u0445",
        "\u041e\u0448\u0438\u0431\u043a\u0430 \u0432 SMS\u0430\u0445",
    ],
)
def test_a_latin_abbreviation_with_a_russian_ending_is_left_alone(subject):
    """Honest Russian for "edits in PDFs" and "error in SMSs".

    The plural ending is two look-alikes, but it follows the Latin letters, and doesn't
    replace any of them.
    """
    raw = f"From: Ana <ana@example.com>\nSubject: {subject}\n\nText".encode()
    assert check_headers(raw) is None
