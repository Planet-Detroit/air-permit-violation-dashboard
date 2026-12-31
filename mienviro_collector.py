"""Collect EGLE Air Quality Division violation notices directly from MiEnviro.

Why this exists: until September 2024 EGLE published every air-permit document
in a public folder tree, and Shelby Jouppi's scraper read it. EGLE moved to the
MiEnviro portal (nSITE), Shelby's scraper stopped in October 2026, and Planet
Detroit decided (Dec 31, 2026) to collect directly. Planet Detroit has written
to EGLE asking for permission; if EGLE or the State asks us to stop, create a
file named PAUSE_COLLECTION in the repo and every run stops before contacting
the state (see MAINTENANCE.md).

How it works, per month (the nightly run does last month and this month, so a
missed night catches up):
  1. One statewide search: air facilities with a compliance notice issued that
     month. Map clusters in the answer are opened by searching their own area.
  2. One document-list request per facility found.
  3. EGLE files every paper in an enforcement case (the notice, cover emails,
     the company's replies) under one record number such as VN-019999. Keep
     one document per record: the notice itself (no description, not an
     email). Look back three months, because a notice file is often created
     weeks before it is issued. Skip records and links already collected.
Roughly 10 to 40 requests a night, one second apart, identified as Planet Detroit.

Output: output/mienviro-documents.csv, the list the parser reads (same columns
as Shelby's document file, plus notice_type and nsite_site_id).

Usage:
  python mienviro_collector.py                       # nightly: last + this month
  python mienviro_collector.py --months 2024-09:2026-12   # backfill a range
"""
import argparse
import json
import re
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests
from pytz import timezone

NSITE = "https://mienviro.michigan.gov"
SETTINGS_URL = f"{NSITE}/nsite/api/settings/getWslSettings"
SEARCH_URL = f"{NSITE}/nsite/ss/explorersites"
PROFILE_URL = f"{NSITE}/nsite/ss/api/nsite-explorer/default-mode/profiles"
USER_AGENT = "PlanetDetroit-AirViolationDashboard/1.0 (+https://planetdetroit.org; nonprofit newsroom)"
DELAY_SECONDS = 1.0  # between requests, to stay well under a person's clicking pace

PAUSE_FILE = "PAUSE_COLLECTION"
DOCUMENTS_FILE = "output/mienviro-documents.csv"
PARSED_FILE = "output/EGLE-AQD-Violation-Notices-2018-Present.csv"
DIRECTORY_FILE = "docs/EGLE-AQD-source-directory-geocoded.csv"
REPORT_FILE = "output/report-collector.csv"

# nSITE filter names, found by testing against known counts on 2026-12-31.
# nSITE ignores a filter name it doesn't know (and returns every site), which
# is why find_sites() refuses implausibly large months.
SITE_TYPE_FILTER = "1H_Site Type"
ISSUE_DATE_FILTER = "4C_Compliance Notice Issue Date"
ENFORCEMENT_FILTER = "4A_Enforcement Type"
SITE_TYPE = "Air - Air Facility"  # "Air - Title V Facility" no longer exists in nSITE (Dec 2026)
MAX_SITES_PER_MONTH = 600  # real months run 10-200; an ignored date filter returns 2,000+
MAX_CLUSTER_DEPTH = 6
LOOKBACK_MONTHS = 3  # notice files are often created weeks before the issue date

# Michigan, generously (south, north, west, east)
MICHIGAN_BBOX = (41.5, 48.4, -90.5, -82.1)

ENFORCEMENT_CATEGORY = "Air Enforcement Documents"
# "Violation Notice", "Second Violation Notice", and variants such as
# "Violation Notice - After the Fact" or "Second Violation Notice – Egregious".
# Deliberately excludes "... Response" (the company's reply).
NOTICE_TYPE = re.compile(r"^(Second )?Violation Notice(\s*[-–]\s*(?!.*Response).+)?$")
SRN_IN_NAME = re.compile(r"\(([A-Z]\d{4})\)\s*$")

DOCUMENT_COLUMNS = ["date", "year", "facility_name", "doc_type", "type_name", "doc_url", "srn", "epa_class",
                    "city", "zip", "county", "type_simple", "address_full", "nsite_doc_id", "nsite_category",
                    "nsite_site_id", "nsite_record", "notice_type"]


class CollectorError(RuntimeError):
    """Something about MiEnviro's answer is wrong enough that we should stop."""


# --- Small helpers -----------------------------------------------------------

def is_violation_notice(doc):
    return (doc.get("docMgmtCategory") == ENFORCEMENT_CATEGORY
            and bool(NOTICE_TYPE.match((doc.get("docMgmtSourcetype") or "").strip())))


def pick_notice(record_docs):
    """From all documents filed under one violation-notice record, the notice
    itself: no description, not an email (.msg), not an "email body" draft.
    If several qualify, the newest: a second notice's record also holds a
    copy of the earlier first notice for reference (SVN-02021, P1383).
    None if the record holds only attachments."""
    candidates = [d for d in record_docs
                  if not (d.get("docMgmtDocDescr") or "").strip()
                  and not (d.get("docMgmtDocName") or "").lower().endswith(".msg")
                  and "email body" not in (d.get("docMgmtDocName") or "").lower()]
    if not candidates:
        return None
    return max(candidates, key=lambda d: (d.get("docMgmtDocRvcdCreatedDate") or "", d.get("docMgmtDocMgmtId") or ""))


def srn_from_site_name(name):
    match = SRN_IN_NAME.search(name or "")
    return match.group(1) if match else None


def facility_name_from_site_name(name):
    return SRN_IN_NAME.sub("", name or "").strip()


def point_from_wkt(wkt):
    """'POINT(-86.012 42.8164)' -> (lat, long)."""
    match = re.match(r"POINT\(\s*(-?[\d.]+)\s+(-?[\d.]+)\s*\)", wkt or "")
    return (float(match.group(2)), float(match.group(1))) if match else (None, None)


def months_between(start, end):
    return [p.strftime("%Y-%m") for p in pd.period_range(start, end, freq="M")]


def nightly_months(today):
    this = pd.Timestamp(today).to_period("M")
    return [str(this - 1), str(this)]


def recall_flag(found, expected, month, current_month):
    """True when a finished month holds under 95% of the facilities nSITE says
    received a violation notice. The current month is still filling in."""
    if month >= current_month or expected == 0:
        return False
    return found < 0.95 * expected


# --- Talking to MiEnviro -----------------------------------------------------

class NSiteClient:
    """The three anonymous nSITE calls we use, with a polite delay and retries."""

    def __init__(self, delay=DELAY_SECONDS):
        self.delay = delay
        self.requests_made = 0
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._call("GET", SETTINGS_URL)  # sets the anonymous session cookie

    def _call(self, method, url, **kwargs):
        for attempt in range(3):
            try:
                self.requests_made += 1
                response = self.session.request(method, url, timeout=60, **kwargs)
                response.raise_for_status()
                time.sleep(self.delay)
                return response
            except requests.RequestException:
                if attempt == 2:
                    raise
                time.sleep(5 * (attempt + 1))

    def search(self, filters, bbox):
        south, north, west, east = bbox
        body = {"insertUpdateList": [{
            "displayHeight": 800, "displayWidth": 1200, "term": "", "modeId": "DEFAULT", "zoom": 22,
            "filterValuesJson": json.dumps([{"attributeName": k, "attributeValue": v} for k, v in filters.items()]),
            "latitudeMin": south, "latitudeMax": north, "longitudeMin": west, "longitudeMax": east}]}
        return self._call("POST", SEARCH_URL, json=body,
                          headers={"Referer": f"{NSITE}/nsite/DEFAULT/map/results", "Accept": "application/json"}).json()

    def _profile(self, path, site_id, tab):
        query = urllib.parse.quote(json.dumps({"filter": [{"id": str(site_id)}]}, separators=(",", ":")))
        url = (f"{PROFILE_URL}/{path}?responseContentType=application/json&includeMetadataInResponse=true"
               f"&loadChildren=true&queryParams={query}&filterString=")
        referer = f"{NSITE}/nsite/DEFAULT/map/results/detail/{site_id}/{tab}"
        return self._call("GET", url, headers={"Referer": referer, "Accept": "application/json"}).json()

    def documents(self, site_id):
        return self._profile("4-documents/1-documents", site_id, "Documents").get("queryResults") or []

    def site_details(self, site_id):
        results = self._profile("1-profile/0-site-details", site_id, "Details").get("queryResults") or []
        return results[0] if results else {}


# --- Finding sites -------------------------------------------------------------

def _site_record(item):
    lat, long = point_from_wkt(item.get("geographyWKT"))
    name = item.get("siteName") or ""
    return {"site_id": str(item["siteId"]), "site_name": name, "srn": srn_from_site_name(name),
            "facility_name": facility_name_from_site_name(name), "address": item.get("siteAddress"),
            "city": item.get("city"), "zip": item.get("zip"), "lat": lat, "long": long}


def _expand(client, filters, bbox, depth, found):
    answer = client.search(filters, bbox)
    for item in answer.get("insertUpdateList") or []:
        if item.get("siteId"):
            found.setdefault(str(item["siteId"]), _site_record(item))
        elif item.get("clusterSites"):
            inner = (item.get("minLat"), item.get("maxLat"), item.get("minLong"), item.get("maxLong"))
            if depth < MAX_CLUSTER_DEPTH and None not in inner and inner != bbox:
                _expand(client, filters, inner, depth + 1, found)
            # Anything the zoomed search still didn't return individually is
            # kept from the cluster list (no coordinates, which only matter for
            # facilities new to the directory).
            for member in json.loads(item["clusterSites"]):
                found.setdefault(str(member["siteId"]), _site_record(member))
    return answer


def find_sites(client, month):
    """Every air facility nSITE says got a compliance notice in `month`."""
    filters = {SITE_TYPE_FILTER: SITE_TYPE, ISSUE_DATE_FILTER: month}
    found = {}
    top = _expand(client, filters, MICHIGAN_BBOX, 0, found)
    total = top.get("totalSiteCount") or 0
    if total > MAX_SITES_PER_MONTH:
        raise CollectorError(
            f"nSITE returned {total} sites for {month}; the issue-date filter was probably ignored "
            f"(renamed?). Stopping rather than pulling every site.")
    return list(found.values())


def recall_check(client, month, dataset, current_month):
    """Completeness: the air facilities nSITE says got a Violation Notice in
    `month`, and whether each has a notice in our dataset dated within the
    look-back window. A facility-by-facility match, not a comparison of totals."""
    filters = {SITE_TYPE_FILTER: SITE_TYPE, ISSUE_DATE_FILTER: month, ENFORCEMENT_FILTER: "Violation Notice"}
    found_sites = {}
    _expand(client, filters, MICHIGAN_BBOX, 0, found_sites)
    expected = sorted({s["srn"] for s in found_sites.values() if s["srn"]})
    period = pd.Period(month, freq="M")
    start, end = (period - LOOKBACK_MONTHS).to_timestamp(), (period + 1).end_time
    dates = pd.to_datetime(dataset.date)
    have = set(dataset.srn[(dates >= start) & (dates <= end)])
    missing = [srn for srn in expected if srn not in have]
    found = len(expected) - len(missing)
    return {"month": month, "expected": len(expected), "found": found, "missing": missing,
            "no_egle_id": sum(1 for s in found_sites.values() if not s["srn"]),
            "flag": recall_flag(found, len(expected), month, current_month)}


# --- Turning documents into rows ------------------------------------------------

def _row(doc, site, earliest):
    date = pd.to_datetime((doc.get("docMgmtDocRvcdCreatedDate") or "")[:10], errors="coerce")
    if pd.isna(date) or date < earliest:
        return None
    doc_id = str(doc.get("docMgmtDocMgmtId") or "")
    url = doc.get("docMgmtDocurl") or f"{NSITE}/ncore/downloadpdf/{doc_id}"
    notice_type = (doc.get("docMgmtSourcetype") or "").strip()
    return {"date": date, "year": date.year, "facility_name": site["facility_name"].upper(),
            "doc_type": "VN", "type_name": notice_type, "doc_url": url, "srn": site["srn"],
            "type_simple": "VN", "nsite_doc_id": doc_id, "nsite_category": doc.get("docMgmtCategory"),
            "nsite_site_id": site["site_id"], "nsite_record": doc.get("docMgmtSourcenumber"),
            "notice_type": notice_type}


@dataclass
class CollectionResult:
    rows: pd.DataFrame
    sites: list = field(default_factory=list)       # facilities with at least one new notice
    unmatched: list = field(default_factory=list)   # notices at sites with no EGLE ID in the name
    per_month: list = field(default_factory=list)   # what each month's search returned


def collect(client, months, known_urls, known_records=frozenset()):
    earliest = (pd.Period(min(months), freq="M") - LOOKBACK_MONTHS).to_timestamp()
    sites = {}
    per_month = []
    for month in months:
        found = find_sites(client, month)
        per_month.append({"month": month, "sites_with_any_notice": len(found)})
        for site in found:
            sites.setdefault(site["site_id"], site)

    rows, notice_sites, unmatched = [], {}, []
    for site in sites.values():
        records = {}
        for doc in client.documents(site["site_id"]):
            if is_violation_notice(doc):
                key = doc.get("docMgmtSourcenumber") or doc.get("docMgmtDocMgmtId")
                records.setdefault(key, []).append(doc)
        for record_number, record_docs in records.items():
            if record_number in known_records:
                continue
            notice = pick_notice(record_docs)
            if notice is None:
                continue
            row = _row(notice, site, earliest)
            if row is None or row["doc_url"] in known_urls:
                continue
            if site["srn"] is None:
                unmatched.append({"site_name": site["site_name"], "site_id": site["site_id"],
                                  "date": row["date"].strftime("%Y-%m-%d"), "doc_url": row["doc_url"]})
                continue
            rows.append(row)
            notice_sites[site["site_id"]] = site

    row_columns = ["date", "year", "facility_name", "doc_type", "type_name", "doc_url", "srn",
                   "type_simple", "nsite_doc_id", "nsite_category", "nsite_site_id", "nsite_record", "notice_type"]
    frame = pd.DataFrame(rows, columns=row_columns)
    if len(frame):
        frame = frame.drop_duplicates(subset="doc_url").sort_values(["date", "srn"]).reset_index(drop=True)
    return CollectionResult(rows=frame, sites=list(notice_sites.values()), unmatched=unmatched, per_month=per_month)


# --- Facility directory ---------------------------------------------------------

def directory_additions(sites, directory, client):
    """Directory rows for facilities with new notices that the 2022 directory
    lacks. Location comes from nSITE; existing facilities are never changed."""
    known = set(directory.srn)
    rows = []
    for site in sites:
        if site["srn"] in known or site["srn"] is None:
            continue
        county = (client.site_details(site["site_id"]).get("siteCnty") or "").title() or None
        address = ", ".join(p for p in [site.get("address"), site.get("city")] if p)
        if site.get("zip"):
            address = f"{address}, MI {str(site['zip'])[:5]}"
        lat, long = site.get("lat"), site.get("long")
        rows.append({"srn": site["srn"], "facility_name": site["facility_name"].upper(), "address_full": address,
                     "epa_class": None, "lat": lat, "long": long,
                     "geometry": f"[{long}, {lat}]" if lat is not None else None,
                     "facility_name_title": site["facility_name"], "city": (site.get("city") or "").title(),
                     "county": county, "epa_class_full": "Unknown", "epa_class_simple": "Unknown",
                     "vn_map_url": f"dashboard.planetdetroit.org/?srn={site['srn']}"})
        known.add(site["srn"])
    return pd.DataFrame(rows, columns=list(directory.columns))


def add_directory_details(rows, directory):
    """Fill class, county, city and address from the directory, as Shelby's file did."""
    info = directory[["srn", "epa_class", "city", "county", "address_full"]].drop_duplicates(subset="srn")
    merged = rows.drop(columns=[c for c in ["epa_class", "city", "county", "address_full"] if c in rows.columns])
    merged = merged.merge(info, how="left", on="srn")
    merged["county"] = merged.county.str.upper()
    merged["city"] = merged.city.str.strip().str.upper()
    return merged


# --- Status file (read by the page) and run report -----------------------------

def write_status(root, notices_added, recall, unmatched, now=None):
    now = now or pd.Timestamp(datetime.now(timezone("America/Detroit")))
    status = {"last_success": now.isoformat(), "notices_added": int(notices_added),
              "recall": recall, "unmatched_sites": unmatched,
              "recall_problem": any(r.get("flag") for r in recall)}
    out = Path(root) / "output"
    out.mkdir(parents=True, exist_ok=True)
    (out / "status.json").write_text(json.dumps(status, indent=1, default=str))
    (out / "status.js").write_text("var dataStatus = " + json.dumps(status, default=str) + ";\n")
    return status


def finish(client, months, root=".", now=None):
    """After the parser: run the completeness check and write the status file
    the page reads. Skipped entirely while collection is paused, so the page's
    stale-data banner appears and nobody mistakes old data for current."""
    root = Path(root)
    if (root / PAUSE_FILE).exists():
        print(f"{PAUSE_FILE} exists: not contacting MiEnviro, not updating status.")
        return "paused"
    if client is None:
        client = NSiteClient()
    now = now or pd.Timestamp(datetime.now(timezone("America/Detroit")))
    dataset = pd.read_csv(root / PARSED_FILE, usecols=["srn", "date"])
    current = now.strftime("%Y-%m")
    recall = [recall_check(client, m, dataset, current) for m in months]
    report_path = root / REPORT_FILE
    added = 0
    if report_path.exists():
        report = pd.read_csv(report_path)
        added = int(report.loc[report.run_date == now.strftime("%Y-%m-%d"), "new_notices"].sum())
    unmatched_path = root / "output" / "collector-unmatched.json"
    unmatched = json.loads(unmatched_path.read_text()) if unmatched_path.exists() else []
    status = write_status(root, added, recall, unmatched, now=now)
    for r in recall:
        print(f"Completeness {r['month']}: {r['found']} of {r['expected']} facilities"
              + (f" — CHECK: missing {', '.join(r['missing'])}" if r["flag"] else ""))
    return status


def _append_report(root, entries):
    path = Path(root) / REPORT_FILE
    old = pd.read_csv(path) if path.exists() else pd.DataFrame()
    pd.concat([pd.DataFrame(entries), old], ignore_index=True).to_csv(path, index=False)


# --- The run ---------------------------------------------------------------------

def run(client, months, root="."):
    """Collect `months` and update the documents file and directory.
    Returns "paused", or the number of new notices."""
    root = Path(root)
    if (root / PAUSE_FILE).exists():
        print(f"{PAUSE_FILE} exists: collection is paused. Not contacting MiEnviro.")
        return "paused"
    if client is None:
        client = NSiteClient()

    documents_path = root / DOCUMENTS_FILE
    existing = pd.read_csv(documents_path) if documents_path.exists() else pd.DataFrame(columns=DOCUMENT_COLUMNS)
    parsed = pd.read_csv(root / PARSED_FILE, usecols=["doc_url"])
    known_urls = set(existing.doc_url) | set(parsed.doc_url)
    known_records = set(existing.nsite_record.dropna()) if "nsite_record" in existing else set()

    result = collect(client, months, known_urls, known_records)

    directory_path = root / DIRECTORY_FILE
    directory = pd.read_csv(directory_path)
    additions = directory_additions(result.sites, directory, client)
    if len(additions):
        directory = pd.concat([directory, additions], ignore_index=True)
        directory.to_csv(directory_path, index=False)

    new_rows = add_directory_details(result.rows, directory) if len(result.rows) else result.rows
    combined = new_rows if existing.empty else pd.concat([existing, new_rows], ignore_index=True)
    combined["date"] = pd.to_datetime(combined.date)
    combined = combined.drop_duplicates(subset="doc_url").sort_values("date", ascending=False)
    combined.reindex(columns=DOCUMENT_COLUMNS).to_csv(documents_path, index=False)

    run_date = datetime.now(timezone("America/Detroit")).strftime("%Y-%m-%d")
    by_month = result.rows.assign(month=result.rows.date.dt.strftime("%Y-%m")) if len(result.rows) else None
    _append_report(root, [{
        "run_date": run_date, "month": m["month"], "sites_with_any_notice": m["sites_with_any_notice"],
        "new_notices": int((by_month.month == m["month"]).sum()) if by_month is not None else 0,
        "new_facilities": len(additions), "unmatched_notices": sum(1 for u in result.unmatched if u["date"][:7] == m["month"]),
        "requests_this_run": getattr(client, "requests_made", None)} for m in result.per_month])

    (root / "output" / "collector-unmatched.json").write_text(json.dumps(result.unmatched, indent=1))
    print(f"Collected {len(new_rows)} new violation notices for {', '.join(months)}; "
          f"{len(additions)} new facilities; {len(result.unmatched)} notices at sites without an EGLE ID; "
          f"{getattr(client, 'requests_made', '?')} requests.")
    return len(new_rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--months", help="YYYY-MM or YYYY-MM:YYYY-MM (default: last month and this month)")
    parser.add_argument("--finish", action="store_true",
                        help="after the parser: completeness check + status file for the page")
    args = parser.parse_args(argv)
    if args.months:
        start, _, end = args.months.partition(":")
        months = months_between(start, end or start)
    else:
        months = nightly_months(datetime.now(timezone("America/Detroit")))
    if args.finish:
        finish(None, months)
        return 0
    outcome = run(None, months)
    return 0 if outcome == "paused" or isinstance(outcome, int) else 1


if __name__ == "__main__":
    sys.exit(main())
