"""CLI: fetch a public dataset and build a catalogue CSV. See scripts/fetch_dataset.sh."""

import argparse
import sys
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from ada_llm.config import get_settings
from ada_llm.datasets import cmu, tvmaze
from ada_llm.datasets.common import TenantProfile, write_catalogue_csv
from ada_llm.http import download_file
from ada_llm.ingest.schema import CatalogueRow


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", type=Path, default=Path("data"), help="default: data")
    common.add_argument("--out", type=Path, help="CSV path, default: DATA_DIR/catalogue/NAME.csv")
    common.add_argument("--seed", help="seed for the synthetic columns, default: dataset name")
    common.add_argument(
        "--packages",
        default="basic,standard,premium",
        help="comma-separated package names to assign, default: %(default)s",
    )
    common.add_argument(
        "--window-start",
        type=date.fromisoformat,
        default=date(2025, 1, 1),
        help="earliest synthetic available_from, default: %(default)s",
    )
    common.add_argument(
        "--window-days",
        type=int,
        default=365,
        help="spread of available_from in days, default: %(default)s",
    )

    parser = argparse.ArgumentParser(prog="fetch_dataset.sh", description=__doc__)
    sub = parser.add_subparsers(dest="dataset", required=True)

    tv = sub.add_parser("tvmaze", parents=[common], help="TV shows from the TVmaze API")
    tv.add_argument("--pages", type=int, default=12, help="index pages, 250 shows each")
    tv.add_argument("--delay-s", type=float, default=0.6, help="pause between API calls")

    movies = sub.add_parser("cmu", parents=[common], help="CMU Movie Summary Corpus")
    movies.add_argument("--limit", type=int, default=3000, help="max movies in the CSV")
    return parser


def _write(rows: Iterable[CatalogueRow | None], out: Path) -> None:
    skipped = 0

    def valid() -> Iterable[CatalogueRow]:
        nonlocal skipped
        for row in rows:
            if row is None:
                skipped += 1
            else:
                yield row

    written = write_catalogue_csv(valid(), out)
    print(f"Wrote {written} rows to {out}. Skipped {skipped} that did not fit the schema.")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = get_settings()
    packages = [name.strip() for name in args.packages.split(",") if name.strip()]
    if not packages or args.window_days < 1:
        print("Need at least one package and a positive --window-days.", file=sys.stderr)
        return 2
    tenant = TenantProfile(
        seed=args.seed or args.dataset,
        packages=packages,
        window_start=args.window_start,
        window_days=args.window_days,
    )
    raw_dir = args.data_dir / "raw" / args.dataset
    out = args.out or args.data_dir / "catalogue" / f"{args.dataset}.csv"

    if args.dataset == "tvmaze":
        paths = tvmaze.fetch_pages(
            settings.tvmaze_api_url,
            raw_dir,
            pages=args.pages,
            user_agent=settings.dataset_user_agent,
            delay_s=args.delay_s,
        )
        print(f"{len(paths)} index pages in {raw_dir}.")
        _write(tvmaze.build_rows(paths, tenant), out)
    else:
        archive = raw_dir / "MovieSummaries.tar.gz"
        fetched = download_file(
            settings.cmu_summaries_url, archive, user_agent=settings.dataset_user_agent
        )
        print(f"{'Downloaded' if fetched else 'Already have'} {archive}.")
        metadata, summaries = cmu.read_archive(archive)
        _write(cmu.build_rows(metadata, summaries, tenant, limit=args.limit), out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
