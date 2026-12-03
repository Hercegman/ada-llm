r"""Run the media stages for one item, in order, reusing cached results.

    probe -> asr -> subtitles -> translate
              \-> chapters -> summary
          \-> shots -> keyframes -> captions
    scenes (asr + chapters + translate, plus one doc per captioned shot)

The stage graph is small and fixed, so it is plain data, not a workflow engine.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ada_llm.chat.llm import ChatModel
from ada_llm.media import enrich, visual
from ada_llm.media.asr import Transcriber, probe
from ada_llm.media.cache import Artifact, ArtifactStore, RunLog, stage_key
from ada_llm.media.fetch import media_path
from ada_llm.media.scenes import build_scenes, shot_docs
from ada_llm.media.sources import MediaSource
from ada_llm.media.subtitles import CueRules, cues_from_segments, to_srt, to_vtt
from ada_llm.media.types import chapters_from, cues_from, dump, segments_from

DEPENDS: dict[str, tuple[str, ...]] = {
    "probe": (),
    "asr": ("probe",),
    "subtitles": ("asr",),
    "translate": ("subtitles",),
    "chapters": ("asr",),
    "summary": ("chapters",),
    "shots": ("probe",),
    "keyframes": ("shots",),
    "captions": ("keyframes", "asr"),
    "scenes": ("asr", "chapters", "translate", "shots", "captions"),
}
STAGES = tuple(DEPENDS)
LLM_STAGES = {"chapters", "summary", "translate"}


@dataclass
class MediaConfig:
    asr_model: str = "large-v3-turbo"
    asr_beam_size: int = 5
    asr_vad: bool = False
    llm_model: str = "api"
    chapters_prompt: str = "v1"
    summary_prompt: str = "v1"
    translate_prompt: str = "v1"
    translate_to: tuple[str, ...] = ("hr",)
    shot_threshold: float = 0.3
    shot_min_s: float = 1.0
    keyframe_every_s: float = 30.0
    keyframe_width: int = 512
    captions_prompt: str = "v1"
    scene_target_s: float = 45.0
    scene_max_s: float = 60.0
    cue_rules: CueRules = field(default_factory=CueRules)

    def caption_languages(self, language: str) -> list[str]:
        """Captions are written in the spoken language and every translation target."""
        return list(dict.fromkeys([language, *self.translate_to]))

    def for_stage(self, stage: str, language: str) -> dict[str, Any]:
        """Only what changes a stage's output goes into its cache key."""
        return {
            "probe": {"v": 1},
            "asr": {
                "model": self.asr_model,
                "beam": self.asr_beam_size,
                "vad": self.asr_vad,
                "language": language,
            },
            "subtitles": {"rules": self.cue_rules.__dict__},
            "translate": {
                "model": self.llm_model,
                "prompt": self.translate_prompt,
                "to": list(self.translate_to),
            },
            "chapters": {"model": self.llm_model, "prompt": self.chapters_prompt},
            "summary": {"model": self.llm_model, "prompt": self.summary_prompt},
            "shots": {"threshold": self.shot_threshold, "min_s": self.shot_min_s},
            "keyframes": {"every_s": self.keyframe_every_s, "width": self.keyframe_width},
            "captions": {
                "model": self.llm_model,
                "prompt": self.captions_prompt,
                "languages": self.caption_languages(language),
            },
            "scenes": {"target_s": self.scene_target_s, "max_s": self.scene_max_s},
        }[stage]


@dataclass
class Context:
    source: MediaSource
    sha256: str
    media: Path
    out_dir: Path
    config: MediaConfig
    transcriber: Callable[[], Transcriber]
    llm: ChatModel | None
    log: Callable[[str], None] = print


StageFn = Callable[[Context, dict[str, Any]], Awaitable[tuple[Any, dict[str, Any]]]]


async def _probe(ctx: Context, _: dict[str, Any]):
    return await asyncio.to_thread(probe, ctx.media), {}


async def _asr(ctx: Context, inputs: dict[str, Any]):
    duration = inputs["probe"]["duration_s"]
    last = [0.0]

    def progress(position: float) -> None:
        if position - last[0] >= 60:
            last[0] = position
            ctx.log(f"  asr {position / duration:4.0%}")

    transcriber = await asyncio.to_thread(ctx.transcriber)
    result = await asyncio.to_thread(
        transcriber.transcribe, ctx.media, language=ctx.source.language, progress=progress
    )
    data = {"language": result.language, "segments": dump(result.segments)}
    return data, {"language_probability": result.language_probability}


async def _subtitles(ctx: Context, inputs: dict[str, Any]):
    segments = segments_from(inputs["asr"]["segments"])
    cues = cues_from_segments(segments, ctx.config.cue_rules)
    lang = inputs["asr"]["language"]
    ctx.out_dir.mkdir(parents=True, exist_ok=True)
    (ctx.out_dir / f"asr.{lang}.srt").write_text(to_srt(cues), encoding="utf-8")
    (ctx.out_dir / f"asr.{lang}.vtt").write_text(to_vtt(cues), encoding="utf-8")
    return {"language": lang, "cues": dump(cues)}, {}


def _need_llm(ctx: Context) -> ChatModel:
    if ctx.llm is None:
        raise RuntimeError("this stage needs a model: start the gateway (make llm)")
    return ctx.llm


async def _translate(ctx: Context, inputs: dict[str, Any]):
    llm = _need_llm(ctx)
    cues = cues_from(inputs["subtitles"]["cues"])
    source = inputs["subtitles"]["language"]
    calls = enrich.CallLog()
    data: dict[str, Any] = {}
    for target in ctx.config.translate_to:
        if target == source:
            continue
        translated = await enrich.translate_cues(
            llm,
            cues,
            source=source,
            target=target,
            model=ctx.config.llm_model,
            prompt_version=ctx.config.translate_prompt,
            log=calls,
        )
        (ctx.out_dir / f"mt.{target}.srt").write_text(to_srt(translated), encoding="utf-8")
        data[target] = dump(translated)
    return data, _usage(calls)


async def _chapters(ctx: Context, inputs: dict[str, Any]):
    llm = _need_llm(ctx)
    calls = enrich.CallLog()
    chapters = await enrich.make_chapters(
        llm,
        segments_from(inputs["asr"]["segments"]),
        language=inputs["asr"]["language"],
        model=ctx.config.llm_model,
        prompt_version=ctx.config.chapters_prompt,
        log=calls,
    )
    return dump(chapters), _usage(calls)


async def _summary(ctx: Context, inputs: dict[str, Any]):
    llm = _need_llm(ctx)
    calls = enrich.CallLog()
    data = await enrich.make_summary(
        llm,
        chapters_from(inputs["chapters"]),
        language=ctx.source.language,
        model=ctx.config.llm_model,
        prompt_version=ctx.config.summary_prompt,
        log=calls,
    )
    return data, _usage(calls)


# Audio only files may carry cover art as a still image "video" stream.
STILL_CODECS = {None, "mjpeg", "png", "bmp", "gif"}


async def _shots(ctx: Context, inputs: dict[str, Any]):
    info = inputs["probe"]
    if info.get("video_codec") in STILL_CODECS:
        return [], {"video": False}
    shots = await asyncio.to_thread(
        visual.detect_shots,
        ctx.media,
        info["duration_s"],
        threshold=ctx.config.shot_threshold,
        min_shot_s=ctx.config.shot_min_s,
    )
    return dump(shots), {"shots": len(shots)}


def keyframe_dir(ctx: Context) -> Path:
    return ctx.out_dir.parent / "keyframes"


async def _keyframes(ctx: Context, inputs: dict[str, Any]):
    shots = [visual.Shot(s["start"], s["end"]) for s in inputs["shots"]]
    times = visual.keyframe_times(shots, ctx.config.keyframe_every_s)
    frames = await asyncio.to_thread(
        visual.extract_keyframes,
        ctx.media,
        times,
        keyframe_dir(ctx),
        width=ctx.config.keyframe_width,
    )
    return dump(frames), {"keyframes": len(frames)}


async def _captions(ctx: Context, inputs: dict[str, Any]):
    frames = [visual.Keyframe(f["t"], f["shot"], f["file"]) for f in inputs["keyframes"]]
    if not frames:
        return [], {}
    llm = _need_llm(ctx)
    calls = enrich.CallLog()
    captions = await visual.caption_keyframes(
        llm,
        frames,
        keyframe_dir(ctx),
        languages=ctx.config.caption_languages(inputs["asr"]["language"]),
        model=ctx.config.llm_model,
        prompt_version=ctx.config.captions_prompt,
        log=calls,
    )
    return captions, _usage(calls)


async def _scenes(ctx: Context, inputs: dict[str, Any]):
    chapters = chapters_from(inputs["chapters"])
    scenes = build_scenes(
        segments_from(inputs["asr"]["segments"]),
        chapters,
        translations=[cues_from(rows) for rows in inputs["translate"].values()],
        target_s=ctx.config.scene_target_s,
        max_s=ctx.config.scene_max_s,
    )
    meta = ("t", "shot", "file")
    shots = shot_docs(
        [(s["start"], s["end"]) for s in inputs["shots"]],
        [
            (c["t"], c["shot"], " / ".join(v for k, v in c.items() if k not in meta))
            for c in inputs["captions"]
        ],
        chapters,
    )
    return dump(scenes + shots), {"speech": len(scenes), "shots": len(shots)}


def _usage(calls: enrich.CallLog) -> dict[str, Any]:
    return {
        "llm_calls": calls.calls,
        "tokens_in": calls.usage.input_tokens,
        "tokens_out": calls.usage.output_tokens,
    }


RUNNERS: dict[str, StageFn] = {
    "probe": _probe,
    "asr": _asr,
    "subtitles": _subtitles,
    "translate": _translate,
    "chapters": _chapters,
    "summary": _summary,
    "shots": _shots,
    "keyframes": _keyframes,
    "captions": _captions,
    "scenes": _scenes,
}


def plan(targets: list[str]) -> list[str]:
    """The targets and everything they read from, in run order."""
    needed: set[str] = set()

    def visit(stage: str) -> None:
        if stage not in DEPENDS:
            raise ValueError(f"unknown stage {stage!r}. Known: {', '.join(STAGES)}")
        if stage not in needed:
            needed.add(stage)
            for parent in DEPENDS[stage]:
                visit(parent)

    for target in targets:
        visit(target)
    return [stage for stage in STAGES if stage in needed]


@dataclass
class StageResult:
    stage: str
    status: str  # cached, done
    seconds: float
    meta: dict[str, Any]
    key: str = ""


async def run(
    ctx: Context,
    store: ArtifactStore,
    runs: RunLog,
    targets: list[str],
    *,
    force: tuple[str, ...] = (),
) -> tuple[dict[str, Any], list[StageResult]]:
    """Run what is missing. Returns the data of every planned stage."""
    asset = ctx.source.id
    data: dict[str, Any] = {}
    keys: dict[str, str] = {}
    results: list[StageResult] = []
    for stage in plan(targets):
        config = ctx.config.for_stage(stage, ctx.source.language)
        upstream = {parent: keys[parent] for parent in DEPENDS[stage]}
        key = stage_key(ctx.sha256, stage, config, upstream)
        keys[stage] = key
        cached = None if stage in force else store.get(asset, stage, key)
        if cached is not None:
            data[stage] = cached.data
            results.append(StageResult(stage, "cached", 0.0, cached.meta, key))
            continue
        ctx.log(f"{asset}: {stage} ...")
        runs.write(asset, stage, "started", key=key[:16], config=config)
        started = time.monotonic()
        try:
            output, meta = await RUNNERS[stage](
                ctx, {parent: data[parent] for parent in DEPENDS[stage]}
            )
        except Exception as exc:
            runs.write(asset, stage, "failed", key=key[:16], error=str(exc)[:300])
            raise
        seconds = round(time.monotonic() - started, 2)
        meta = {**meta, "seconds": seconds, "config": config}
        store.put(asset, Artifact(stage, key, output, meta))
        runs.write(asset, stage, "done", key=key[:16], seconds=seconds, **_counts(meta))
        data[stage] = output
        results.append(StageResult(stage, "done", seconds, meta, key))
    return data, results


def _counts(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: meta[k] for k in ("llm_calls", "tokens_in", "tokens_out") if k in meta}


def context_for(
    source: MediaSource,
    root: Path,
    config: MediaConfig,
    *,
    transcriber: Callable[[], Transcriber],
    llm: ChatModel | None,
    log: Callable[[str], None] = print,
) -> Context:
    """Build a run context from a fetched item. The sha256 comes from its manifest."""
    manifest_path = root / source.id / "license.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"{source.id} is not fetched: run `fetch` first")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return Context(
        source=source,
        sha256=manifest["sha256"],
        media=media_path(root, source),
        out_dir=root / source.id / "out",
        config=config,
        transcriber=transcriber,
        llm=llm,
        log=log,
    )
