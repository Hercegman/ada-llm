from pathlib import Path

import pytest

from ada_llm.config import Settings
from ada_llm.ingest.pipeline import fetch_source, sheet_export_url
from ada_llm.ingest.schema import CatalogueRow
from ada_llm.ingest.store import Source, content_hash
from helpers import ROW, make_csv

TEMPLATE = "https://sheets.example/d/{sheet_id}/export?format=csv&gid={gid}"
SHEET_ID = "1AbC_dEf-GhIjKlMnOpQrStUvWxYz0123456789"


@pytest.mark.parametrize(
    ("location", "gid"),
    [
        (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid=42", "42"),
        (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?usp=sharing", "0"),
        (SHEET_ID, "0"),
    ],
)
def test_sheet_export_url(location: str, gid: str):
    expected = f"https://sheets.example/d/{SHEET_ID}/export?format=csv&gid={gid}"
    assert sheet_export_url(location, TEMPLATE) == expected


def test_sheet_export_url_rejects_other_links():
    with pytest.raises(ValueError, match="Not a Google Sheets"):
        sheet_export_url("https://example.org/file.csv", TEMPLATE)


def test_fetch_source_csv_and_sheet(tmp_path: Path):
    settings = Settings(sheets_export_url=TEMPLATE, _env_file=None)
    path = tmp_path / "catalogue.csv"
    path.write_bytes(make_csv([ROW]))
    assert fetch_source(Source("t", "csv", str(path)), settings) == make_csv([ROW])

    seen: list[str] = []

    def get(url, user_agent):
        seen.append(url)
        return b"csv bytes"

    assert fetch_source(Source("t", "sheets", SHEET_ID), settings, get=get) == b"csv bytes"
    assert seen == [f"https://sheets.example/d/{SHEET_ID}/export?format=csv&gid=0"]

    with pytest.raises(ValueError, match="not found"):
        fetch_source(Source("t", "sheets", SHEET_ID), settings, get=lambda url, user_agent: None)
    with pytest.raises(OSError):
        fetch_source(Source("t", "csv", str(tmp_path / "missing.csv")), settings)


def test_content_hash_follows_content():
    row = CatalogueRow(**ROW)
    assert content_hash(row) == content_hash(CatalogueRow(**ROW))
    assert content_hash(row) != content_hash(row.model_copy(update={"package": "basic"}))
