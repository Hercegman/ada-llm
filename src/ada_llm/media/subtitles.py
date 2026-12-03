"""Subtitle cues from speech segments, and SRT/WebVTT reading and writing.

Speech recognition returns segments of up to about 30 seconds. A subtitle has
to be readable: at most two lines of about 42 characters, on screen for 1 to
7 seconds. Long segments are split at word boundaries and their time is shared
out by the number of characters in each piece.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ada_llm.media.types import Cue, Segment


@dataclass(frozen=True)
class CueRules:
    max_line_chars: int = 42
    max_lines: int = 2
    min_duration_s: float = 1.0
    max_duration_s: float = 7.0
    min_gap_s: float = 0.04  # two frames at 50 fps, so cues never touch


def wrap(text: str, width: int) -> list[str]:
    """Greedy word wrap. A single word longer than the width gets its own line."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}" if current else word
        if len(candidate) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _pieces(text: str, rules: CueRules) -> list[str]:
    lines = wrap(text, rules.max_line_chars)
    return [
        "\n".join(lines[i : i + rules.max_lines]) for i in range(0, len(lines), rules.max_lines)
    ]


def cues_from_segments(segments: Sequence[Segment], rules: CueRules | None = None) -> list[Cue]:
    rules = rules or CueRules()
    cues: list[Cue] = []
    for segment in segments:
        text = " ".join(segment.text.split())
        if not text:
            continue
        pieces = _pieces(text, rules)
        span = max(segment.end - segment.start, 0.0)
        weights = [len(piece) for piece in pieces]
        start = segment.start
        for piece, weight in zip(pieces, weights, strict=True):
            end = start + span * weight / sum(weights)
            cues.append(Cue(round(start, 3), round(end, 3), piece))
            start = end
    return _fit_durations(cues, rules)


def _fit_durations(cues: list[Cue], rules: CueRules) -> list[Cue]:
    """Stretch short cues into the following silence, cut long ones, never overlap."""
    fitted: list[Cue] = []
    for index, cue in enumerate(cues):
        limit = cues[index + 1].start - rules.min_gap_s if index + 1 < len(cues) else float("inf")
        end = max(cue.end, cue.start + rules.min_duration_s)
        end = min(end, cue.start + rules.max_duration_s, limit)
        end = max(end, cue.start + 0.001)  # crowded speech: keep a positive duration
        fitted.append(Cue(cue.start, round(end, 3), cue.text))
    return fitted


def _stamp(seconds: float, separator: str) -> str:
    millis = round(seconds * 1000)
    hours, rest = divmod(millis, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{millis:03d}"


def to_srt(cues: Sequence[Cue]) -> str:
    blocks = [
        f"{n}\n{_stamp(c.start, ',')} --> {_stamp(c.end, ',')}\n{c.text}"
        for n, c in enumerate(cues, start=1)
    ]
    return "\n\n".join(blocks) + "\n"


def to_vtt(cues: Sequence[Cue]) -> str:
    blocks = [f"{_stamp(c.start, '.')} --> {_stamp(c.end, '.')}\n{c.text}" for c in cues]
    return "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"


_TIME = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")
_TAG = re.compile(r"<[^>]+>|\{[^}]*\}")


def _seconds(match: re.Match[str]) -> float:
    hours, minutes, secs, millis = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + int(secs) + int(millis.ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[Cue]:
    """Read SRT, tolerating a BOM, CRLF, missing numbers and formatting tags."""
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.split("\n")
        for position, line in enumerate(lines):
            if "-->" in line:
                times = _TIME.findall(line)
                stamps = list(_TIME.finditer(line))
                if len(times) < 2:
                    break
                body = "\n".join(lines[position + 1 :])
                body = _TAG.sub("", body).strip()
                if body:
                    cues.append(Cue(_seconds(stamps[0]), _seconds(stamps[1]), body))
                break
    return cues
