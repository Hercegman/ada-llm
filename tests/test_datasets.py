"""Dataset fetchers and converters. No network: HTTP is faked."""

import csv
import io
import json
import tarfile
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from ada_llm.datasets import cmu, tvmaze
from ada_llm.datasets.common import TenantProfile, write_catalogue_csv
from ada_llm.http import http_get
from ada_llm.ingest.schema import CSV_COLUMNS, CatalogueRow

TENANT = TenantProfile(
    seed="t1", packages=["basic", "premium"], window_start=date(2025, 1, 1), window_days=90
)

SHOW = {
    "id": 82,
    "url": "https://www.tvmaze.com/shows/82/example",
    "name": "Example Show",
    "genres": ["Drama", "Fantasy"],
    "language": "English",
    "runtime": None,
    "averageRuntime": 61,
    "premiered": "2011-04-17",
    "network": {"name": "Cable One"},
    "webChannel": None,
    "summary": "<p>Based on <i>a book</i> &amp; more.</p>",
}


class FakeResponse:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self.body


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.org", code, "error", {}, None)


def test_http_get_retries_rate_limit_with_backoff():
    outcomes = [http_error(429), http_error(503), FakeResponse(b"ok")]
    waits: list[float] = []

    def opener(request, timeout):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    body = http_get(
        "https://example.org/x", user_agent="t", backoff_s=1, opener=opener, sleep=waits.append
    )
    assert body == b"ok"
    assert waits == [1, 2]


def test_http_get_returns_none_on_404_and_raises_on_403():
    def not_found(request, timeout):
        raise http_error(404)

    def forbidden(request, timeout):
        raise http_error(403)

    assert http_get("https://example.org/x", user_agent="t", opener=not_found) is None
    with pytest.raises(urllib.error.HTTPError):
        http_get("https://example.org/x", user_agent="t", opener=forbidden)


def test_http_get_refuses_plain_http():
    with pytest.raises(ValueError, match="https"):
        http_get("http://example.org/x", user_agent="t")


def test_synthetic_columns_are_deterministic_and_tenant_specific():
    first = TENANT.availability("82")
    assert first == TENANT.availability("82")
    assert first["package"] in TENANT.packages
    assert date(2025, 1, 1) <= first["available_from"] < date(2025, 4, 1)
    other = TenantProfile(
        seed="t2", packages=TENANT.packages, window_start=date(2025, 1, 1), window_days=90
    )
    ids = [str(n) for n in range(50)]
    assert [TENANT.availability(i) for i in ids] != [other.availability(i) for i in ids]


def test_strip_html():
    assert tvmaze.strip_html("<p>One<br />two &amp; <b>three</b></p>") == "One two & three"
    assert tvmaze.strip_html(None) == ""


def test_tvmaze_show_maps_to_row():
    row = tvmaze.show_to_row(SHOW, TENANT)
    assert row.source_id == "82"
    assert row.kind == "series"
    assert row.description == "Based on a book & more."
    assert row.release_year == 2011
    assert row.runtime_min == 61
    assert row.provider == "Cable One"
    assert row.source_url == SHOW["url"]


def test_tvmaze_fetch_caches_pages_and_stops_at_404(tmp_path: Path):
    calls: list[str] = []

    def get(url, user_agent):
        calls.append(url)
        return None if url.endswith("page=2") else json.dumps([SHOW]).encode()

    kwargs = {"pages": 5, "user_agent": "t", "delay_s": 0, "get": get, "sleep": lambda s: None}
    paths = tvmaze.fetch_pages("https://example.org/", tmp_path, **kwargs)
    assert [p.name for p in paths] == ["shows_page_0000.json", "shows_page_0001.json"]
    assert len(calls) == 3

    calls.clear()
    assert tvmaze.fetch_pages("https://example.org/", tmp_path, **kwargs) == paths
    assert calls == ["https://example.org/shows?page=2"]


def test_tvmaze_build_skips_shows_without_summary(tmp_path: Path):
    page = tmp_path / "shows_page_0000.json"
    page.write_text(json.dumps([SHOW, {**SHOW, "id": 83, "summary": None}]))
    rows = list(tvmaze.build_rows([page], TENANT))
    assert rows[0] is not None
    assert rows[1] is None


METADATA = "\n".join(
    [
        "\t".join(
            [
                "200",
                "/m/1",
                "Second Film",
                "1999",
                "",
                "95.0",
                '{"/m/02h40lc": "English Language"}',
                "{}",
                '{"/m/1": "Thriller", "/m/2": "Drama"}',
            ]
        ),
        "\t".join(["100", "/m/2", "First Film", "1010-12-02", "", "1079281.0", "{}", "{}", "{}"]),
        "\t".join(["300", "/m/3", "No Plot", "2001-08-24", "", "90", "{}", "{}", "{}"]),
        "broken line",
    ]
)
SUMMARIES = "200\tA detective   returns.\n100\tA short plot.\n999\tOrphan summary.\n"


def test_cmu_rows_are_joined_ordered_and_cleaned():
    rows = list(cmu.build_rows(METADATA, SUMMARIES, TENANT, limit=10))
    assert [r.source_id for r in rows if r] == ["100", "200"]
    first, second = rows
    assert first.release_year is None  # year 1010 is a corpus error
    assert first.runtime_min is None
    assert second.kind == "movie"
    assert second.genres == ["Thriller", "Drama"]
    assert second.language == "English"
    assert second.description == "A detective returns."
    assert second.source_url == "https://en.wikipedia.org/?curid=200"


def test_cmu_limit():
    assert len(list(cmu.build_rows(METADATA, SUMMARIES, TENANT, limit=1))) == 1


def test_cmu_read_archive(tmp_path: Path):
    archive = tmp_path / "corpus.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, text in [(cmu.METADATA_FILE, METADATA), (cmu.SUMMARIES_FILE, SUMMARIES)]:
            data = text.encode()
            info = tarfile.TarInfo(f"MovieSummaries/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    assert cmu.read_archive(archive) == (METADATA, SUMMARIES)

    empty = tmp_path / "empty.tar.gz"
    tarfile.open(empty, "w:gz").close()
    with pytest.raises(ValueError, match="missing"):
        cmu.read_archive(empty)


def test_written_csv_reads_back_as_valid_rows(tmp_path: Path):
    rows = [r for r in cmu.build_rows(METADATA, SUMMARIES, TENANT, limit=10) if r]
    rows.append(tvmaze.show_to_row(SHOW, TENANT))
    out = tmp_path / "catalogue" / "mixed.csv"
    assert write_catalogue_csv(rows, out) == 3
    with out.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert tuple(reader.fieldnames or ()) == CSV_COLUMNS
        assert [CatalogueRow(**cells) for cells in reader] == rows
