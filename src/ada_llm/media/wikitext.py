"""Plain text from MediaWiki markup, good enough for a word error rate reference.

Templates, references, tables, files and categories are dropped. Links keep
their visible text. This is not a full parser: it handles what book pages on
Wikisource use.
"""

import html
import re

_TAGS_WITH_BODY = re.compile(r"<(ref|noinclude|math|gallery)[^>]*>.*?</\1>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_FILE_LINK = re.compile(r"\[\[(?:File|Datoteka|Slika|Image|Category|Kategorija):[^\]]*\]\]", re.I)
_LINK = re.compile(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]")
_EXTERNAL = re.compile(r"\[(?:https?://\S+)\s*([^\]]*)\]")
_HEADING = re.compile(r"^=+.*?=+\s*$", re.M)


def _drop_templates(text: str) -> str:
    """Remove {{...}} and {|...|} blocks, which can nest."""
    out: list[str] = []
    depth = 0
    i = 0
    while i < len(text):
        pair = text[i : i + 2]
        if pair in ("{{", "{|"):
            depth += 1
            i += 2
        elif depth and pair in ("}}", "|}"):
            depth -= 1
            i += 2
        else:
            if not depth:
                out.append(text[i])
            i += 1
    return "".join(out)


def to_plain(wikitext: str) -> str:
    text = _TAGS_WITH_BODY.sub(" ", wikitext)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = _drop_templates(text)
    text = _FILE_LINK.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    text = _EXTERNAL.sub(r"\1", text)
    text = _HEADING.sub(" ", text)
    text = _TAG.sub(" ", text)
    text = re.sub(r"'{2,}", "", text)
    text = html.unescape(text)
    lines = [line.strip(" :*#;") for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()
