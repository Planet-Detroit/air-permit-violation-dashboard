"""Helpers for the violation-notice parser.

Why this exists: until September 2024 EGLE hosted every document at a URL whose
filename encoded the facility ID and issue date (N2155_VN_20211011.pdf), and the
parser read both from the URL. EGLE now publishes through MiEnviro, whose URLs
are opaque (mienviro.michigan.gov/ncore/downloadpdf/6635287174971505232), so
the facility ID and date must come from the document dataset instead. These
helpers handle both URL styles so the historical rows keep working.
"""
import os
import re

import pandas as pd

LEGACY_NAME = re.compile(r"^([A-Z]\d{4})_([A-Z]+)_(\d{8})\.pdf$", re.IGNORECASE)


def legacy_parts(doc_url):
    """Return (srn, doc_type, yyyymmdd) for an old-style URL, else None."""
    match = LEGACY_NAME.match(os.path.basename(str(doc_url)))
    return match.groups() if match else None


def srn_for_urls(doc_urls, docs):
    """Facility ID for each URL: from the filename when it has one, otherwise
    from the document dataset (which always carries srn)."""
    lookup = docs.drop_duplicates(subset="doc_url").set_index("doc_url")["srn"]

    def one(url):
        parts = legacy_parts(url)
        if parts:
            return parts[0]
        return lookup.get(url)

    return doc_urls.map(one)


def archive_filename(doc_url, srn, date):
    """Where to save the PDF locally. Old URLs keep their own filename; new ones
    get the same convention built from the dataset's srn and date."""
    if legacy_parts(doc_url):
        return os.path.join("archive", os.path.basename(doc_url))
    stamp = str(date)[:10].replace("-", "")
    return os.path.join("archive", f"{srn}_VN_{stamp}.pdf")


def year_columns(map_df):
    """The per-year violation-count columns in the map data ('2018', '2019', …)."""
    return [c for c in map_df.columns if str(c).isdigit() and len(str(c)) == 4]


def ensure_year_columns(map_df, years):
    """Add a zero-filled count column for every year in `years` the map lacks,
    so a notice from a new calendar year never crashes the map update."""
    for year in sorted({int(y) for y in years if pd.notnull(y)}):
        if str(year) not in map_df.columns:
            map_df[str(year)] = 0
    return map_df


SHEETS_CELL_LIMIT = 50000  # Google Sheets' hard limit per cell
SHORTENED_NOTE = " … (shortened; full text in the CSV)"


def fit_for_google_sheets(df):
    """A copy of `df` with any text cell over Google Sheets' 50,000-character
    limit shortened and marked. Only the Google Sheet uses this; the CSV and
    the website keep the full text."""
    out = df.copy()
    room = SHEETS_CELL_LIMIT - len(SHORTENED_NOTE) - 100  # margin for the API's own counting
    for column in out.columns:
        if out[column].dtype == object:
            out[column] = out[column].map(
                lambda v: v[:room] + SHORTENED_NOTE if isinstance(v, str) and len(v) > room else v)
    return out


# What the public Google Sheet shows. Left out: the full PDF text (too long;
# each row links its PDF) and columns that only duplicate others for the map
# (comment_list_html, geometry, date_str, facility_name).
SHEET_COLUMNS = ["srn", "date", "year", "facility_name_title", "epa_class", "epa_class_full", "comment_list",
                 "county", "city", "location_clean", "address_full", "lat", "long", "doc_url", "vn_map_url"]
# Google's IMPORTDATA rejects files around 1-2 MB, so the Sheet stacks a fixed
# set of small part files with one formula. 8 x 500 = 4,000 notices
# (2,241 in Dec 2026, about 200 a year). Raising this means adding parts to
# the Sheet's formula too; a test fails while two years of room remain.
SHEET_PARTS = 8
SHEET_ROWS_PER_PART = 500


def sheet_copy(df):
    """The dataset as the Google Sheet shows it."""
    return fit_for_google_sheets(df.reindex(columns=[c for c in SHEET_COLUMNS if c in df.columns]))


def sheet_parts(df, rows_per_part=SHEET_ROWS_PER_PART, parts=SHEET_PARTS):
    """CSV text for each part file. Part 1 carries the header. Every part
    exists; an unused part holds one blank row of the right width, which the
    Sheet's formula drops."""
    if len(df) > rows_per_part * parts:
        raise ValueError(f"{len(df)} rows don't fit in {parts} parts of {rows_per_part}; add parts")
    # Google drops a trailing empty cell, so the last cell carries a word.
    blank = "," * (len(df.columns) - 1) + "unused\n"
    texts = []
    for i in range(parts):
        chunk = df.iloc[i * rows_per_part:(i + 1) * rows_per_part]
        if len(chunk) == 0:
            texts.append(blank)
        else:
            texts.append(chunk.to_csv(index=False, header=(i == 0)))
    return texts
