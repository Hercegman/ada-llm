"""TVmaze show index to catalogue rows. Data license: CC BY-SA 4.0, credit by link."""

import html
import json
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ada_llm.datasets.common import TenantProfile
from ada_llm.http import http_get
from ada_llm.ingest.schema import CatalogueRow

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def strip_html(text: str | None) -> str:
    """TVmaze summaries are HTML. Retrieval and the model need plain text."""
    return _SPACE.sub(" ", html.unescape(_TAG.sub(" ", text or ""))).strip()


def fetch_pages(
    api_url: str,
    raw_dir: Path,
    *,
    pages: int,
    user_agent: str,
    delay_s: float,
    get: Callable[..., bytes | None] = http_get,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Path]:
    """Download index pages 0..pages-1 (250 shows each). Pages on disk are not refetched."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for page in range(pages):
        path = raw_dir / f"shows_page_{page:04d}.json"
        if not path.exists():
            body = get(f"{api_url.rstrip('/')}/shows?page={page}", user_agent=user_agent)
            if body is None:  # 404 marks the end of the index
                break
            path.write_bytes(body)
            sleep(delay_s)
        paths.append(path)
    return paths


def show_to_row(show: dict[str, Any], tenant: TenantProfile) -> CatalogueRow:
    """Map one TVmaze show to the catalogue schema. Raises ValidationError when unusable."""
    source_id = str(show.get("id", ""))
    channel = show.get("webChannel") or show.get("network") or {}
    premiered = show.get("premiered") or ""
    return CatalogueRow(
        source_id=source_id,
        title=show.get("name") or "",
        kind="series",
        genres=show.get("genres") or [],
        description=strip_html(show.get("summary")),
        language=show.get("language"),
        release_year=int(premiered[:4]) if premiered[:4].isdigit() else None,
        runtime_min=show.get("runtime") or show.get("averageRuntime"),
        provider=channel.get("name"),
        source_url=show.get("url") or "",
        **tenant.availability(source_id),
    )


def build_rows(paths: list[Path], tenant: TenantProfile) -> Iterator[CatalogueRow | None]:
    """Yield a row per show, or None for a show that does not fit the schema."""
    for path in paths:
        for show in json.loads(path.read_text(encoding="utf-8")):
            try:
                yield show_to_row(show, tenant)
            except ValidationError:
                yield None
