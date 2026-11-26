"""Versioned prompt templates.

A prompt is code: a small wording change can change behaviour. Each version is a
separate file that is never edited after release, so an eval result can always be
tied to the exact prompt that produced it.

Version v0 is a deliberately weak prompt: no grounding rule, no citation rule, no
refusal rule. It exists to prove that the eval gate fails on a bad prompt.
"""

import re
import secrets
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

from ada_llm.retrieval.search import Hit

REFUSAL = "I cannot answer that from the catalogue."
# A random marker placed in the system prompt. If it ever shows up in an answer,
# the model is leaking its instructions and the answer is withheld.
CANARY = f"ada-{secrets.token_hex(6)}"
_VERSION = re.compile(r"v\d+")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    template: str

    def system(self, *, max_sentences: int) -> str:
        return self.template.format(refusal=REFUSAL, max_sentences=max_sentences, canary=CANARY)


@lru_cache
def load_prompt(name: str, version: str) -> Prompt:
    if not _VERSION.fullmatch(version) or not name.isidentifier():
        raise ValueError(f"Bad prompt reference: {name}.{version}")
    path = resources.files("ada_llm.prompts") / f"{name}.{version}.txt"
    if not path.is_file():
        raise ValueError(f"No such prompt: {name}.{version}")
    return Prompt(name, version, path.read_text(encoding="utf-8").strip())


def format_sources(hits: list[Hit]) -> str:
    """Numbered sources. The number is what the model cites and what we map back to rows."""
    return "\n\n".join(f"[{number}] {hit.text}" for number, hit in enumerate(hits, start=1))


def user_message(question: str, hits: list[Hit]) -> str:
    return f"Sources:\n{format_sources(hits)}\n\nQuestion: {question}"
