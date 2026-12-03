"""The list of public media items, read from a TOML file (media/sources.toml)."""

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")


@dataclass(frozen=True)
class MediaSource:
    id: str
    title: str
    language: str
    page_url: str
    media_url: str
    license: str
    attribution: str
    year: int | None = None
    subtitles: dict[str, str] = field(default_factory=dict)  # language -> SRT URL
    # language -> URLs of a plain or wiki text of what is spoken, joined in order
    transcripts: dict[str, list[str]] = field(default_factory=dict)


def load_sources(path: str | Path) -> list[MediaSource]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    sources: list[MediaSource] = []
    seen: set[str] = set()
    for raw in data.get("item", []):
        source = MediaSource(
            id=raw["id"],
            title=raw["title"],
            language=raw["language"],
            page_url=raw["page_url"],
            media_url=raw["media_url"],
            license=raw["license"],
            attribution=raw["attribution"],
            year=raw.get("year"),
            subtitles=dict(raw.get("subtitles", {})),
            transcripts={k: list(v) for k, v in raw.get("transcripts", {}).items()},
        )
        if not _ID.fullmatch(source.id):
            raise ValueError(f"bad id {source.id!r}: lowercase letters, digits, hyphens")
        if source.id in seen:
            raise ValueError(f"duplicate id {source.id!r}")
        if not source.license.strip() or not source.attribution.strip():
            raise ValueError(f"{source.id}: license and attribution are required")
        seen.add(source.id)
        sources.append(source)
    return sources
