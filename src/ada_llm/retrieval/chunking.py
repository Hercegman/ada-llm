"""Split a catalogue row into chunks for retrieval.

A chunk is the unit that gets embedded and searched. A whole 25,000 character plot
in one vector blurs every scene into an average, so a question about the ending
finds nothing. Smaller chunks keep each part of the plot findable.

Sizes are in characters, not tokens, to avoid a tokenizer dependency. English text
runs at roughly four characters per token.
"""

import re
from dataclasses import dataclass

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Strategy:
    name: str
    max_chars: int  # 0 means one chunk per row: the first `head_chars` characters
    overlap_chars: int = 0
    head_chars: int = 2000


STRATEGIES: dict[str, Strategy] = {
    strategy.name: strategy
    for strategy in (
        Strategy("head", 0),  # naive baseline: the start of the description only
        Strategy("s1200", 1200, 200),
        Strategy("s600", 600, 100),
    )
}


def header(title: str, kind: str, genres: list[str], release_year: int | None) -> str:
    """Per field type: short structured fields go into a header that every chunk
    carries, so a chunk from the middle of a plot still knows which title it is."""
    label = f"{title} ({release_year})" if release_year else title
    parts = [f"{label}, {kind}."]
    if genres:
        parts.append(f"Genres: {', '.join(genres)}.")
    return " ".join(parts)


def _pieces(text: str, max_chars: int) -> list[str]:
    """Sentences, with an over-long sentence cut on word boundaries."""
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(text.strip()):
        while len(sentence) > max_chars:
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            pieces.append(sentence[:cut])
            sentence = sentence[cut:].lstrip()
        if sentence:
            pieces.append(sentence)
    return pieces


def split_text(text: str, strategy: Strategy) -> list[str]:
    """Pack whole sentences into chunks of at most max_chars. Consecutive chunks
    share trailing sentences up to overlap_chars, so a fact on a boundary is not lost."""
    text = " ".join(text.split())
    if strategy.max_chars == 0:
        return [text[: strategy.head_chars]] if text else []
    if len(text) <= strategy.max_chars:
        return [text] if text else []
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for piece in _pieces(text, strategy.max_chars):
        if current and size + 1 + len(piece) > strategy.max_chars:
            chunks.append(" ".join(current))
            tail: list[str] = []
            tail_size = 0
            for previous in reversed(current):
                if tail_size + len(previous) + 1 > strategy.overlap_chars:
                    break
                tail.insert(0, previous)
                tail_size += len(previous) + 1
            # Drop the overlap when it would leave no room for the next sentence.
            if tail and tail_size + len(piece) > strategy.max_chars:
                tail, tail_size = [], 0
            current, size = tail, max(tail_size - 1, 0)
        size += len(piece) + (1 if current else 0)
        current.append(piece)
    if current:
        chunks.append(" ".join(current))
    return chunks


def chunk_item(
    *,
    title: str,
    kind: str,
    genres: list[str],
    release_year: int | None,
    description: str,
    strategy: Strategy,
) -> list[str]:
    """The texts to embed for one catalogue row: header plus a part of the description."""
    head = header(title, kind, genres, release_year)
    return [f"{head}\n{body}" for body in split_text(description, strategy)]
