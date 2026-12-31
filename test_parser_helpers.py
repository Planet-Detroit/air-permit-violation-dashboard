import pytest
"""Tests for the URL/dataset helpers. Run: python -m pytest test_parser_helpers.py"""
import pandas as pd
from parser_helpers import archive_filename, ensure_year_columns, legacy_parts, srn_for_urls, year_columns

LEGACY = "https://www.egle.state.mi.us/aps/downloads/SRN/N2688/N2688_VN_20230601.pdf"
NSITE = "https://mienviro.michigan.gov/ncore/downloadpdf/6635287174971505232"
DOCS = pd.DataFrame({"doc_url": [LEGACY, NSITE], "srn": ["N2688", "B5579"], "date": ["2023-06-01", "2026-08-26"]})


def test_legacy_url_is_recognised_and_new_url_is_not():
    # Old EGLE filenames encode facility, type, and date; MiEnviro URLs do not.
    assert legacy_parts(LEGACY) == ("N2688", "VN", "20230601")
    assert legacy_parts(NSITE) is None


def test_srn_comes_from_filename_or_dataset():
    # Old URL: facility ID parsed from the filename. New URL: looked up in the dataset.
    result = srn_for_urls(pd.Series([LEGACY, NSITE, "https://example.com/unknown"]), DOCS)
    assert list(result) == ["N2688", "B5579", None]


def test_archive_filename_keeps_old_names_and_builds_new_ones():
    # The archive folder keeps one naming convention for both eras.
    assert archive_filename(LEGACY, "N2688", "2023-06-01") == "archive/N2688_VN_20230601.pdf"
    assert archive_filename(NSITE, "B5579", "2026-08-26") == "archive/B5579_VN_20260826.pdf"
    assert archive_filename(NSITE, "B5579", pd.Timestamp("2026-08-26")) == "archive/B5579_VN_20260826.pdf"


def test_new_year_gets_a_zero_column_and_existing_years_are_untouched():
    # A notice dated in a year the map has never seen must add a column, not crash.
    map_df = pd.DataFrame({"srn": ["A0001"], "2023": [2], "2024": [1], "lat": [42.0]})
    out = ensure_year_columns(map_df, pd.Series([2024, 2026, None]))
    assert year_columns(out) == ["2023", "2024", "2026"]
    assert list(out["2026"]) == [0] and list(out["2024"]) == [1]


def test_long_text_is_shortened_for_the_google_sheet_only():
    # Google Sheets refuses any cell over 50,000 characters; some notices'
    # full PDF text is longer. The sheet gets a shortened copy with a note;
    # the CSV and website keep the full text.
    from parser_helpers import fit_for_google_sheets
    df = pd.DataFrame({"full_text": ["x" * 60000, "short", None], "srn": ["A", "B", "C"]})
    out = fit_for_google_sheets(df)
    assert len(out.full_text[0]) <= 50000 and out.full_text[0].endswith("(shortened; full text in the CSV)")
    assert out.full_text[1] == "short" and pd.isna(out.full_text[2])
    assert len(df.full_text[0]) == 60000  # the original is untouched


def test_sheet_copy_keeps_every_row_and_drops_long_or_duplicate_columns():
    # The Google Sheet can't import the 11 MB full CSV. Its copy keeps every
    # notice; it drops the full text (each row links its PDF) and columns that
    # only duplicate others for the map.
    from parser_helpers import sheet_copy, SHEET_COLUMNS
    df = pd.DataFrame({c: ["v1", "v2"] for c in SHEET_COLUMNS} |
                      {"full_text": ["x" * 60000, "y"], "comment_list_html": ["<ul>", "<ul>"], "geometry": ["[1,2]", "[3,4]"]})
    df["comment_list"] = ["z" * 60000, "ok"]
    out = sheet_copy(df)
    assert list(out.columns) == SHEET_COLUMNS and len(out) == 2
    assert out.comment_list.str.len().max() <= 50000


def test_sheet_parts_split_the_rows_and_pad_unused_parts():
    # The Sheet stacks a fixed set of part files with one formula, so every
    # part always exists; unused parts hold one blank row the Sheet drops.
    from parser_helpers import sheet_parts
    df = pd.DataFrame({"srn": [f"N{i:04d}" for i in range(1203)], "date": ["2026-01-01"] * 1203})
    parts = sheet_parts(df, rows_per_part=500, parts=4)
    assert len(parts) == 4
    assert parts[0].splitlines()[0] == "srn,date"                        # header only in part 1
    assert len(parts[0].splitlines()) == 501 and len(parts[1].splitlines()) == 500
    assert len(parts[2].splitlines()) == 203
    # Padding row: right width, first column empty (the Sheet drops it). The
    # last cell holds text because Google drops a trailing empty cell, which
    # made the spare files one column short and broke the stacked formula.
    assert parts[3].strip() == ",unused"
    assert sum(1 for p in parts for line in p.splitlines() if line.startswith("N")) == 1203


def test_sheet_parts_refuse_to_overflow():
    from parser_helpers import sheet_parts
    with pytest.raises(ValueError, match="parts"):
        sheet_parts(pd.DataFrame({"srn": range(11)}), rows_per_part=5, parts=2)


def test_the_real_dataset_fits_with_room_to_spare():
    # Fails while there's still about two years of room, so the formula
    # and part count get raised before the Sheet stops showing new notices.
    from pathlib import Path
    from parser_helpers import SHEET_PARTS, SHEET_ROWS_PER_PART
    rows = len(pd.read_csv(Path(__file__).parent / "output" / "EGLE-AQD-Violation-Notices-2018-Present.csv", usecols=["srn"]))
    assert rows + 500 <= SHEET_PARTS * SHEET_ROWS_PER_PART


def test_workflow_publishes_the_sheet_csv_without_a_service_account():
    from pathlib import Path
    workflow = (Path(__file__).parent / ".github" / "workflows" / "scrape.yml").read_text()
    assert "PYG_SHEETS_AUTH" not in workflow and "pygsheets" not in workflow
    assert workflow.index("python sheets-updater.py") < workflow.index("git add -A")


def test_each_sheet_part_is_small_enough_for_google():
    from pathlib import Path
    for part in sorted((Path(__file__).parent / "output" / "sheet").glob("part-*.csv")):
        assert part.stat().st_size < 400_000, part.name


def test_parser_skips_the_pdf_for_unposted_notices():
    # Entries for notices EGLE sent but never posted have no PDF to read;
    # the parser uses the collector's note instead of downloading.
    from pathlib import Path
    parser = (Path(__file__).parent / "EGLE-AQD-violation-parser-mapbuilder.py").read_text()
    loop = parser[parser.index("for doc_row in new_vn"):]
    assert loop.index("posted_note") < loop.index("requests.get")
