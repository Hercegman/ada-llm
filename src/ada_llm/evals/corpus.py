"""Build a small eval corpus: every row the gold set expects, plus filler rows.

CI cannot embed the full catalogue in reasonable time. Search quality on a few
hundred rows is still a valid regression signal, as long as every expected row is
present and the filler rows give the search something to confuse them with.

Usage: python -m ada_llm.evals.corpus --rows 400
"""

import argparse
import csv
import sys
from pathlib import Path

from ada_llm.evals.retrieval import load_gold
from ada_llm.ingest.reader import MAX_CELL_CHARS

# Which catalogue file belongs to which gold set tenant.
SOURCES = {"series-demo": "tvmaze.csv", "movies-demo": "cmu.csv"}


def build(catalogue_dir: Path, out_dir: Path, gold_path: Path, rows: int) -> dict[str, int]:
    csv.field_size_limit(MAX_CELL_CHARS)
    wanted: dict[str, set[str]] = {tenant: set() for tenant in SOURCES}
    for question in load_gold(gold_path):
        wanted[question.tenant].update(question.expected)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}
    for tenant, name in SOURCES.items():
        with (catalogue_dir / name).open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            header = reader.fieldnames or []
            everything = list(reader)
        expected = [row for row in everything if row["source_id"] in wanted[tenant]]
        missing = wanted[tenant] - {row["source_id"] for row in expected}
        if missing:
            raise ValueError(f"{name} lacks gold rows: {sorted(missing)[:5]}")
        filler = [row for row in everything if row["source_id"] not in wanted[tenant]]
        chosen = expected + filler[: max(rows - len(expected), 0)]
        with (out_dir / name).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            writer.writerows(chosen)
        written[tenant] = len(chosen)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ada_llm.evals.corpus", description=__doc__)
    parser.add_argument("--catalogue-dir", type=Path, default=Path("data/catalogue"))
    parser.add_argument("--out-dir", type=Path, default=Path("data/eval"))
    parser.add_argument("--gold", type=Path, default=Path("evals/gold/retrieval.jsonl"))
    parser.add_argument("--rows", type=int, default=400, help="rows per tenant")
    args = parser.parse_args(argv)
    try:
        written = build(args.catalogue_dir, args.out_dir, args.gold, args.rows)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for tenant, count in written.items():
        print(f"{tenant}: {count} rows in {args.out_dir / SOURCES[tenant]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
