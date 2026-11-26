"""CMU Movie Summary Corpus to catalogue rows. Data license: CC BY-SA.

The archive is read in place and never extracted, so member paths cannot write
outside the data directory.
"""

import json
import tarfile
from collections.abc import Iterator
from pathlib import Path

from pydantic import ValidationError

from ada_llm.datasets.common import TenantProfile
from ada_llm.ingest.schema import CatalogueRow

METADATA_FILE = "movie.metadata.tsv"
SUMMARIES_FILE = "plot_summaries.txt"


def read_archive(archive: Path) -> tuple[str, str]:
    """Return the text of the metadata and plot summary members."""
    found: dict[str, str] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            name = Path(member.name).name
            if member.isfile() and name in (METADATA_FILE, SUMMARIES_FILE):
                handle = tar.extractfile(member)
                if handle is not None:
                    found[name] = handle.read().decode("utf-8")
    missing = {METADATA_FILE, SUMMARIES_FILE} - found.keys()
    if missing:
        raise ValueError(f"Archive {archive} is missing: {', '.join(sorted(missing))}")
    return found[METADATA_FILE], found[SUMMARIES_FILE]


def _names(cell: str) -> list[str]:
    """Genres and languages are JSON maps from a Freebase id to a name."""
    try:
        return [str(name) for name in json.loads(cell).values()]
    except (json.JSONDecodeError, AttributeError):
        return []


def _in_range(value: int | None, low: int, high: int) -> int | None:
    """The corpus has a few impossible years and runtimes. Blank them, keep the row."""
    return value if value is not None and low <= value <= high else None


def movie_to_row(fields: list[str], summary: str, tenant: TenantProfile) -> CatalogueRow:
    """Map one metadata line plus its summary. Raises ValidationError when unusable."""
    wiki_id, _freebase_id, title, released, _revenue, runtime, languages, _countries, genres = (
        fields
    )
    year = int(released[:4]) if released[:4].isdigit() else None
    try:
        minutes = round(float(runtime)) if runtime else None
    except ValueError:
        minutes = None
    language = next(iter(_names(languages)), None)
    return CatalogueRow(
        source_id=wiki_id,
        title=title,
        kind="movie",
        genres=_names(genres),
        description=" ".join(summary.split()),
        language=language.removesuffix(" Language") if language else None,
        release_year=_in_range(year, 1870, 2100),
        runtime_min=_in_range(minutes, 1, 1000),
        source_url=f"https://en.wikipedia.org/?curid={wiki_id}",
        **tenant.availability(wiki_id),
    )


def build_rows(
    metadata: str, summaries: str, tenant: TenantProfile, *, limit: int
) -> Iterator[CatalogueRow | None]:
    """Yield up to `limit` rows in Wikipedia id order, or None for a line that does not fit.

    Only movies with a plot summary are used: a title without text is useless for retrieval.
    """
    plots: dict[str, str] = {}
    for line in summaries.splitlines():
        wiki_id, _, summary = line.partition("\t")
        if summary.strip():
            plots[wiki_id] = summary
    movies = [line.split("\t") for line in metadata.splitlines() if line.strip()]
    movies = [fields for fields in movies if fields[0] in plots and fields[0].isdigit()]
    movies.sort(key=lambda fields: int(fields[0]))
    produced = 0
    for fields in movies:
        if produced >= limit:
            return
        try:
            yield movie_to_row(fields, plots[fields[0]], tenant)
            produced += 1
        except (ValidationError, ValueError):
            yield None
