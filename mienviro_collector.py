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
Roughly 100 to 250 requests a night (two searches per month, see find_sites),
one second apart, identified as Planet Detroit.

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
RECORDS_FILE = "output/collector-records.json"  # this run's records, for the completeness check

# nSITE filter names, found by testing against known counts on 2026-12-31.
# nSITE ignores a filter name it doesn't know (and returns every site), which
# is why find_sites() refuses implausibly large months.
SITE_TYPE_FILTER = "1H_Site Type"
ISSUE_DATE_FILTER = "4C_Compliance Notice Issue Date"
ENFORCEMENT_FILTER = "4A_Enforcement Type"
# The site-type filter matches only sites whose type is exactly this one value,
# so it misses Title V majors ("Air - Air Facility,Air - Title V Facility").
# Each month therefore runs two searches (see find_sites).
SITE_TYPE = "Air - Air Facility"
MAX_SITES_PER_MONTH = 1500  # unfiltered months run about 100-400; an ignored date filter returns 30,000+
MAX_CLUSTER_DEPTH = 6
CLUSTER_MARGIN = 0.002  # degrees (~200 m) added around a cluster's area; a zero-size area is rejected
LOOKBACK_MONTHS = 3  # notice files are often created weeks before the issue date
UNPOSTED_GRACE_DAYS = 14  # EGLE often posts the notice days after its cover email

# Michigan, generously (south, north, west, east)
MICHIGAN_BBOX = (41.5, 48.4, -90.5, -82.1)

ENFORCEMENT_CATEGORY = "Air Enforcement Documents"
# "Violation Notice", "Second Violation Notice", and variants such as
# "Violation Notice - After the Fact" or "Second Violation Notice – Egregious".
# Deliberately excludes "... Response" (the company's reply).
NOTICE_TYPE = re.compile(r"^(Second )?Violation Notice(\s*[-–]\s*(?!.*Response).+)?$")
SRN_IN_NAME = re.compile(r"\(([A-Z]\d{4})\)\s*$")
SRN_AT_START = re.compile(r"^\s*([A-Z]\d{4})[_ ]")      # "P1075_Violation Notice_06-18-2024"
NUMBERED_RECORD = re.compile(r"^[A-Z]+-\d+$")           # VN-019999, SVN-02021 (not legacy 24860126)

DOCUMENT_COLUMNS = ["date", "year", "facility_name", "doc_type", "type_name", "doc_url", "srn", "epa_class",
                    "city", "zip", "county", "type_simple", "address_full", "nsite_doc_id", "nsite_category",
                    "nsite_site_id", "nsite_record", "nsite_doc_name", "notice_type", "posted_note"]


class CollectorError(RuntimeError):
    """Something about MiEnviro's answer is wrong enough that we should stop."""


# --- Small helpers -----------------------------------------------------------

def is_violation_notice(doc):
    return (doc.get("docMgmtCategory") == ENFORCEMENT_CATEGORY
            and bool(NOTICE_TYPE.match((doc.get("docMgmtSourcetype") or "").strip())))


# Cover emails, company replies and other correspondence filed under a notice
# record. Built from real file names (Dec 31, 2026 backfill review). "Response"
# in any form is excluded except "in response to", which EGLE uses in notice
# names ("...First Violation Notice in response to [an inspection]", N5345).
NOT_THE_NOTICE = re.compile(
    r"(?<!in )\brespons|respond|(?<![a-z])r(?:vn|nv)(?![a-z])|(?<![a-z])nov(?![a-z])|^re[_:]\s|e-?mails?\b|letter to|extension|follow[ -]?up"
    r"|reminder|abatement plan|picture",  # not "copy": N8081's notice is saved as "..._COPY.docx"
    re.IGNORECASE)
# EGLE's cover emails are often saved as a file named just "Violation
# Notice.docx" (N1662, P1496, E8117); real notices carry an ID, date or number.
COVER_EMAIL_NAME = re.compile(r"^\s*violation notice(\.docx?)?\s*$", re.IGNORECASE)
MENTIONS_NOTICE = re.compile(r"violation notice|\bvn\b", re.IGNORECASE)


def pick_notice(record_docs):
    """From all documents filed under one violation-notice record, the notice
    itself. Never an email (.msg), a reply, an extension or a follow-up.
    Prefer a file whose name or description says "violation notice" or "VN"
    (B7357, N7379, P0727 showed that "newest file without a description" can
    be a follow-up letter); failing that, a file with no description.
    If several qualify, the newest: a second notice's record also holds a
    copy of the earlier first notice for reference (SVN-02021, P1383).
    None if the record holds only attachments."""
    def text(d):
        return f"{d.get('docMgmtDocName') or ''} {d.get('docMgmtDocDescr') or ''}"
    usable = [d for d in record_docs
              if not (d.get("docMgmtDocName") or "").lower().strip().endswith(".msg")
              and not NOT_THE_NOTICE.search(text(d))
              and not COVER_EMAIL_NAME.match(d.get("docMgmtDocName") or "")]
    plain = [d for d in usable if not (d.get("docMgmtDocDescr") or "").strip()]
    named = [d for d in usable if MENTIONS_NOTICE.search(text(d))]
    candidates = named or plain
    if not candidates:
        return None
    return max(candidates, key=lambda d: (d.get("docMgmtDocRvcdCreatedDate") or "", d.get("docMgmtDocMgmtId") or ""))


# EGLE's cover email for a notice: "Violation Notice Email.docx", a file named
# just "Violation Notice.docx", or an email whose description says the notice
# was emailed ("Emailed Violation Notice to ..."). Replies don't count.
SENT_EMAIL_NAME = re.compile(r"violation notice email|^\s*violation notice(\.docx?)?\s*$", re.IGNORECASE)
EMAILED_DESCR = re.compile(r"emailed\s+(the\s+)?(violation notice|vn)\b", re.IGNORECASE)


def notice_sent_evidence(record_docs):
    """For a record with no notice file: EGLE's own cover email showing the
    notice was sent, or None. (Nina, Dec 31 2026: such cases are public, shown
    with a careful note; records holding only replies or unrelated papers are not.)"""
    evidence = [d for d in record_docs
                if SENT_EMAIL_NAME.search(d.get("docMgmtDocName") or "")
                or (re.search(r"\.(msg|eml)\s*$", d.get("docMgmtDocName") or "", re.IGNORECASE)
                    and EMAILED_DESCR.search(d.get("docMgmtDocDescr") or ""))]
    if not evidence:
        return None
    return min(evidence, key=lambda d: d.get("docMgmtDocRvcdCreatedDate") or "")


def facility_documents_url(site_id, record):
    """MiEnviro's page listing a facility's documents (the #record keeps each
    entry's link unique). Used where EGLE posted no notice PDF."""
    return f"{NSITE}/nsite/DEFAULT/map/results/detail/{site_id}/Documents#{record}"


def unposted_note(record):
    return (f"EGLE's records show this violation notice was sent (case {record}), but EGLE has not posted "
            f"the notice itself in MiEnviro, so what it cited isn't available. The link opens the facility's "
            f"documents in MiEnviro.")


def notice_name_key(name):
    """A notice's file name reduced to what identifies it: no extension, no
    "_COPY", case and punctuation ignored. EGLE sometimes files one notice
    under two case numbers (N0034), or a copy under a second case (N8081)."""
    stem = re.sub(r"\.(docx?|pdf|msg|eml)\s*$", "", (name or "").strip(), flags=re.IGNORECASE)
    stem = re.sub(r"[_\s-]*copy\d*$", "", stem, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", " ", stem.lower()).strip()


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
            edges = (item.get("minLat"), item.get("maxLat"), item.get("minLong"), item.get("maxLong"))
            if depth < MAX_CLUSTER_DEPTH and None not in edges:
                south, north, west, east = edges
                inner = (south - CLUSTER_MARGIN, north + CLUSTER_MARGIN, west - CLUSTER_MARGIN, east + CLUSTER_MARGIN)
                if inner != bbox:
                    try:
                        _expand(client, filters, inner, depth + 1, found)
                    except requests.HTTPError as error:
                        print(f"  Zoomed search rejected ({error}); using the cluster's own list.")
            # Anything the zoomed search still didn't return individually is
            # kept from the cluster list (no coordinates, which only matter for
            # facilities new to the directory).
            for member in json.loads(item["clusterSites"]):
                found.setdefault(str(member["siteId"]), _site_record(member))
    return answer


def find_sites(client, month):
    """Air facilities with a compliance notice issued in `month`, from two searches:
      1. no site-type filter, keeping sites with an EGLE ID (SRN) in the name,
         which catches Title V majors that carry two site types;
      2. the "Air - Air Facility" filter, keeping every site, which catches air
         sites without an SRN in the name (reported, never mapped).
    Sites without an SRN from search 1 (wetlands, wastewater, etc.) are skipped
    so their document lists are never requested."""
    found = {}
    for filters, keep in (({ISSUE_DATE_FILTER: month}, lambda s: s["srn"] is not None),
                          ({SITE_TYPE_FILTER: SITE_TYPE, ISSUE_DATE_FILTER: month}, lambda s: True)):
        sites = {}
        top = _expand(client, filters, MICHIGAN_BBOX, 0, sites)
        total = top.get("totalSiteCount") or 0
        if total > MAX_SITES_PER_MONTH:
            raise CollectorError(
                f"nSITE returned {total} sites for {month}; the issue-date filter was probably ignored "
                f"(renamed?). Stopping rather than pulling every site.")
        for site_id, site in sites.items():
            if keep(site):
                found.setdefault(site_id, site)
    return list(found.values())


# The logo's "EGLE" can land mid-phrase: "DEPARTMENT OF EGLE ENVIRONMENT, GREAT LAKES".
LETTERHEAD = re.compile(r"STATE\s+OF\s+MICHIGAN.{0,60}?ENVIRONMENT,?\s+GREAT\s+LAKES", re.IGNORECASE | re.DOTALL)


def without_letterhead(rows):
    """Published notices whose text doesn't open with EGLE's letterhead, so
    probably a cover email or reply that got through. Scans with no text are
    fine (the PDF is linked). Returns "SRN url" strings for review."""
    flagged = []
    for row in rows.itertuples():
        text = row.full_text if isinstance(row.full_text, str) else ""
        if text.strip() and not LETTERHEAD.search(text[:400]):
            flagged.append(f"{row.srn} {row.doc_url}")
    return flagged


def recall_summary(records, dataset_urls, current_month):
    """Completeness, per month: every violation-notice record MiEnviro showed
    for the facilities we checked should be in the published dataset.
    (MiEnviro's own facility filters can't answer this: they match a facility
    with a violation notice at any time plus any compliance letter that month.)
    Sites with no EGLE ID are listed separately; they can't go on the map."""
    months = {}
    for r in records:
        if r["status"] in ("no_egle_id", "other_facility", "waiting_for_notice", "duplicate"):
            continue
        m = months.setdefault(r["month"], {"month": r["month"], "expected": 0, "found": 0, "problems": [],
                                           "published_without_notice": []})
        m["expected"] += 1
        label = f"{r['record']} ({r['srn']})"
        if r["status"] == "no_notice_file":
            m["problems"].append(f"{label}: no notice file or cover email found")
        elif r.get("doc_url") in dataset_urls:
            m["found"] += 1
            if r["status"] == "sent_not_posted":
                m["published_without_notice"].append(label)
            if r["status"] == "notice_posted_later":
                m["problems"].append(f"{label}: EGLE has now posted the notice; replace the 'not posted' entry {r['doc_url']}")
        else:
            m["problems"].append(f"{label}: collected but not in the published data")
    summary = sorted(months.values(), key=lambda m: m["month"])
    for m in summary:
        m["flag"] = recall_flag(m["found"], m["expected"], m["month"], current_month)
    return summary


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
            "nsite_doc_name": doc.get("docMgmtDocName"), "posted_note": None,
            "notice_type": notice_type}


@dataclass
class CollectionResult:
    rows: pd.DataFrame
    records: list = field(default_factory=list)     # every violation-notice record seen, and what happened to it
    sites: list = field(default_factory=list)       # facilities with at least one new notice
    unmatched: list = field(default_factory=list)   # notices at sites with no EGLE ID in the name
    per_month: list = field(default_factory=list)   # what each month's search returned


def collect(client, months, known_urls, known_records=None, today=None, known_names=None):
    """known_records: {record number: the notice link we stored for it}.
    known_names: {(srn, notice_name_key)} of notices already collected."""
    known_records = known_records or {}
    names_seen = set(known_names or ())
    today = pd.Timestamp(today or datetime.now(timezone("America/Detroit")).date()).tz_localize(None)
    earliest = (pd.Period(min(months), freq="M") - LOOKBACK_MONTHS).to_timestamp()
    sites = {}
    per_month = []
    for month in months:
        found = find_sites(client, month)
        print(f"  {month}: {len(found)} air facilities with a compliance notice", flush=True)
        per_month.append({"month": month, "sites_with_any_notice": len(found)})
        for site in found:
            sites.setdefault(site["site_id"], site)

    rows, notice_sites, unmatched, seen = [], {}, [], []
    for site in sites.values():
        records = {}
        for doc in client.documents(site["site_id"]):
            if is_violation_notice(doc):
                key = doc.get("docMgmtSourcenumber") or doc.get("docMgmtDocMgmtId")
                records.setdefault(key, []).append(doc)
        # Picked notices first by numbered record, so a loose duplicate of the
        # same notice (same day, no record number; B7357) can be recognised.
        numbered_days = set()
        def numbered(key):
            return bool(NUMBERED_RECORD.match(str(key)))
        for record_number, record_docs in sorted(records.items(), key=lambda kv: not numbered(kv[0])):
            notice = pick_notice(record_docs)
            if notice is not None:
                day = (notice.get("docMgmtDocRvcdCreatedDate") or "")[:10]
                if numbered(record_number):
                    numbered_days.add(day)
                elif day in numbered_days:
                    continue  # same notice filed twice (numbered record + legacy/loose copy)
            evidence = notice_sent_evidence(record_docs) if notice is None else None
            dated = notice or evidence or max(record_docs, key=lambda d: d.get("docMgmtDocRvcdCreatedDate") or "")
            date = pd.to_datetime((dated.get("docMgmtDocRvcdCreatedDate") or "")[:10], errors="coerce")
            if pd.isna(date) or date < earliest:
                continue  # an older case; outside this run's window
            url = (notice.get("docMgmtDocurl") or f"{NSITE}/ncore/downloadpdf/{notice.get('docMgmtDocMgmtId')}") if notice else None
            entry = {"record": record_number, "month": date.strftime("%Y-%m"), "srn": site["srn"],
                     "site_name": site["site_name"], "doc_url": url}
            named_for = SRN_AT_START.match((notice or {}).get("docMgmtDocName") or "")
            if site["srn"] is None:
                entry["status"] = "no_egle_id"
                if notice:
                    unmatched.append({"site_name": site["site_name"], "site_id": site["site_id"],
                                      "date": date.strftime("%Y-%m-%d"), "doc_url": url})
            elif notice is None and evidence is not None:
                placeholder = facility_documents_url(site["site_id"], record_number)
                entry["doc_url"] = known_records.get(record_number, placeholder)
                if record_number in known_records or placeholder in known_urls:
                    entry["status"] = "already_had"
                elif (today - date).days < UNPOSTED_GRACE_DAYS:
                    entry["status"] = "waiting_for_notice"
                    entry["doc_url"] = None
                else:
                    entry["status"] = "sent_not_posted"
                    row = _row(evidence, site, earliest)
                    row.update(doc_url=placeholder, nsite_doc_id=None, nsite_doc_name=evidence.get("docMgmtDocName"),
                               posted_note=unposted_note(record_number))
                    rows.append(row)
                    notice_sites[site["site_id"]] = site
            elif notice is None:
                entry["status"] = "no_notice_file"
            elif "/map/results/detail/" in str(known_records.get(record_number, "")):
                # We published a "sent, not posted" entry; EGLE has since posted
                # the notice. Flag it so a person replaces the entry (never two
                # entries for one notice).
                entry["status"] = "notice_posted_later"
                entry["doc_url"] = known_records[record_number]
            elif named_for and named_for.group(1) != site["srn"]:
                entry["status"] = "other_facility"  # misfiled; never pin it on this facility
            elif record_number in known_records:
                entry["status"] = "already_had"
                entry["doc_url"] = known_records[record_number]
            elif url in known_urls:
                entry["status"] = "already_had"
            elif notice.get("docMgmtDocName") and \
                    (site["srn"], notice_name_key(notice.get("docMgmtDocName"))) in names_seen:
                entry["status"] = "duplicate"  # same notice filed under another case number
            else:
                entry["status"] = "collected"
                rows.append(_row(notice, site, earliest))
                notice_sites[site["site_id"]] = site
                if notice.get("docMgmtDocName"):
                    names_seen.add((site["srn"], notice_name_key(notice.get("docMgmtDocName"))))
            seen.append(entry)

    row_columns = ["date", "year", "facility_name", "doc_type", "type_name", "doc_url", "srn", "type_simple",
                   "nsite_doc_id", "nsite_category", "nsite_site_id", "nsite_record", "nsite_doc_name", "notice_type",
                   "posted_note"]
    frame = pd.DataFrame(rows, columns=row_columns)
    if len(frame):
        frame = frame.drop_duplicates(subset="doc_url").sort_values(["date", "srn"]).reset_index(drop=True)
    return CollectionResult(rows=frame, records=seen, sites=list(notice_sites.values()), unmatched=unmatched,
                            per_month=per_month)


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

def write_status(root, notices_added, recall, unmatched, now=None, needs_review=()):
    now = now or pd.Timestamp(datetime.now(timezone("America/Detroit")))
    status = {"last_success": now.isoformat(), "notices_added": int(notices_added),
              "recall": recall, "unmatched_sites": unmatched,
              "recall_problem": any(r.get("flag") for r in recall),
              "needs_review": list(needs_review)}
    out = Path(root) / "output"
    out.mkdir(parents=True, exist_ok=True)
    (out / "status.json").write_text(json.dumps(status, indent=1, default=str))
    (out / "status.js").write_text("var dataStatus = " + json.dumps(status, default=str) + ";\n")
    return status


def finish(months, root=".", now=None):
    """After the parser: the completeness check and the status file the page
    reads. Makes no requests. Skipped while collection is paused, so the
    page's stale-data banner appears and nobody mistakes old data for current."""
    root = Path(root)
    if (root / PAUSE_FILE).exists():
        print(f"{PAUSE_FILE} exists: collection paused, not updating status.")
        return "paused"
    now = now or pd.Timestamp(datetime.now(timezone("America/Detroit")))
    dataset = pd.read_csv(root / PARSED_FILE)
    dataset_urls = set(dataset.doc_url)
    records_path = root / RECORDS_FILE
    records = json.loads(records_path.read_text()) if records_path.exists() else []
    collected_urls = {r["doc_url"] for r in records if r["status"] == "collected"}
    needs_review = without_letterhead(dataset[dataset.doc_url.isin(collected_urls)]) if "full_text" in dataset else []
    recall = recall_summary(records, dataset_urls, now.strftime("%Y-%m"))
    report_path = root / REPORT_FILE
    added = 0
    if report_path.exists():
        report = pd.read_csv(report_path)
        added = int(report.loc[report.run_date == now.strftime("%Y-%m-%d"), "new_notices"].sum())
    unmatched_path = root / "output" / "collector-unmatched.json"
    unmatched = json.loads(unmatched_path.read_text()) if unmatched_path.exists() else []
    status = write_status(root, added, recall, unmatched, now=now, needs_review=needs_review)
    for item in needs_review:
        print(f"Review: no EGLE letterhead, may not be a notice: {item}")
    for r in recall:
        line = f"Completeness {r['month']}: {r['found']} of {r['expected']} notice records published"
        print(line + (" — CHECK: " + "; ".join(r["problems"]) if r["problems"] else ""))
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
    known_records = ({str(k): u for k, u in zip(existing.nsite_record, existing.doc_url) if pd.notna(k)}
                     if "nsite_record" in existing else {})

    known_names = ({(srn, notice_name_key(n)) for srn, n in zip(existing.srn, existing.nsite_doc_name)
                    if isinstance(n, str)} if "nsite_doc_name" in existing else set())

    result = collect(client, months, known_urls, known_records, known_names=known_names)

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
    (root / RECORDS_FILE).write_text(json.dumps(result.records, indent=1))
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
        finish(months)
        return 0
    outcome = run(None, months)
    return 0 if outcome == "paused" or isinstance(outcome, int) else 1


if __name__ == "__main__":
    sys.exit(main())
