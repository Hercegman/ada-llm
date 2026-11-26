from ada_llm.ingest.reader import format_report, read_catalogue
from ada_llm.ingest.schema import CSV_COLUMNS
from helpers import ROW, make_csv


def test_valid_file_with_bom_and_multiline_cell():
    result = read_catalogue(b"\xef\xbb\xbf" + make_csv([ROW, {**ROW, "source_id": "2"}]))
    assert result.ok
    assert result.total == 2
    assert [row.source_id for row in result.rows] == ["1", "2"]
    assert "\n" in result.rows[0].description
    assert format_report(result, source="x.csv") == "x.csv: OK, 2 rows valid."


def test_every_bad_row_is_reported_with_line_and_column():
    rows = [
        ROW,
        {**ROW, "source_id": "2", "kind": "podcast", "release_year": "next year"},
        {**ROW, "source_id": "3", "available_to": "2024-01-01"},
        {**ROW, "source_id": "1"},
    ]
    result = read_catalogue(make_csv(rows))
    assert not result.ok
    assert result.total == 4
    assert len(result.rows) == 1
    # Each row spans two lines because its description has a line break.
    found = {(e.line, e.column) for e in result.errors}
    assert found == {(4, "kind"), (4, "release_year"), (6, "(row)"), (8, "source_id")}
    report = format_report(result, source="bad.csv")
    assert "REJECTED" in report
    assert "Nothing was written" in report
    assert "line 4, kind:" in report
    assert "'podcast'" in report
    assert "duplicate source_id, first seen on line 2" in report


def test_report_is_capped():
    rows = [{**ROW, "source_id": str(n), "kind": "x"} for n in range(30)]
    report = format_report(read_catalogue(make_csv(rows)), source="bad.csv", limit=5)
    assert report.count("\n") == 6
    assert "... and 25 more" in report


def test_header_problems_stop_the_read():
    missing = tuple(name for name in CSV_COLUMNS if name != "package")
    result = read_catalogue(make_csv([ROW], missing))
    assert [(e.line, e.column, e.message) for e in result.errors] == [
        (1, "package", "required column is missing")
    ]
    assert result.total == 0

    extra = read_catalogue(make_csv([{**ROW, "rating": "9"}], (*CSV_COLUMNS, "rating")))
    assert [(e.column, e.message) for e in extra.errors] == [("rating", "unknown column")]


def test_wrong_cell_count():
    header = ",".join(CSV_COLUMNS)
    result = read_catalogue(f"{header}\n1,Only title\n".encode())
    assert [e.message for e in result.errors] == ["fewer cells than columns"]
    too_many = ",".join(["x"] * (len(CSV_COLUMNS) + 1))
    result = read_catalogue(f"{header}\n{too_many}\n".encode())
    assert [e.message for e in result.errors] == ["more cells than columns"]


def test_blank_lines_do_not_shift_line_numbers():
    header = ",".join(CSV_COLUMNS)
    good = make_csv([ROW]).decode().split("\r\n", 1)[1]
    bad = good.replace("series", "podcast")
    result = read_catalogue(f"\n{header}\n\n\n{bad}".encode())
    assert [(e.line, e.column) for e in result.errors] == [(5, "kind")]


def test_unicode_line_separators_stay_inside_a_cell():
    row = {**ROW, "description": "First part\u2028second part\x0bthird"}
    result = read_catalogue(make_csv([row]))
    assert result.ok
    assert result.rows[0].description == row["description"]


def test_malformed_csv_is_reported_not_raised():
    header = ",".join(CSV_COLUMNS)
    oversized = read_catalogue(make_csv([{**ROW, "description": "x" * 1_000_001}]))
    assert "malformed CSV" in oversized.errors[0].message
    long_ok = read_catalogue(make_csv([{**ROW, "description": "x" * 200_000}]))
    assert long_ok.ok
    nul = read_catalogue(f"{header}\n1,a\x00b\n".encode())
    assert "NUL" in nul.errors[0].message


def test_report_does_not_leak_pii_from_bad_cells():
    result = read_catalogue(make_csv([{**ROW, "kind": "mail jane@example.org"}]))
    report = format_report(result, source="bad.csv")
    assert "jane@example.org" not in report
    assert "[EMAIL]" in report


def test_file_level_problems():
    assert read_catalogue(b"").errors[0].message == "file is empty"
    assert "no rows" in read_catalogue(make_csv([])).errors[0].message
    assert "UTF-8" in read_catalogue(b"source_id,title\n1,\xff\xfe\n").errors[0].message
    html = read_catalogue(b"<!DOCTYPE html><html><body>Sign in</body></html>")
    assert "HTML page" in html.errors[0].message
