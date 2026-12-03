"""Speech recognition (ASR) with faster-whisper, plus ffprobe for file facts.

Whisper is an encoder-decoder model that turns audio into text with timestamps.
faster-whisper runs it on CTranslate2: int8 weights make it several times faster
on CPU. The VAD filter (voice activity detection) skips stretches without speech,
which saves time and stops the model from inventing words over music.

faster-whisper is an optional dependency: `uv sync --extra media`.
"""

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ada_llm.media.types import Segment


class ProbeError(Exception):
    pass


def probe(path: Path, *, ffprobe: str = "ffprobe") -> dict[str, Any]:
    """Duration and streams. A file without an audio stream cannot be transcribed."""
    result = subprocess.run(  # noqa: S603
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ProbeError(result.stderr.strip()[:300] or "ffprobe failed")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video = [s for s in streams if s.get("codec_type") == "video"]
    if not audio:
        raise ProbeError(f"{path.name}: no audio stream")
    return {
        "duration_s": float(data["format"]["duration"]),
        "audio_codec": audio[0].get("codec_name"),
        "audio_channels": audio[0].get("channels"),
        "video_codec": video[0].get("codec_name") if video else None,
        "width": video[0].get("width") if video else None,
        "height": video[0].get("height") if video else None,
    }


@dataclass
class Transcript:
    segments: list[Segment]
    language: str
    language_probability: float


class Transcriber(Protocol):
    model: str

    def transcribe(
        self,
        path: Path,
        *,
        language: str | None,
        progress: Callable[[float], None] | None = None,
    ) -> Transcript: ...


class WhisperTranscriber:
    def __init__(
        self,
        model: str,
        *,
        compute_type: str = "int8",
        threads: int = 0,
        beam_size: int = 5,
        vad: bool = True,
        cache_dir: str | None = None,
    ) -> None:
        from faster_whisper import WhisperModel  # optional dependency, loaded on use

        self.model = model
        self._beam_size = beam_size
        self._vad = vad
        self._whisper = WhisperModel(
            model,
            device="cpu",
            compute_type=compute_type,
            cpu_threads=threads,
            download_root=cache_dir,
        )

    def transcribe(
        self,
        path: Path,
        *,
        language: str | None,
        progress: Callable[[float], None] | None = None,
    ) -> Transcript:
        pieces, info = self._whisper.transcribe(
            str(path),
            language=language,
            beam_size=self._beam_size,
            vad_filter=self._vad,
            # Conditioning on the previous text helps fluency but lets one
            # hallucination repeat itself for minutes. Off is the safer default.
            condition_on_previous_text=False,
        )
        segments: list[Segment] = []
        for piece in pieces:  # a generator: recognition happens while iterating
            text = piece.text.strip()
            if text:
                segments.append(Segment(round(piece.start, 3), round(piece.end, 3), text))
            if progress:
                progress(piece.end)
        return Transcript(segments, info.language, round(info.language_probability, 3))
