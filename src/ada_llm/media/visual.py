"""What is seen: shot boundaries, one keyframe per shot, a caption per keyframe.

Shots come from ffmpeg's scene change score: a frame whose content differs
from the previous one by more than the threshold starts a new shot. A static
camera (a speech) gives few long shots, so long shots get an extra keyframe
every `every_s` seconds. Captions come from a vision model through the gateway,
in every language the title is searched in.
"""

import base64
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from ada_llm.chat.llm import ChatModel
from ada_llm.chat.prompts import load_prompt
from ada_llm.media.enrich import CallLog, _ask_json, language_name


class VisualError(Exception):
    """ffmpeg could not read the video."""


@dataclass(frozen=True)
class Shot:
    start: float
    end: float


@dataclass(frozen=True)
class Keyframe:
    t: float
    shot: int
    file: str  # name inside the keyframe folder


_PTS = re.compile(r"pts_time:([0-9.]+)")


def detect_shots(
    path: Path,
    duration: float,
    *,
    threshold: float = 0.3,
    min_shot_s: float = 1.0,
    ffmpeg: str = "ffmpeg",
) -> list[Shot]:
    """Shot boundaries from the scene change score, on a 320 px copy for speed."""
    result = subprocess.run(  # noqa: S603
        [
            ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-an",
            "-vf", f"scale=320:-2,select='gt(scene,{threshold})',showinfo",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise VisualError(result.stderr.strip()[-300:] or "ffmpeg failed")
    return shots_from_cuts([float(t) for t in _PTS.findall(result.stderr)], duration, min_shot_s)


def shots_from_cuts(cuts: Sequence[float], duration: float, min_shot_s: float) -> list[Shot]:
    """Turn cut times into shots. A cut closer than min_shot_s to the previous
    one is a flash or fast motion, not a new shot, and is dropped."""
    starts = [0.0]
    for cut in sorted(cuts):
        if cut - starts[-1] >= min_shot_s and duration - cut >= min_shot_s:
            starts.append(cut)
    ends = [*starts[1:], duration]
    return [Shot(round(a, 3), round(b, 3)) for a, b in zip(starts, ends, strict=True)]


def keyframe_times(shots: Sequence[Shot], every_s: float) -> list[tuple[float, int]]:
    """(time, shot index): the middle of each shot, plus one every `every_s`
    inside shots that are longer than that."""
    out = []
    for index, shot in enumerate(shots):
        length = shot.end - shot.start
        count = max(1, int(length // every_s))
        step = length / count
        out += [(round(shot.start + step * (i + 0.5), 3), index) for i in range(count)]
    return out


def extract_keyframes(
    path: Path,
    times: Sequence[tuple[float, int]],
    folder: Path,
    *,
    width: int = 512,
    ffmpeg: str = "ffmpeg",
) -> list[Keyframe]:
    """One JPEG per time. Existing files are kept, so a rerun is cheap."""
    folder.mkdir(parents=True, exist_ok=True)
    frames = []
    for t, shot in times:
        name = f"kf_{int(t * 1000):08d}.jpg"
        target = folder / name
        if not target.exists():
            partial_file = folder / f".{name}"
            result = subprocess.run(  # noqa: S603
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}",
                    "-i", str(path), "-frames:v", "1", "-vf", f"scale={width}:-2",
                    "-q:v", "4", "-f", "image2", str(partial_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )  # fmt: skip
            if result.returncode != 0 or not partial_file.exists():
                raise VisualError(f"keyframe at {t:.1f}s: {result.stderr.strip()[:200]}")
            partial_file.replace(target)
        frames.append(Keyframe(t, shot, name))
    return frames


def validate_captions(data: dict[str, Any], *, count: int, languages: Sequence[str]) -> list:
    items = data["captions"]
    if not isinstance(items, list) or len(items) != count:
        raise ValueError(f"expected {count} captions, got {len(items) if items else 0}")
    out = []
    for expected, item in enumerate(items, 1):
        if item.get("n") != expected:
            raise ValueError(f"caption {expected} is numbered {item.get('n')}")
        texts = {lang: " ".join(str(item.get(lang, "")).split()) for lang in languages}
        if not all(texts.values()):
            raise ValueError(f"caption {expected} lacks a language: {sorted(languages)}")
        out.append(texts)
    return out


def _image_part(path: Path) -> dict[str, Any]:
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}


async def caption_keyframes(
    llm: ChatModel,
    frames: Sequence[Keyframe],
    folder: Path,
    *,
    languages: Sequence[str],
    model: str,
    prompt_version: str = "v1",
    batch: int = 8,
    max_tokens: int = 1500,
    log: CallLog,
) -> list[dict[str, Any]]:
    """One short caption per keyframe in each language. Frames go in batches,
    numbered in order, so the model also sees what came just before."""
    prompt = load_prompt("captions", prompt_version)
    out: list[dict[str, Any]] = []
    for first in range(0, len(frames), batch):
        part = frames[first : first + batch]
        system = prompt.template.format(
            count=len(part),
            languages=", ".join(f"{code} ({language_name(code)})" for code in languages),
            example=", ".join(f'"{code}": "..."' for code in languages),
        )
        content: list[dict[str, Any]] = []
        for n, frame in enumerate(part, 1):
            content.append({"type": "text", "text": f"Frame {n}, at {frame.t:.0f} s:"})
            content.append(_image_part(folder / frame.file))
        texts = await _ask_json(
            llm,
            system,
            content,
            partial(validate_captions, count=len(part), languages=languages),
            model=model,
            max_tokens=max_tokens,
            log=log,
        )
        out += [
            {"t": f.t, "shot": f.shot, "file": f.file, **t}
            for f, t in zip(part, texts, strict=True)
        ]
    return out
