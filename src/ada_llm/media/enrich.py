"""LLM stages: chapters, summary and subtitle translation.

Each call asks for JSON in a fixed shape. The reply is parsed and checked in
code (structured output). An invalid reply is sent back once with the error, so
the model can correct itself; a second failure fails the stage. Nothing a
model writes is trusted until it passes validation.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from ada_llm.chat.budget import Usage
from ada_llm.chat.llm import ChatModel, Message
from ada_llm.chat.prompts import load_prompt
from ada_llm.media.types import Chapter, Cue, Segment

LANGUAGES = {"en": "English", "hr": "Croatian", "sr": "Serbian", "bs": "Bosnian", "de": "German"}


def language_name(code: str) -> str:
    return LANGUAGES.get(code, code)


class EnrichError(Exception):
    """The model reply failed validation twice."""


@dataclass
class CallLog:
    """Token use of one stage, summed over its calls."""

    calls: int = 0
    usage: Usage = field(default_factory=lambda: Usage(estimated=False))

    def add(self, usage: Usage | None) -> None:
        self.calls += 1
        if usage:
            self.usage.input_tokens += usage.input_tokens
            self.usage.output_tokens += usage.output_tokens


async def _complete(
    llm: ChatModel, messages: Sequence[Message], *, model: str, max_tokens: int, log: CallLog
) -> str:
    parts: list[str] = []
    usage = None
    async for delta in llm.stream(messages, model=model, max_tokens=max_tokens):
        parts.append(delta.text)
        usage = delta.usage or usage
    log.add(usage)
    return "".join(parts)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def parse_json(text: str) -> dict[str, Any]:
    """The first JSON object in the reply. Models sometimes wrap it in a code fence."""
    text = _FENCE.sub("", text.strip())
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the reply")
    value, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(value, dict):
        raise ValueError("the reply is not a JSON object")
    return value


async def _ask_json(
    llm: ChatModel,
    system: str,
    user: str | list[dict[str, Any]],
    validate,
    *,
    model: str,
    max_tokens: int,
    log: CallLog,
):
    messages: list[Message] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    error = ""
    for _attempt in range(2):
        reply = await _complete(llm, messages, model=model, max_tokens=max_tokens, log=log)
        try:
            return validate(parse_json(reply))
        except (ValueError, KeyError, TypeError) as exc:
            error = str(exc)[:200]
            messages = [
                *messages,
                {"role": "assistant", "content": reply[:4000]},
                {
                    "role": "user",
                    "content": f"That reply is invalid: {error}. Reply again with JSON only.",
                },
            ]
    raise EnrichError(error)


# Chapters ---------------------------------------------------------------


def transcript_lines(segments: Sequence[Segment]) -> str:
    return "\n".join(f"[{s.start:.1f}] {' '.join(s.text.split())}" for s in segments)


def blocks(segments: Sequence[Segment], max_chars: int) -> list[list[Segment]]:
    """Split a long transcript into parts that fit the model context. Each part
    gets its own chapters, so a two hour film works with a small context window."""
    parts: list[list[Segment]] = [[]]
    size = 0
    for segment in segments:
        cost = len(segment.text) + 10
        if parts[-1] and size + cost > max_chars:
            parts.append([])
            size = 0
        parts[-1].append(segment)
        size += cost
    return [part for part in parts if part]


def validate_chapters(data: dict[str, Any], start_s: float, end_s: float) -> list[Chapter]:
    raw = data["chapters"]
    if not isinstance(raw, list) or not raw:
        raise ValueError("chapters must be a non-empty list")
    chapters: list[Chapter] = []
    for item in raw:
        title = str(item["title"]).strip()
        summary = str(item["summary"]).strip()
        start = float(item["start_s"])
        if not title or not summary:
            raise ValueError("every chapter needs a title and a summary")
        if len(title.split()) > 12:
            raise ValueError(f"title too long: {title[:60]!r}")
        if chapters and start <= chapters[-1].start:
            raise ValueError("chapters must start in increasing order")
        chapters.append(Chapter(max(start, start_s), 0.0, title, summary))
    if chapters[0].start > start_s + 60:
        raise ValueError(f"the first chapter must start near {start_s}")
    if chapters[-1].start >= end_s:
        raise ValueError(f"a chapter starts after the transcript ends ({end_s})")
    # Ends are derived, not trusted: the first chapter starts at the start of the
    # part and each chapter ends where the next one starts.
    first = chapters[0]
    fixed = [Chapter(start_s, 0.0, first.title, first.summary), *chapters[1:]]
    return [
        Chapter(c.start, fixed[i + 1].start if i + 1 < len(fixed) else end_s, c.title, c.summary)
        for i, c in enumerate(fixed)
    ]


async def make_chapters(
    llm: ChatModel,
    segments: Sequence[Segment],
    *,
    language: str,
    model: str,
    prompt_version: str = "v1",
    block_chars: int = 12_000,
    seconds_per_chapter: float = 180.0,
    max_tokens: int = 1500,
    log: CallLog,
) -> list[Chapter]:
    prompt = load_prompt("chapters", prompt_version)
    chapters: list[Chapter] = []
    for part in blocks(segments, block_chars):
        start_s, end_s = part[0].start, part[-1].end
        expected = max(1, round((end_s - start_s) / seconds_per_chapter))
        system = prompt.template.format(
            min_chapters=max(1, expected - 1),
            max_chapters=expected + 2,
            start_s=f"{start_s:.1f}",
            end_s=f"{end_s:.1f}",
            language=language_name(language),
        )
        chapters += await _ask_json(
            llm,
            system,
            transcript_lines(part),
            partial(validate_chapters, start_s=start_s, end_s=end_s),
            model=model,
            max_tokens=max_tokens,
            log=log,
        )
    return chapters


# Summary ----------------------------------------------------------------


def validate_summary(data: dict[str, Any]) -> dict[str, Any]:
    summary = str(data["summary"]).strip()
    keywords = [str(k).strip() for k in data["keywords"] if str(k).strip()]
    if len(summary) < 40:
        raise ValueError("summary is too short")
    if not 3 <= len(keywords) <= 15:
        raise ValueError("give five to ten keywords")
    return {"summary": summary, "keywords": keywords}


async def make_summary(
    llm: ChatModel,
    chapters: Sequence[Chapter],
    *,
    language: str,
    model: str,
    prompt_version: str = "v1",
    max_tokens: int = 600,
    log: CallLog,
) -> dict[str, Any]:
    prompt = load_prompt("summary", prompt_version)
    user = "\n".join(f"[{c.start:.0f}-{c.end:.0f}] {c.title}: {c.summary}" for c in chapters)
    return await _ask_json(
        llm,
        prompt.template.format(language=language_name(language)),
        user,
        validate_summary,
        model=model,
        max_tokens=max_tokens,
        log=log,
    )


# Translation ------------------------------------------------------------


def validate_lines(data: dict[str, Any], count: int) -> list[str]:
    raw = data["lines"]
    if not isinstance(raw, list):
        raise ValueError("lines must be a list")
    by_number = {int(item["n"]): str(item["text"]).strip() for item in raw}
    missing = [n for n in range(1, count + 1) if not by_number.get(n)]
    if missing:
        raise ValueError(f"missing or empty lines: {missing[:10]}")
    if len(by_number) != count:
        raise ValueError(f"expected {count} lines, got {len(by_number)}")
    return [by_number[n] for n in range(1, count + 1)]


async def translate_cues(
    llm: ChatModel,
    cues: Sequence[Cue],
    *,
    source: str,
    target: str,
    model: str,
    prompt_version: str = "v1",
    batch: int = 40,
    max_tokens: int = 3000,
    log: CallLog,
) -> list[Cue]:
    """Translate in batches of neighbouring cues. Timing is copied, never translated."""
    prompt = load_prompt("translate", prompt_version)
    out: list[Cue] = []
    for first in range(0, len(cues), batch):
        part = cues[first : first + batch]
        system = prompt.template.format(
            source_language=language_name(source),
            target_language=language_name(target),
            count=len(part),
        )
        user = "\n".join(f"{n}. {c.text.replace(chr(10), ' / ')}" for n, c in enumerate(part, 1))
        lines = await _ask_json(
            llm,
            system,
            user,
            partial(validate_lines, count=len(part)),
            model=model,
            max_tokens=max_tokens,
            log=log,
        )
        out += [
            Cue(c.start, c.end, text.replace(" / ", "\n"))
            for c, text in zip(part, lines, strict=True)
        ]
    return out
