"""Keep the map's counts equal to the published notice list, and remove
notices that should not be published.

Why this exists: the parser builds the map incrementally, one run at a time,
so there was no safe way to take a notice back out, and a bug in its per-year
counting had inflated the year columns for 125 facilities (Dec 2026). recount()
rebuilds every facility's total, per-year counts and latest date from the
notices themselves; the parser calls it after every update.

Removing notices (Jan 1, 2027: nine old-scraper rows that were EGLE cover
emails or company replies, not notices):
  python map_maintenance.py remove --reason "why" URL [URL ...]
Each removal is logged in output/removed-notices.csv with the reason and date.
"""
import argparse
import json
import re
import sys
from ast import literal_eval
from datetime import datetime
from pathlib import Path

import pandas as pd

DATASET = "output/EGLE-AQD-Violation-Notices-2018-Present.csv"
MAP_DATA = "output/violation-map-data.csv"
SOURCE_TABLE = "output/violation-count-by-source.csv"
GEO_DATA = "output/violation-map-geo-data.js"
REMOVED_LOG = "output/removed-notices.csv"
NO_NOTICE_DATE = "1900-01-01"  # the parser's placeholder for "no notice yet"


def remove_entries(article, urls):
    """Drop the popup entries for `urls`. Each entry starts with the notice's
    link, "<a href='URL' target='_blank'>DATE</a>", as the parser writes it."""
    if not isinstance(article, str):
        return article
    parts = re.split(r"(?=<a href=')", article)
    return "".join(p for p in parts if not any(f"<a href='{u}'" in p for u in urls))


def year_columns(map_df):
    return [c for c in map_df.columns if str(c).isdigit() and len(str(c)) == 4]


def recount(map_df, source_table, dataset):
    """Totals, per-year counts and latest notice date for every facility,
    from the published notices. Facilities left with no notices come off."""
    dates = pd.to_datetime(dataset.date)
    totals = dataset.groupby("srn").size()
    latest = dates.groupby(dataset.srn).max().dt.strftime("%Y-%m-%d")
    by_year = dataset.assign(year=dates.dt.year.astype(str)).groupby(["srn", "year"]).size().unstack(fill_value=0)

    map_df = map_df[map_df.srn.isin(totals.index)].copy()
    source_table = source_table[source_table.srn.isin(totals.index)].copy()
    for year in by_year.columns:
        if year not in map_df.columns:
            map_df[year] = 0
    for year in year_columns(map_df):
        column = by_year[year] if year in by_year.columns else pd.Series(dtype=int)
        map_df[year] = map_df.srn.map(column).fillna(0).astype(int)
    map_df["properties.violationCount"] = map_df.srn.map(totals).astype(int)
    map_df["properties.most_recent_vn"] = map_df.srn.map(latest).fillna(NO_NOTICE_DATE)
    source_table["violation_count"] = source_table.srn.map(totals).astype(int)
    source_table["most_recent_vn"] = source_table.srn.map(latest)
    return map_df, source_table


def write_geo(map_df, path):
    """The map's data file, as the parser writes it: a GeoJSON feature per
    facility with coordinates, from the properties.* and geometry.* columns."""
    rows = map_df.loc[map_df["geometry.coordinates"].notnull()].copy()
    rows["geometry.coordinates"] = rows["geometry.coordinates"].apply(
        lambda v: literal_eval(v) if isinstance(v, str) else v)
    features = []
    for record in json.loads(rows.to_json(orient="records")):
        feature = {"type": "Feature", "properties": {}, "geometry": {}}
        for key, value in record.items():
            group, _, name = key.partition(".")
            if group in ("properties", "geometry") and name:
                feature[group][name] = value
        features.append(feature)
    Path(path).write_text("var infoData = " + json.dumps({"type": "FeatureCollection", "features": features}))


def remove_notices(root, urls, reason, today=None):
    """Remove published notices by link, update the map, counts and popups,
    and log each removal with its reason."""
    root = Path(root)
    urls = list(dict.fromkeys(urls))
    dataset = pd.read_csv(root / DATASET)
    missing = [u for u in urls if u not in set(dataset.doc_url)]
    if missing:
        raise ValueError(f"not in the published dataset, nothing removed: {missing}")
    removed = dataset[dataset.doc_url.isin(urls)]
    kept = dataset[~dataset.doc_url.isin(urls)]

    map_df = pd.read_csv(root / MAP_DATA)
    source_table = pd.read_csv(root / SOURCE_TABLE)
    affected = map_df.srn.isin(removed.srn)
    map_df.loc[affected, "properties.violation_article"] = \
        map_df.loc[affected, "properties.violation_article"].apply(lambda a: remove_entries(a, set(urls)))
    map_df, source_table = recount(map_df, source_table, kept)

    kept.to_csv(root / DATASET, index=False)
    map_df.to_csv(root / MAP_DATA, index=False)
    source_table.to_csv(root / SOURCE_TABLE, index=False)
    write_geo(map_df, root / GEO_DATA)

    today = today or datetime.now().strftime("%Y-%m-%d")
    log = removed[["srn", "date", "doc_url"]].assign(
        facility=removed.get("facility_name_title"), reason=reason, removed_on=today)
    log_path = root / REMOVED_LOG
    if log_path.exists():
        log = pd.concat([pd.read_csv(log_path), log], ignore_index=True)
    log.to_csv(log_path, index=False)
    return removed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    rm = sub.add_parser("remove", help="remove published notices by their PDF link")
    rm.add_argument("--reason", required=True)
    rm.add_argument("urls", nargs="+")
    args = parser.parse_args(argv)
    removed = remove_notices(".", args.urls, args.reason)
    print(f"Removed {len(removed)} notices: {', '.join(removed.srn)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
