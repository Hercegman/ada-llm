"""Value types shared by the media stages. All times are seconds from the start."""

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Segment:
    """One piece of recognised speech."""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Cue:
    """One subtitle on screen: at most two short lines."""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Chapter:
    start: float
    end: float
    title: str
    summary: str


@dataclass(frozen=True)
class SceneDoc:
    """The retrieval unit: a time window of transcript with its chapter title."""

    start: float
    end: float
    text: str
    chapter: str = ""
    # Machine translation of the same words, so a query in another language
    # matches too. Empty when the title was not translated.
    translated: str = ""
    # "speech": a window of what is said. "shot": a caption of what is seen.
    kind: str = "speech"


def dump(items: list[Any]) -> list[dict[str, Any]]:
    return [asdict(item) for item in items]


def segments_from(rows: list[dict[str, Any]]) -> list[Segment]:
    return [Segment(float(r["start"]), float(r["end"]), str(r["text"])) for r in rows]


def cues_from(rows: list[dict[str, Any]]) -> list[Cue]:
    return [Cue(float(r["start"]), float(r["end"]), str(r["text"])) for r in rows]


def chapters_from(rows: list[dict[str, Any]]) -> list[Chapter]:
    return [
        Chapter(float(r["start"]), float(r["end"]), str(r["title"]), str(r["summary"]))
        for r in rows
    ]


def timecode(seconds: float) -> str:
    """mm:ss, or h:mm:ss past an hour. Used in prompts and citations."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
