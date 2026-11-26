"""Shared helpers for dataset fetchers: synthetic tenant fields and CSV output."""

import csv
import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ada_llm.ingest.schema import CSV_COLUMNS, CatalogueRow


@dataclass(frozen=True)
class TenantProfile:
    """Inputs for the synthetic columns. No public dataset has packages or availability
    windows, so they are generated per tenant, deterministically from the seed."""

    seed: str
    packages: Sequence[str]
    window_start: date
    window_days: int

    def availability(self, source_id: str) -> dict[str, Any]:
        digest = hashlib.sha256(f"{self.seed}:{source_id}".encode()).digest()
        start = self.window_start + timedelta(
            days=int.from_bytes(digest[1:3], "big") % self.window_days
        )
        # One title in four leaves the catalogue again, the rest stay open ended.
        end = start + timedelta(days=30 + digest[4]) if digest[3] % 4 == 0 else None
        return {
            "package": self.packages[digest[0] % len(self.packages)],
            "available_from": start,
            "available_to": end,
        }


def write_catalogue_csv(rows: Iterable[CatalogueRow], dest: Path) -> int:
    """Write rows to a CSV file with the schema header. Returns the row count."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with dest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.to_csv_row())
            count += 1
    return count
