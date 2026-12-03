"""Quality metrics for media stages.

WER (word error rate): substitutions + deletions + insertions needed to turn the
recognised words into the reference words, divided by the number of reference
words. 0 is perfect. It can exceed 1 when the output has many extra words.

chrF: character n-gram F-score between a translation and a human reference.
It works better than word overlap for languages with rich inflection, such as
Croatian, where one word has many forms. 0 to 100, higher is better.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

_PUNCT = re.compile(r"[^\w\s']|_", re.UNICODE)


def normalize(text: str) -> list[str]:
    """Lowercase, drop punctuation and sound tags like [music], split into words."""
    text = unicodedata.normalize("NFC", text).lower()
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text)
    text = text.replace("\u2019", "'")  # typographic apostrophe
    return _PUNCT.sub(" ", text).split()


def edit_distance(ref: Sequence[str], hyp: Sequence[str]) -> int:
    previous = list(range(len(hyp) + 1))
    for i, ref_word in enumerate(ref, start=1):
        current = [i]
        for j, hyp_word in enumerate(hyp, start=1):
            current.append(
                min(
                    previous[j] + 1,  # deletion
                    current[j - 1] + 1,  # insertion
                    previous[j - 1] + (ref_word != hyp_word),  # substitution
                )
            )
        previous = current
    return previous[-1]


@dataclass(frozen=True)
class WerResult:
    errors: int
    ref_words: int
    hyp_words: int

    @property
    def wer(self) -> float:
        return self.errors / self.ref_words if self.ref_words else 0.0


def wer(reference: str, hypothesis: str) -> WerResult:
    ref, hyp = normalize(reference), normalize(hypothesis)
    return WerResult(edit_distance(ref, hyp), len(ref), len(hyp))


def _ngrams(text: str, n: int) -> Counter[str]:
    chars = re.sub(r"\s+", "", unicodedata.normalize("NFC", text))
    return Counter(chars[i : i + n] for i in range(len(chars) - n + 1))


def chrf(reference: str, hypothesis: str, *, max_n: int = 6, beta: float = 2.0) -> float:
    """Corpus chrF, averaged over n-gram orders 1..max_n, as in sacreBLEU's default."""
    precisions: list[float] = []
    recalls: list[float] = []
    for n in range(1, max_n + 1):
        ref, hyp = _ngrams(reference, n), _ngrams(hypothesis, n)
        if not ref or not hyp:
            continue
        overlap = sum((ref & hyp).values())
        precisions.append(overlap / sum(hyp.values()))
        recalls.append(overlap / sum(ref.values()))
    if not precisions:
        return 0.0
    precision = sum(precisions) / len(precisions)
    recall = sum(recalls) / len(recalls)
    if precision + recall == 0:
        return 0.0
    factor = beta * beta
    return 100 * (1 + factor) * precision * recall / (factor * precision + recall)
