"""Media enrichment (Phase 9): public video files become timecoded, searchable text.

Stages: probe, asr, chapters, summary, subtitles, translate, scenes. Each stage
is a pure function of its inputs, cached by asset hash and stage config hash.
Architecture: docs/MEDIA.md.
"""
