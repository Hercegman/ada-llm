"""Media enrichment: pure stages, LLM output validation, stage cache and resume."""

import asyncio
import itertools
import json
from pathlib import Path

import pytest

from ada_llm.chat.budget import Usage
from ada_llm.chat.llm import Delta
from ada_llm.media import enrich
from ada_llm.media.asr import Transcript
from ada_llm.media.cache import ArtifactStore, RunLog, stage_key
from ada_llm.media.metrics import chrf, normalize, wer
from ada_llm.media.pipeline import Context, MediaConfig, plan, run
from ada_llm.media.scenes import build_scenes, scene_text
from ada_llm.media.sources import MediaSource, load_sources
from ada_llm.media.subtitles import cues_from_segments, parse_srt, to_srt, to_vtt, wrap
from ada_llm.media.types import Chapter, Cue, Segment, timecode

# Subtitles -------------------------------------------------------------------


def test_wrap_keeps_words_whole():
    assert wrap("one two three four", 9) == ["one two", "three", "four"]
    assert wrap("supercalifragilistic word", 5) == ["supercalifragilistic", "word"]


def test_long_segment_becomes_several_readable_cues():
    text = " ".join(["word"] * 60)  # 299 characters
    cues = cues_from_segments([Segment(10.0, 30.0, text)])
    assert len(cues) > 1
    for cue in cues:
        lines = cue.text.split("\n")
        assert len(lines) <= 2
        assert all(len(line) <= 42 for line in lines)
        assert cue.end - cue.start <= 7.0
    assert cues[0].start == 10.0
    assert all(a.end <= b.start for a, b in itertools.pairwise(cues))


def test_short_cue_stretches_into_silence_but_not_into_the_next():
    cues = cues_from_segments([Segment(0.0, 0.2, "Hi."), Segment(0.5, 2.0, "There.")])
    assert cues[0].end == pytest.approx(0.46)
    alone = cues_from_segments([Segment(0.0, 0.2, "Hi.")])
    assert alone[0].end == pytest.approx(1.0)


def test_srt_round_trip_and_vtt():
    cues = [Cue(1.5, 3.25, "Hello\nworld"), Cue(3661.0, 3662.001, "Late")]
    srt = to_srt(cues)
    assert "00:00:01,500 --> 00:00:03,250" in srt
    assert "01:01:01,000 --> 01:01:02,001" in srt
    assert parse_srt(srt) == cues
    assert to_vtt(cues).startswith("WEBVTT\n\n00:00:01.500 --> 00:00:03.250")


def test_parse_srt_tolerates_bom_crlf_tags_and_missing_numbers():
    raw = "﻿1\r\n00:00:01,000 --> 00:00:02,000\r\n<i>Hi</i> {\\an8}there\r\n\r\n"
    raw += "00:00:03,000 --> 00:00:04,5\r\nNo number\r\n\r\n2\r\nbroken line\r\n"
    assert parse_srt(raw) == [Cue(1.0, 2.0, "Hi there"), Cue(3.0, 4.5, "No number")]


def test_timecode():
    assert timecode(75.9) == "01:15"
    assert timecode(3725) == "1:02:05"


# Metrics ---------------------------------------------------------------------


def test_normalize_drops_punctuation_and_sound_tags():
    assert normalize("Hello, World! [music] (laughs) It's") == ["hello", "world", "it's"]
    assert normalize("Čovjek ŠUMA") == ["čovjek", "šuma"]


def test_wer_counts_edits():
    assert wer("the cat sat", "the cat sat").wer == 0
    result = wer("the cat sat down", "the bat sat")  # one substitution, one deletion
    assert (result.errors, result.ref_words) == (2, 4)
    assert wer("", "anything").wer == 0


def test_chrf_orders_translations():
    reference = "Ne mogu vjerovati da si se vratila."
    assert chrf(reference, reference) == pytest.approx(100.0)
    close = chrf(reference, "Ne mogu vjerovati da si se vratio.")
    far = chrf(reference, "Kiša pada cijeli dan.")
    assert close > far
    assert chrf(reference, "") == 0.0


# Scenes ----------------------------------------------------------------------


def test_scenes_close_at_a_pause_after_the_target_and_never_exceed_max():
    # 9 s segments with 1 s gaps, and one 3 s pause after the segment ending at 49 s.
    segments = [Segment(i * 10.0, i * 10.0 + 9.0, f"s{i}") for i in range(5)]
    segments += [Segment(52.0 + i * 10.0, 61.0 + i * 10.0, f"t{i}") for i in range(8)]
    scenes = build_scenes(segments, target_s=45, max_s=60, pause_s=1.5)
    assert scenes[0].end == 49.0  # closed at the pause, past the 45 s target
    assert all(s.end - s.start <= 60 for s in scenes)
    words = " ".join(s.text for s in scenes).split()
    assert len(words) == 13  # nothing dropped, nothing duplicated


def test_scene_takes_the_chapter_it_overlaps_most():
    chapters = [Chapter(0, 20, "Opening", "x"), Chapter(20, 100, "The chase", "y")]
    scenes = build_scenes([Segment(10, 40, "run")], chapters)
    assert scenes[0].chapter == "The chase"
    assert scene_text("Film", scenes[0]) == "Film | The chase\nrun"


# LLM stages ------------------------------------------------------------------


class ScriptedLLM:
    """Returns the scripted replies in order and records every request."""

    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    async def stream(self, messages, *, model, max_tokens):
        self.calls.append(list(messages))
        yield Delta(text=self.replies.pop(0))
        yield Delta(usage=Usage(100, 20, estimated=False))


SEGMENTS = [Segment(0.0, 50.0, "We open in Amsterdam."), Segment(60.0, 300.0, "Robots attack.")]


def chapters_reply(*starts: float) -> str:
    items = [{"start_s": s, "end_s": 0, "title": f"Part {s}", "summary": "Things."} for s in starts]
    return json.dumps({"chapters": items})


def test_chapters_ends_are_derived_and_the_first_starts_at_zero():
    llm = ScriptedLLM(["```json\n" + chapters_reply(3.0, 60.0) + "\n```"])
    log = enrich.CallLog()
    chapters = asyncio.run(enrich.make_chapters(llm, SEGMENTS, language="en", model="m", log=log))
    assert [(c.start, c.end) for c in chapters] == [(0.0, 60.0), (60.0, 300.0)]
    assert log.calls == 1 and log.usage.input_tokens == 100
    assert "[60.0] Robots attack." in llm.calls[0][1]["content"]
    assert "English" in llm.calls[0][0]["content"]


def test_invalid_chapters_are_sent_back_once_then_fail():
    llm = ScriptedLLM([chapters_reply(60.0, 10.0), chapters_reply(0.0, 120.0)])
    chapters = asyncio.run(
        enrich.make_chapters(llm, SEGMENTS, language="en", model="m", log=enrich.CallLog())
    )
    assert len(chapters) == 2
    assert "invalid" in llm.calls[1][-1]["content"]

    bad = ScriptedLLM(["not json", '{"chapters": []}'])
    with pytest.raises(enrich.EnrichError):
        asyncio.run(
            enrich.make_chapters(bad, SEGMENTS, language="en", model="m", log=enrich.CallLog())
        )


def test_long_transcripts_are_split_into_blocks():
    segments = [Segment(i, i + 1, "x" * 90) for i in range(50)]
    parts = enrich.blocks(segments, max_chars=1000)
    assert len(parts) == 5
    assert sum(len(p) for p in parts) == 50


def test_translation_keeps_timing_and_line_count():
    cues = [Cue(1, 2, "Hello\nthere"), Cue(3, 4, "Run!")]
    reply = json.dumps({"lines": [{"n": 2, "text": "Bježi!"}, {"n": 1, "text": "Bok / ti"}]})
    llm = ScriptedLLM([reply])
    out = asyncio.run(
        enrich.translate_cues(llm, cues, source="en", target="hr", model="m", log=enrich.CallLog())
    )
    assert out == [Cue(1, 2, "Bok\nti"), Cue(3, 4, "Bježi!")]
    assert "1. Hello / there" in llm.calls[0][1]["content"]
    with pytest.raises(ValueError, match="missing"):
        enrich.validate_lines({"lines": [{"n": 1, "text": "a"}]}, 2)


def test_summary_validation():
    good = {"summary": "A long enough summary of the film for a viewer.", "keywords": list("abcde")}
    assert enrich.validate_summary(good)["keywords"] == list("abcde")
    with pytest.raises(ValueError):
        enrich.validate_summary({"summary": "short", "keywords": list("abcde")})


# Cache and pipeline ----------------------------------------------------------


def test_stage_key_changes_with_config_and_upstream():
    base = stage_key("sha", "asr", {"model": "small"}, {"probe": "k1"})
    assert base == stage_key("sha", "asr", {"model": "small"}, {"probe": "k1"})
    assert base != stage_key("sha", "asr", {"model": "turbo"}, {"probe": "k1"})
    assert base != stage_key("sha", "asr", {"model": "small"}, {"probe": "k2"})


def test_scenes_carry_the_translation_of_their_own_window():
    segments = [Segment(0, 30, "countdown starts"), Segment(70, 90, "abort")]
    cues = [Cue(5, 8, "odbrojavanje\npočinje"), Cue(72, 75, "prekid")]
    scenes = build_scenes(segments, translations=[cues], target_s=20, max_s=60)
    assert [s.translated for s in scenes] == ["odbrojavanje počinje", "prekid"]
    assert scene_text("Film", scenes[0]).endswith("countdown starts\nodbrojavanje počinje")


def test_plan_pulls_in_dependencies_in_order():
    assert plan(["summary"]) == ["probe", "asr", "chapters", "summary"]
    assert plan(["translate", "scenes"]) == [
        "probe",
        "asr",
        "subtitles",
        "translate",
        "chapters",
        "shots",
        "keyframes",
        "captions",
        "scenes",
    ]
    with pytest.raises(ValueError):
        plan(["nope"])


class FakeTranscriber:
    model = "fake"
    calls = 0

    def transcribe(self, path, *, language, progress=None):
        FakeTranscriber.calls += 1
        return Transcript(list(SEGMENTS), language or "en", 0.99)


def make_ctx(tmp_path: Path, llm, config: MediaConfig | None = None) -> Context:
    source = MediaSource("film", "Film", "en", "p", "u", "CC BY", "x")
    return Context(
        source=source,
        sha256="abc",
        media=tmp_path / "media.mov",
        out_dir=tmp_path / "film" / "out",
        config=config or MediaConfig(),
        transcriber=FakeTranscriber,
        llm=llm,
        log=lambda _: None,
    )


@pytest.fixture
def no_probe(monkeypatch):
    monkeypatch.setattr("ada_llm.media.pipeline.probe", lambda path: {"duration_s": 300.0})


def summary_reply() -> str:
    return json.dumps(
        {
            "summary": "Robots attack Amsterdam and people fight back.",
            "keywords": ["robots", "Amsterdam", "science fiction"],
        }
    )


def test_pipeline_runs_once_then_resumes_from_cache(tmp_path, no_probe):
    FakeTranscriber.calls = 0
    store, runs = ArtifactStore(tmp_path), RunLog(tmp_path)
    translation = json.dumps(
        {
            "lines": [
                {"n": 1, "text": "Počinjemo u Amsterdamu."},
                {"n": 2, "text": "Roboti napadaju."},
            ]
        }
    )
    llm = ScriptedLLM([translation, chapters_reply(0.0, 60.0), summary_reply()])
    ctx = make_ctx(tmp_path, llm)
    data, results = asyncio.run(run(ctx, store, runs, ["translate", "summary", "scenes"]))
    assert {r.status for r in results} == {"done"}
    assert data["summary"]["keywords"][0] == "robots"
    assert (tmp_path / "film" / "out" / "asr.en.srt").exists()
    assert "Roboti napadaju." in (tmp_path / "film" / "out" / "mt.hr.srt").read_text()
    assert data["scenes"][0]["chapter"] == "Part 0.0"

    # Second run: nothing is recomputed, no model is called.
    _, again = asyncio.run(
        run(make_ctx(tmp_path, ScriptedLLM([])), store, runs, ["translate", "summary", "scenes"])
    )
    assert {r.status for r in again} == {"cached"}
    assert FakeTranscriber.calls == 1
    assert runs.latest("film")["summary"]["status"] == "done"


def test_a_new_prompt_version_reruns_only_that_branch(tmp_path, no_probe):
    store, runs = ArtifactStore(tmp_path), RunLog(tmp_path)
    asyncio.run(
        run(
            make_ctx(tmp_path, ScriptedLLM([chapters_reply(0.0, 60.0)])),
            store,
            runs,
            ["chapters", "subtitles"],
        )
    )
    changed = MediaConfig(chapters_prompt="v1", llm_model="other")
    llm = ScriptedLLM([chapters_reply(0.0, 100.0)])
    _, results = asyncio.run(
        run(make_ctx(tmp_path, llm, changed), store, runs, ["chapters", "subtitles"])
    )
    status = {r.stage: r.status for r in results}
    assert status == {"probe": "cached", "asr": "cached", "subtitles": "cached", "chapters": "done"}


def test_a_failed_stage_is_logged_and_earlier_stages_stay_cached(tmp_path, no_probe):
    store, runs = ArtifactStore(tmp_path), RunLog(tmp_path)
    with pytest.raises(RuntimeError, match="needs a model"):
        asyncio.run(run(make_ctx(tmp_path, None), store, runs, ["chapters"]))
    assert runs.latest("film")["chapters"]["status"] == "failed"
    _, results = asyncio.run(
        run(make_ctx(tmp_path, ScriptedLLM([chapters_reply(0.0)])), store, runs, ["chapters"])
    )
    assert [r.status for r in results] == ["cached", "cached", "done"]


# Sources ---------------------------------------------------------------------


def test_sources_file_in_the_repo_is_valid():
    sources = load_sources(Path(__file__).parent.parent / "media" / "sources.toml")
    assert sources and all(s.license and s.attribution for s in sources)


def test_sources_reject_duplicates_and_missing_license(tmp_path):
    item = (
        '[[item]]\nid="a"\ntitle="A"\nlanguage="en"\npage_url="p"\nmedia_url="u"\n'
        'license="CC BY"\nattribution="x"\n'
    )
    path = tmp_path / "s.toml"
    path.write_text(item + item)
    with pytest.raises(ValueError, match="duplicate"):
        load_sources(path)
    path.write_text(item.replace('license="CC BY"', 'license=""'))
    with pytest.raises(ValueError, match="license"):
        load_sources(path)


def test_wikitext_to_plain():
    from ada_llm.media.wikitext import to_plain

    raw = (
        "{{zaglavlje|naslov=Šuma {{x|y}}}}\n== Naslov ==\n"
        "Zašao neki [[momak|momak]] u ''šumu''.<ref>bilješka</ref>\n"
        "[[Kategorija:Bajke]]\n{|\n| tablica\n|}\nKraj &amp; to."
    )
    assert to_plain(raw) == "Zašao neki momak u šumu.\nKraj & to."


def test_search_eval_counts_a_hit_only_in_the_right_title_and_time():
    from ada_llm.media.search_eval import GoldQuery, first_relevant, summarize

    gold = GoldQuery("m1", "cross", "q", "film", 50.0, 63.0)
    assert first_relevant(gold, [("other", 50, 63), ("film", 0, 45), ("film", 45, 60)]) == 3
    assert first_relevant(gold, [("film", 0, 50)]) is None  # touching is not overlapping
    scores = summarize({"a": ("cross", 1), "b": ("cross", 2), "c": ("lexical", None)}, 5)
    assert scores["all"] == {"n": 3, "hit@1": 0.333, "hit@5": 0.667, "mrr@5": 0.5}
    assert scores["cross"]["mrr@5"] == 0.75


def test_viewer_serves_subtitles_as_vtt_and_refuses_unknown_items(tmp_path):
    from starlette.testclient import TestClient

    from ada_llm.config import Settings
    from ada_llm.media.viewer import build_app

    sources = tmp_path / "sources.toml"
    sources.write_text(
        '[[item]]\nid = "film"\ntitle = "Film"\nlanguage = "en"\npage_url = "p"\n'
        'media_url = "https://example.org/film.mp4"\nlicense = "CC BY"\nattribution = "x"\n'
    )
    out = tmp_path / "media" / "film" / "out"
    out.mkdir(parents=True)
    (out / "mt.hr.srt").write_text("1\n00:00:01,000 --> 00:00:02,500\nBok\n", encoding="utf-8")
    settings = Settings(media_dir=str(tmp_path / "media"), media_sources=str(sources))
    client = TestClient(build_app(settings, "t", MediaConfig()))
    vtt = client.get("/subs/film/mt.hr.vtt")
    assert vtt.status_code == 200
    assert vtt.text.startswith("WEBVTT") and "00:00:01.000 --> 00:00:02.500" in vtt.text
    assert client.get("/subs/film/xx.hr.vtt").status_code == 404
    assert client.get("/media/../../etc/passwd").status_code == 404
    assert client.get("/media/nope").status_code == 404
    assert client.get("/api/items").json() == []  # not fetched yet: left out


def test_cuts_closer_than_the_minimum_are_not_new_shots():
    from ada_llm.media.visual import Shot, shots_from_cuts

    shots = shots_from_cuts([5.0, 5.4, 20.0, 29.6], 30.0, 1.0)
    assert shots == [Shot(0.0, 5.0), Shot(5.0, 20.0), Shot(20.0, 30.0)]


def test_long_shots_get_a_keyframe_every_interval():
    from ada_llm.media.visual import Shot, keyframe_times

    times = keyframe_times([Shot(0, 10), Shot(10, 100)], every_s=30)
    assert times == [(5.0, 0), (25.0, 1), (55.0, 1), (85.0, 1)]


def test_captions_need_every_language_and_the_right_numbering():
    from ada_llm.media.visual import validate_captions

    ok = {"captions": [{"n": 1, "en": "A robot.", "hr": "Robot."}]}
    assert validate_captions(ok, count=1, languages=["en", "hr"]) == [
        {"en": "A robot.", "hr": "Robot."}
    ]
    with pytest.raises(ValueError):
        validate_captions(
            {"captions": [{"n": 1, "en": "A robot."}]}, count=1, languages=["en", "hr"]
        )
    with pytest.raises(ValueError):
        validate_captions(
            {"captions": [{"n": 2, "en": "x", "hr": "y"}]}, count=1, languages=["en", "hr"]
        )


def test_every_captioned_keyframe_becomes_its_own_shot_doc():
    from ada_llm.media.scenes import shot_docs

    chapters = [Chapter(0, 100, "Attack", "")]
    docs = shot_docs(
        [(0, 10), (10, 100)], [(5, 0, "a sniper"), (25, 1, "a robot"), (55, 1, "smoke")], chapters
    )
    assert [(d.start, d.end, d.text, d.kind) for d in docs] == [
        (0, 10, "a sniper", "shot"),
        (10, 55, "a robot", "shot"),
        (55, 100, "smoke", "shot"),
    ]
    assert scene_text("Film", docs[0]) == "Film | Attack\na sniper"
