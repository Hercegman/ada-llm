# Ada media enrichment: architecture

Last updated: 2026-12-03

## 0. Built so far (slice 1, 2026-12-03)

Speech first, vision later. The slice covers what newsroom work needs:
transcripts, chapters, summaries, subtitles and translated subtitles, plus scene
search.

| Stage | Built | Notes |
|---|---|---|
| fetch | yes | `media/sources.toml`, license manifest, reference subtitles and texts |
| probe | yes | ffprobe |
| asr | yes | faster-whisper, int8, CPU |
| subtitles | yes | SRT and WebVTT: 2 lines of 42 characters, 1 to 7 s per cue |
| translate | yes, not run | LLM, batches of 40 cues, timing copied, line count validated |
| chapters | yes, not run | LLM, JSON validated, one retry with the error |
| summary | yes, not run | LLM, summary and keywords from the chapters |
| scenes | yes | 45 to 60 s windows cut at pauses, with chapter title |
| index, search | yes, not run against the database | `media_*` tables with RLS, hybrid search |
| MCP | yes | `find_scene`, `get_chapters` |
| shots, keyframes, captions | no | next slice |

Deviations from the plan below:

- Stage state is on disk: artifacts in `data/media/<id>/artifacts/`, events in
  `runs.jsonl`. Postgres holds only what the request path reads. The cache key
  rules are as planned.
- Two stages added: `subtitles` and `translate`. Translation is scored with chrF
  against the human Croatian subtitles of Tears of Steel.
- Scene search uses its own multilingual embedding model and the `simple`
  full-text config, because the media tenant has Croatian content.

```bash
uv sync --extra media
uv run python -m ada_llm.media fetch
uv run python -m ada_llm.media run --until subtitles     # no model needed
uv run python -m ada_llm.media run                       # needs the gateway
uv run python -m ada_llm.media eval
uv run python -m ada_llm.media index --tenant media-demo
uv run python -m ada_llm.media search --tenant media-demo "robot attacks the church"
```

## 1. Why

Ada's catalogue needs real content to search, not only titles and descriptions.
This track turns public video files into searchable, timecoded text: subtitles,
chapters and descriptions of what is on screen. Ada can then answer "find the
scene where the dragon attacks" with a title, a time range and a citation.

It adds the parts of AI engineering a text-only catalogue cannot show:
speech-to-text, vision-language models, structured LLM output, a multi-stage
pipeline that has to be idempotent and observable, and retrieval over time
ranges instead of rows.

## 2. Data

Public data only. The fetch script writes a license manifest next to every file.
Media is never committed.

| Source | License | Why |
|---|---|---|
| LibriVox, Croatian recordings (Šuma Striborova) | Public domain | Croatian speech, book text on Wikisource as the WER reference |
| Wikimedia Commons, Croatian speeches (CC BY via YouTube) | CC BY 3.0 | Croatian news style speech |
| Blender open movies (Sintel, Tears of Steel, Big Buck Bunny, Spring, Charge) | CC BY | High quality, official subtitles exist for some of them, so ASR can be scored |
| Internet Archive, Prelinger Archives | Public domain | Lots of narrated speech, good for ASR and chapters |
| Internet Archive, public domain feature films | Public domain (check each item) | Long-form, real dialogue |

Start with 10 to 20 titles, under 10 hours in total. They go into their own
tenant, `media-demo`, loaded through the existing Phase 1 ingestion: a
catalogue CSV generated from the Internet Archive metadata API and the Blender
pages, so the rows and the media describe the same titles.

To verify before Phase 9 starts: license of every item, attribution text
required by CC BY, which Blender titles have official subtitle files.

## 3. Pipeline

```
 fetch  ->  probe  ->  shots  ->  keyframes  ->  ASR  ->  chapters
   |          |          |            |           |          |
 manifest  ffprobe   PySceneDetect  1 per shot  faster-    LLM, JSON
 license   duration  shot list      + every N s  whisper   schema
 sha256    streams                               segments
                                       |
                                       v
                                   captions (small VLM per keyframe)
                                       |
                                       v
                              scene documents (time windows)
                                       |
                                       v
                       chunks -> embeddings + FTS -> Ada hybrid search
```

| Stage | Tool | Output | Notes |
|---|---|---|---|
| fetch | `scripts/fetch_media.py` | media file, `license.json` | Source list in a YAML file, not in code |
| probe | ffprobe | duration, streams, fps | Reject files without audio for ASR |
| shots | PySceneDetect (content detector) | shot boundaries | Threshold tuned on two titles, written to config |
| keyframes | ffmpeg | one JPEG per shot, plus one every N seconds for long shots | Downscaled, stored as artifacts |
| ASR | faster-whisper, int8 on CPU, VAD on | segments with start, end, text, language | `small` on CPU for dev, larger model on Colab for the final run |
| chapters | LLM through the gateway | chapters: start, end, title, summary | Strict JSON schema, validated, retried once on invalid output |
| captions | small VLM (shortlist Moondream 2, SmolVLM) | one sentence per keyframe | CPU is slow, batch run on Colab is fine |
| scene docs | own code | windows of about 30 to 60 s: transcript + captions + chapter title | The retrieval unit |
| index | Ada retrieval (Phase 2) | vectors + FTS on scene docs | Same hybrid search as catalogue rows |

## 4. Design rules

- Every stage is a pure function of its inputs: `(asset sha256, stage name,
  stage config hash) -> artifact`. If the key exists, the stage is skipped.
  Re-running the pipeline after a crash does only the missing work.
- Changing a stage config (model, threshold, prompt version) changes its hash,
  so only that stage and the ones after it run again.
- Stage state lives in Postgres: `media_assets`, `media_stage_runs` (status,
  config hash, duration, tokens, cost, error). Artifacts go through the
  existing storage interface (local volume or S3).
- One CLI: `ada media run --asset <id> --until <stage>`, `ada media status`.
  Jobs run from the CLI. A queue is added only if runs need to be parallel.
- Model names, thresholds and prompt versions live in config, never in code.
- Every LLM and VLM call is traced with the existing OTel setup: stage, asset, model, tokens, cost.

## 5. Data model

```
media_assets      id, tenant_id, catalogue_row_id, source_url, license,
                  sha256, duration_s, created_at
media_stage_runs  asset_id, stage, config_hash, status, started_at,
                  finished_at, tokens_in, tokens_out, cost_usd, error
transcript_segs   asset_id, start_s, end_s, text, lang, avg_logprob
chapters          asset_id, start_s, end_s, title, summary, prompt_version
keyframes         asset_id, ts_s, shot_idx, path
captions          keyframe_id, text, model
scene_docs        asset_id, start_s, end_s, text, chapter_id
                  -> chunked and embedded by the existing retrieval layer
```

## 6. Retrieval and answers

- `scene_docs` are indexed with the same hybrid search as catalogue rows. A
  query can hit both: "a short sci-fi film with robots" hits rows, "the scene
  where the robot sees the city" hits scenes.
- Citations for scenes carry the title and the time range: `[Tears of Steel
  04:12-04:48]`.
- The demo UI opens an HTML5 player at the cited timecode.
- New MCP tools next to the existing three: `find_scene(query)`, `get_chapters(title_id)`,
  `get_transcript(title_id, start_s, end_s)`.

## 7. Evals

| What | Metric | Gold data |
|---|---|---|
| ASR | WER | Official subtitles of the Blender titles that have them |
| Shots | Boundary F1 at 0.5 s tolerance | Hand-marked boundaries on two short titles |
| Chapters | Schema validity rate, LLM judge for coverage and faithfulness to the transcript | Judge validated against 20 hand labels first |
| Captions | LLM judge with the frame, plus a sample of hand ratings | 50 keyframes |
| Scene search | Hit@k and MRR, a hit = the returned range overlaps the expected range | 40 to 60 hand-written "find the scene" queries with expected time ranges |
| Cost | Tokens and USD per media hour, per stage | From `media_stage_runs` |

The scene search gold set joins the existing gold sets, so the CI eval gate
covers it.

## 8. Hardware

Both laptops are CPU only. Rough expectations, to be measured and written to
`docs/STATUS.md`:

- faster-whisper `small` int8 on 8 threads: slower than real time is possible,
  fine for dev on short titles.
- VLM captions on CPU: seconds per frame. Final runs on a free Colab or Kaggle
  T4, artifacts downloaded back.
- Chapters: API model by default, local model as the cost comparison.

## 9. Out of scope

- Live streams, DRM, packaging (HLS/DASH). Files only.
- Face recognition or identifying real people. Captions describe scenes, not
  identities.
- Training ASR or VLM models. Ada-mini (Phase 6) stays the only fine-tune.
