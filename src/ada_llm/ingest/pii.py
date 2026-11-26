"""PII detection and scrubbing, applied before a row is stored or embedded.

PII (personally identifiable information) is data that points at a real person:
an email address, a phone number, a bank account. Once such text is embedded or sent
to a model it cannot be pulled back, so it is replaced with a placeholder first.

Detection here is pattern based and tuned for precision. Catalogue text is full of
character and actor names, which belong there, so a name recognizer would destroy
the data. Numbers are confirmed with a checksum where one exists.
"""

import re
from collections import Counter
from collections.abc import Callable

from ada_llm.ingest.schema import CatalogueRow

SCRUBBED_FIELDS = ("title", "description")

_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?!\w)")
_IBAN = re.compile(
    r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?(?!\w)", re.IGNORECASE
)
_CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
# The lookbehinds keep ISBNs out: "ISBN 0813513413" and "978-0195167290" are not phones.
_PHONE = re.compile(
    r"(?<![\w+-])(?<!ISBN )(?<!ISBN: )(?<!ISBN-10 )(?<!ISBN-10: )(?:"
    r"\+\d{1,3}[ .-]?(?:\(\d{1,4}\)|\d{1,4})(?:[ .-]?\d{2,4}){2,4}"  # +385 91 234 5678
    r"|\(\d{3}\) ?\d{3}[ .-]\d{4}"  # (212) 555-0142
    r"|\d{3}[.-]\d{3}[.-]\d{4}"  # 212-555-0142
    r"|0\d{1,3}[ /.-]\d{3}[ .-]?\d{3,4}"  # 091 234 5678
    r"|0\d{8,10}"  # 0912345678
    r")(?![\w-])"
)


def _luhn_ok(digits: str) -> bool:
    """Checksum used by payment cards. Filters out ordinary long numbers."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        digit = int(char)
        if index % 2:
            digit = digit * 2 - 9 if digit > 4 else digit * 2
        total += digit
    return total % 10 == 0


def _iban_ok(compact: str) -> bool:
    """ISO 13616 check: move four characters to the end, letters to numbers, mod 97."""
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = (compact[4:] + compact[:4]).upper()
    return int("".join(str(int(ch, 36)) for ch in rearranged)) % 97 == 1


def _card(text: str) -> str | None:
    return text if _luhn_ok("".join(ch for ch in text if ch.isdigit())) else None


def _iban(text: str) -> str | None:
    """The pattern is greedy and can swallow words that follow the number, as in
    "BE68 5390 0754 7034 BIC". Drop trailing groups until the checksum holds."""
    candidate = text
    while candidate:
        if _iban_ok(candidate.replace(" ", "")):
            return candidate
        candidate = candidate.rpartition(" ")[0]
    return None


def _whole(text: str) -> str | None:
    return text


# Each confirm function returns the part of the match that really is PII, or None.
# Order matters: an IBAN or card number must be claimed before the phone pattern sees it.
DETECTORS: tuple[tuple[str, re.Pattern[str], Callable[[str], str | None]], ...] = (
    ("EMAIL", _EMAIL, _whole),
    ("IBAN", _IBAN, _iban),
    ("CARD", _CARD, _card),
    ("PHONE", _PHONE, _whole),
)


def scrub_text(text: str) -> tuple[str, Counter[str]]:
    """Replace each detected value with a placeholder such as [EMAIL]. Idempotent.

    Known limit: a "+" followed by number groups reads as a phone number, so
    "score +10 2019 2020" is scrubbed. Leaking a real number would be worse.
    """
    counts: Counter[str] = Counter()
    for label, pattern, confirm in DETECTORS:

        def replace(
            match: re.Match[str],
            label: str = label,
            confirm: Callable[[str], str | None] = confirm,
        ) -> str:
            found = confirm(match.group())
            if found is None:
                return match.group()
            counts[label] += 1
            return f"[{label}]" + match.group()[len(found) :]

        text = pattern.sub(replace, text)
    return text, counts


def scrub_row(row: CatalogueRow) -> tuple[CatalogueRow, Counter[str]]:
    """Scrub the free-text fields of a row. Returns the same object when nothing matched."""
    counts: Counter[str] = Counter()
    changes: dict[str, str] = {}
    for name in SCRUBBED_FIELDS:
        cleaned, found = scrub_text(getattr(row, name))
        if found:
            changes[name] = cleaned
            counts += found
    return (row.model_copy(update=changes) if changes else row), counts
