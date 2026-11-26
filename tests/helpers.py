"""Shared test data: one valid catalogue row and a CSV builder."""

import csv
import io

from ada_llm.ingest.schema import CSV_COLUMNS

ROW = {
    "source_id": "1",
    "title": "Example Show",
    "kind": "series",
    "genres": "Drama|Fantasy",
    "description": "A family fights,\nfor a throne.",
    "language": "English",
    "release_year": "2011",
    "runtime_min": "60",
    "provider": "Example Network",
    "package": "premium",
    "available_from": "2025-03-01",
    "available_to": "",
    "source_url": "https://example.org/shows/1",
}


def make_csv(rows: list[dict[str, str]], columns: tuple[str, ...] = CSV_COLUMNS) -> bytes:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()
