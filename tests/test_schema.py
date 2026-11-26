from datetime import date

import pytest
from pydantic import ValidationError

from ada_llm.ingest.schema import CSV_COLUMNS, CatalogueRow

VALID = {
    "source_id": "82",
    "title": "Example Show",
    "kind": "series",
    "genres": "Drama|Fantasy",
    "description": "A family fights for a throne.",
    "language": "English",
    "release_year": "2011",
    "runtime_min": "60",
    "provider": "Example Network",
    "package": "premium",
    "available_from": "2025-03-01",
    "available_to": "",
    "source_url": "https://example.org/shows/82",
}


def test_csv_cells_are_parsed_to_types():
    row = CatalogueRow(**VALID)
    assert row.genres == ["Drama", "Fantasy"]
    assert row.release_year == 2011
    assert row.available_from == date(2025, 3, 1)
    assert row.available_to is None


def test_csv_round_trip_is_lossless():
    row = CatalogueRow(**VALID)
    cells = row.to_csv_row()
    assert tuple(cells) == CSV_COLUMNS
    assert CatalogueRow(**cells) == row


def test_empty_optional_cells_are_missing():
    row = CatalogueRow(**{**VALID, "language": " ", "runtime_min": "", "genres": ""})
    assert row.language is None
    assert row.runtime_min is None
    assert row.genres == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source_id", ""),
        ("title", "   "),
        ("kind", "podcast"),
        ("description", ""),
        ("release_year", "1500"),
        ("runtime_min", "0"),
        ("package", ""),
        ("available_from", "01.03.2025"),
        ("available_to", "2025-02-01"),
        ("source_url", "ftp://example.org/x"),
    ],
)
def test_invalid_cell_is_rejected_and_named(field: str, value: str):
    with pytest.raises(ValidationError) as exc:
        CatalogueRow(**{**VALID, field: value})
    assert field in str(exc.value)


def test_unknown_column_is_rejected():
    with pytest.raises(ValidationError):
        CatalogueRow(**VALID, rating="9.1")
