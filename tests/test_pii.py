import pytest

from ada_llm.ingest.pii import scrub_row, scrub_text
from ada_llm.ingest.schema import CatalogueRow

# All values below are invented or public test numbers.


@pytest.mark.parametrize(
    ("text", "expected", "label"),
    [
        ("Write to jane.doe+tv@example.co.uk today.", "Write to [EMAIL] today.", "EMAIL"),
        ("Call +385 91 234 5678 now", "Call [PHONE] now", "PHONE"),
        ("Call (212) 555-0142.", "Call [PHONE].", "PHONE"),
        ("Call 212-555-0142.", "Call [PHONE].", "PHONE"),
        ("Card 4111 1111 1111 1111 was used", "Card [CARD] was used", "CARD"),
        ("Pay to GB82 WEST 1234 5698 7654 32 please", "Pay to [IBAN] please", "IBAN"),
        ("IBAN DE89370400440532013000.", "IBAN [IBAN].", "IBAN"),
        ("iban de89370400440532013000", "iban [IBAN]", "IBAN"),
        ("IBAN BE68 5390 0754 7034 BIC KREDBEBB", "IBAN [IBAN] BIC KREDBEBB", "IBAN"),
        ("BE68 5390 0754 7034 NOW", "[IBAN] NOW", "IBAN"),
        ("Call 091 234 5678 today", "Call [PHONE] today", "PHONE"),
        ("Call 0912345678.", "Call [PHONE].", "PHONE"),
    ],
)
def test_pii_is_replaced(text: str, expected: str, label: str):
    cleaned, counts = scrub_text(text)
    assert cleaned == expected
    assert counts == {label: 1}


@pytest.mark.parametrize(
    "text",
    [
        "Set between 1939 and 1945, then 1999 2000 2001.",
        "The show ran 2001-2005 and returned in 2010-2012.",
        "Episode 1234567890123 of the longest serial.",
        "Card 4111 1111 1111 1112 fails the checksum.",
        "GB00 WEST 1234 5698 7654 32 fails the checksum.",
        "Agent 007 follows @handle through room 101-202.",
        "A 24-hour, 7-day, 365-days-a-year operation with 1,000,000 viewers.",
        "ISBN 978-3-16-148410-0 and flight AB1234.",
        "Born 01.02.2003, moved 09-11-2001, left in 05/2019 at 00:00:00.",
        "Rutgers University Press. 1988. ISBN 0813513413. pp. 33-206.",
        "Oxford University Press, 978-0195167290 and ISBN-10: 0195167290.",
    ],
)
def test_ordinary_text_is_left_alone(text: str):
    assert scrub_text(text) == (text, {})


def test_scrub_is_idempotent_and_counts_each_hit():
    once, counts = scrub_text("a@example.org, b@example.org and +1 212 555 0142")
    assert counts == {"EMAIL": 2, "PHONE": 1}
    assert scrub_text(once) == (once, {})


def test_scrub_row_touches_only_free_text():
    row = CatalogueRow(
        source_id="1",
        title="Fan mail: fan@example.org",
        kind="movie",
        description="Booking via +44 20 7946 0958.",
        package="basic",
        available_from="2025-01-01",
        source_url="https://example.org/contact@example.org",
    )
    clean, counts = scrub_row(row)
    assert clean.title == "Fan mail: [EMAIL]"
    assert clean.description == "Booking via [PHONE]."
    assert clean.source_url == row.source_url
    assert counts == {"EMAIL": 1, "PHONE": 1}

    untouched, none = scrub_row(clean)
    assert untouched is clean
    assert not none
