"""Scene documents: the unit that scene search retrieves.

A single speech segment is too short to search well, a whole title too long to
cite. Segments are grouped into windows of about 30 to 60 seconds, cut at a
pause when one is near, and each window carries the title of the chapter it
falls in, so a query can match either the words spoken or the chapter topic.
When the subtitles were machine translated, the translated cues of the window
are kept next to the original words: a Croatian query then finds a scene that
was spoken in English.
"""

from collections.abc import Sequence

from ada_llm.media.types import Chapter, Cue, SceneDoc, Segment


def _chapter_for(start: float, end: float, chapters: Sequence[Chapter]) -> str:
    """The chapter that overlaps the window the most."""
    best, best_overlap = "", 0.0
    for chapter in chapters:
        overlap = min(end, chapter.end) - max(start, chapter.start)
        if overlap > best_overlap:
            best, best_overlap = chapter.title, overlap
    return best


def _translated_for(start: float, end: float, cues: Sequence[Cue]) -> str:
    """Translated cues whose midpoint falls inside the window, in order."""
    lines = [c.text.replace("\n", " ") for c in cues if start <= (c.start + c.end) / 2 <= end]
    return " ".join(" ".join(line.split()) for line in lines)


def build_scenes(
    segments: Sequence[Segment],
    chapters: Sequence[Chapter] = (),
    *,
    translations: Sequence[Sequence[Cue]] = (),
    target_s: float = 45.0,
    max_s: float = 60.0,
    pause_s: float = 1.5,
) -> list[SceneDoc]:
    """Group segments into windows. A window closes when it reaches max_s, or
    when it is past target_s and the next segment starts after a pause."""
    scenes: list[SceneDoc] = []
    window: list[Segment] = []

    def close() -> None:
        if window:
            start, end = window[0].start, max(s.end for s in window)
            text = " ".join(" ".join(s.text.split()) for s in window).strip()
            if text:
                translated = " ".join(
                    part for cues in translations if (part := _translated_for(start, end, cues))
                )
                chapter = _chapter_for(start, end, chapters)
                scenes.append(SceneDoc(start, end, text, chapter, translated))
            window.clear()

    for segment in sorted(segments, key=lambda s: s.start):
        if window:
            length_with = segment.end - window[0].start
            last_end = max(s.end for s in window)
            gap = segment.start - last_end
            long_enough = last_end - window[0].start >= target_s
            if length_with > max_s or (long_enough and gap >= pause_s):
                close()
        window.append(segment)
    close()
    return scenes


def shot_docs(
    shots: Sequence[tuple[float, float]],
    captions: Sequence[tuple[float, int, str]],
    chapters: Sequence[Chapter] = (),
) -> list[SceneDoc]:
    """One search document per keyframe caption: what is seen, on its own.

    A caption appended to a 60 s speech window is lost twice: the embedding
    model reads only the first 128 tokens, and the speech outweighs it. A long
    shot with several keyframes is split evenly between them."""
    per_shot: dict[int, list[tuple[float, str]]] = {}
    for t, shot, caption in captions:
        per_shot.setdefault(shot, []).append((t, caption))
    docs = []
    for shot, items in sorted(per_shot.items()):
        start, end = shots[shot]
        step = (end - start) / len(items)
        for i, (_, caption) in enumerate(sorted(items)):
            a, b = round(start + i * step, 3), round(start + (i + 1) * step, 3)
            docs.append(SceneDoc(a, b, caption, _chapter_for(a, b, chapters), kind="shot"))
    return docs


def scene_text(title: str, scene: SceneDoc) -> str:
    """What gets embedded and indexed for full-text search."""
    head = f"{title} | {scene.chapter}" if scene.chapter else title
    lines = [head, scene.text, scene.translated]
    return "\n".join(line for line in lines if line)
