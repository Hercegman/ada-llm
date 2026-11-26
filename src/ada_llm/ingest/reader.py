"""Read a catalogue CSV and validate every row against the schema.

A file is accepted only when every row is valid. One bad row rejects the whole file:
a half-loaded catalogue is worse than yesterday's complete one.
"""

import csv
import io
from dataclasses import dataclass, field

from pydantic import ValidationError

from ada_llm.ingest.pii import scrub_text
from ada_llm.ingest.schema import CSV_COLUMNS, CatalogueRow

VALUE_PREVIEW = 60
# Python's csv default is 131072 characters per cell. Long plots need more room.
MAX_CELL_CHARS = 1_000_000


@dataclass(frozen=True)
class RowError:
    line: int  # line in the file where the row starts
    column: str
    message: str
    value: str = ""


@dataclass
class ReadResult:
    rows: list[CatalogueRow] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    total: int = 0  # data rows seen

    @property
    def ok(self) -> bool:
        return not self.errors


def _preview(value: object) -> str:
    """A short, scrubbed copy of a bad value. Reports are stored, so no PII in them."""
    text, _ = scrub_text("" if value is None else str(value))
    return text if len(text) <= VALUE_PREVIEW else text[:VALUE_PREVIEW] + "..."


def _file_error(result: ReadResult, message: str, line: int = 1) -> ReadResult:
    result.errors.append(RowError(line, "(file)", message))
    return result


def _check_header(header: list[str], line: int) -> list[RowError]:
    errors = [
        RowError(line, name, "required column is missing")
        for name in CSV_COLUMNS
        if name not in header
    ]
    errors += [
        RowError(line, _preview(name), "unknown column")
        for name in header
        if name not in CSV_COLUMNS
    ]
    if len(set(header)) != len(header):
        errors.append(RowError(line, "(file)", "a column name is repeated"))
    return errors


def read_catalogue(data: bytes) -> ReadResult:
    """Parse and validate CSV bytes. Never raises on bad content: problems go to `errors`."""
    result = ReadResult()
    try:
        text = data.decode("utf-8-sig")  # accepts the byte order mark Excel adds
    except UnicodeDecodeError as exc:
        return _file_error(result, f"not valid UTF-8 at byte {exc.start}")
    if "\x00" in text:
        return _file_error(result, "contains NUL characters, which the database cannot store")
    if text.lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
        return _file_error(result, "got an HTML page, not CSV. Is the sheet shared by link?")

    csv.field_size_limit(MAX_CELL_CHARS)
    # newline="" lets the csv module split lines itself, so only real line ends count.
    reader = csv.reader(io.StringIO(text, newline=""))
    header: list[str] | None = None
    first_seen: dict[str, int] = {}
    previous_end = 0
    try:
        for cells in reader:
            # A quoted cell can span lines. Report the line where the row starts.
            line, previous_end = previous_end + 1, reader.line_num
            if not cells:
                continue  # blank line
            if header is None:
                header = [name.strip() for name in cells]
                result.errors += _check_header(header, line)
                if result.errors:
                    return result
                continue
            result.total += 1
            if len(cells) != len(header):
                side = "more" if len(cells) > len(header) else "fewer"
                result.errors.append(RowError(line, "(row)", f"{side} cells than columns"))
                continue
            record = dict(zip(header, cells, strict=True))
            try:
                row = CatalogueRow(**record)
            except ValidationError as exc:
                for problem in exc.errors():
                    column = str(problem["loc"][0]) if problem["loc"] else "(row)"
                    value = record.get(column, "") if problem["loc"] else ""
                    result.errors.append(RowError(line, column, problem["msg"], _preview(value)))
                continue
            if row.source_id in first_seen:
                message = f"duplicate source_id, first seen on line {first_seen[row.source_id]}"
                result.errors.append(RowError(line, "source_id", message, _preview(row.source_id)))
                continue
            first_seen[row.source_id] = line
            result.rows.append(row)
    except csv.Error as exc:
        return _file_error(result, f"malformed CSV: {exc}", previous_end + 1)
    if header is None:
        return _file_error(result, "file is empty")
    if result.total == 0:
        return _file_error(result, "file has a header but no rows")
    return result


def format_report(result: ReadResult, *, source: str, limit: int = 20) -> str:
    """A report a person can act on: where, which column, what is wrong."""
    if result.ok:
        return f"{source}: OK, {len(result.rows)} rows valid."
    bad_lines = len({error.line for error in result.errors})
    lines = [
        f"{source}: REJECTED. {len(result.errors)} problems on {bad_lines} lines, "
        f"{result.total} rows read. Nothing was written."
    ]
    for error in result.errors[:limit]:
        value = f" (value: {error.value!r})" if error.value else ""
        lines.append(f"  line {error.line}, {error.column}: {error.message}{value}")
    if len(result.errors) > limit:
        lines.append(f"  ... and {len(result.errors) - limit} more")
    return "\n".join(lines)
