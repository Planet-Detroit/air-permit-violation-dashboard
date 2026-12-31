"""Tests for the MiEnviro collector. Run: python -m pytest test_mienviro_collector.py

The fixture (fixtures/nsite-2026-11.json) is a real MiEnviro response recorded
on 2026-12-31: the 12 air facilities that got a compliance notice in November
2026 and each one's full document list. No test here touches the internet.
"""
import json
from pathlib import Path

import pandas as pd
import pytest

import mienviro_collector as mc

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "nsite-2026-11.json").read_text())


class FakeClient:
    """Answers like MiEnviro, from the recorded fixture. Counts every call so
    tests can check how many requests the collector would make."""

    def __init__(self, search_response=FIXTURE["search"], documents=FIXTURE["documents"], details=None):
        self.search_response = search_response
        self.docs = documents
        self.details = details or {}
        self.calls = []

    def search(self, filters, bbox):
        self.calls.append(("search", dict(filters), bbox))
        if callable(self.search_response):
            return self.search_response(filters, bbox)
        return self.search_response

    def documents(self, site_id):
        self.calls.append(("documents", site_id))
        return self.docs.get(site_id, {"queryResults": []})["queryResults"]

    def site_details(self, site_id):
        self.calls.append(("details", site_id))
        return self.details.get(site_id, {})


def doc(sourcetype, category="Air Enforcement Documents", date="2026-11-17T00:00:00.0000000-05:00", doc_id="1",
        name="X_Air Violation Notice_111726", descr=None, record="VN-1"):
    return {"docMgmtSourcetype": sourcetype, "docMgmtCategory": category,
            "docMgmtDocRvcdCreatedDate": date, "docMgmtDocMgmtId": doc_id, "docMgmtDocName": name,
            "docMgmtDocDescr": descr, "docMgmtSourcenumber": record,
            "docMgmtDocurl": f"https://mienviro.michigan.gov/ncore/downloadpdf/{doc_id}"}


# --- Which documents count as violation notices -----------------------------

@pytest.mark.parametrize("sourcetype", [
    "Violation Notice", "Second Violation Notice", "Violation Notice - After the Fact",
    "Violation Notice - Order to Restore", "Second Violation Notice – Egregious",
])
def test_every_kind_of_violation_notice_counts(sourcetype):
    assert mc.is_violation_notice(doc(sourcetype))


@pytest.mark.parametrize("sourcetype,category", [
    ("Schedule - Violation Notice Response", "Form Submission Attachments"),  # the company's reply
    ("Violation Notice Response", "Air Enforcement Documents"),
    ("Administrative Consent Order", "Air Enforcement Documents"),
    ("Enforcement Notice", "Air Enforcement Documents"),
    ("STIP Demand", "Air Enforcement Documents"),
    ("Air Permit to Install", "Air Permit to Install Documents"),
    ("Violation Notice", "Air Evaluation Documents"),  # wrong category
])
def test_other_documents_are_ignored(sourcetype, category):
    assert not mc.is_violation_notice(doc(sourcetype, category))


def test_the_notice_is_picked_from_the_papers_filed_with_it():
    # EGLE files cover emails, the company's replies and logs under the same
    # violation-notice record. The notice is the file with no description
    # that is not an email. (Real names from the N7817 and P1711 records.)
    record = [
        doc("Violation Notice", doc_id="email", date="2026-11-16T00:00:00-05:00",
            name="MiEnviro Portal - Violation Notice - VN-019999.msg", descr="Emailed Kimberly Weber VN"),
        doc("Violation Notice", doc_id="body", date="2026-11-16T00:00:00-05:00",
            name="N7817_Email Body Jordan Development Company LLC.docx", descr="N7817_ Email Body for VN"),
        doc("Violation Notice", doc_id="notice", date="2026-10-19T00:00:00-04:00", name="N7817_ Violation Notice 11-16-26"),
        doc("Violation Notice", doc_id="reply", date="2026-12-14T00:00:00-05:00",
            name="Re_ RAYN-DQHJ-QRR - Follow up to Violation Notice.msg", descr="Follow up email - Response from Company"),
    ]
    assert mc.pick_notice(record)["docMgmtDocMgmtId"] == "notice"
    assert mc.pick_notice(record[:2]) is None  # only emails: no notice to report


def test_a_second_notice_is_picked_over_the_old_copy_filed_with_it():
    # Real case, record SVN-02021: the second notice plus a copy of the 2025
    # first notice. The record's notice is the newer letter.
    record = [doc("Second Violation Notice", doc_id="copy", date="2025-09-04T00:00:00-04:00",
                  name="P1383 Air Violation Notice_09122_COPY5"),
              doc("Second Violation Notice", doc_id="second", date="2026-08-04T00:00:00-04:00",
                  name="P1383_Air Second Violation Notice_100126")]
    assert mc.pick_notice(record)["docMgmtDocMgmtId"] == "second"


def test_a_notice_with_a_description_is_still_found():
    # Real case, record VN-017233 (N5345): the notice itself has a description.
    record = [doc("Violation Notice", doc_id="n5345", date="2025-04-04T00:00:00-04:00",
                  name="N5345 VN No. 1 – First Violation Notice in response to", descr="N5345 Violation Notice")]
    assert mc.pick_notice(record)["docMgmtDocMgmtId"] == "n5345"


def test_replies_and_extensions_are_never_picked_even_with_a_vn_name():
    record = [doc("Violation Notice", doc_id="rvn", name="Update Response Letter - Signed.pdf", descr="Updated RVN"),
              doc("Violation Notice", doc_id="ext", name="Extension request for VN-020137.pdf", descr="Extension granted"),
              doc("Violation Notice", doc_id="log", name="WP Load Logs .pdf", descr="Loading/unloading log"),
              doc("Violation Notice", doc_id="reply", name="Response to Violation Notice VN-017233.pdf", descr="Company reply")]
    assert mc.pick_notice(record) is None


def test_every_record_seen_is_accounted_for():
    # Completeness: each violation-notice record MiEnviro shows (in the window)
    # is either collected, already in our data, or listed as a problem.
    result = mc.collect(FakeClient(), ["2026-11"], known_urls=set())
    statuses = {r["record"]: r["status"] for r in result.records}
    assert statuses["VN-019999"] == "collected"
    assert statuses["VN-020064"] == "no_egle_id"  # Rust Doctors
    assert set(statuses.values()) <= {"collected", "already_had", "no_notice_file", "no_egle_id"}
    assert sum(1 for v in statuses.values() if v == "collected") == len(result.rows)


def test_facility_id_and_name_come_from_the_site_name():
    assert mc.srn_from_site_name("Aurorium Zeeland LLC (B2817)") == "B2817"
    assert mc.facility_name_from_site_name("Aurorium Zeeland LLC (B2817)") == "Aurorium Zeeland LLC"
    assert mc.srn_from_site_name("Rust Doctors Restoration") is None


def test_coordinates_come_from_the_map_point():
    assert mc.point_from_wkt("POINT(-86.012 42.8164)") == (42.8164, -86.012)
    assert mc.point_from_wkt(None) == (None, None)


def test_month_ranges():
    assert mc.months_between("2024-11", "2025-02") == ["2024-11", "2024-12", "2025-01", "2025-02"]
    # The nightly run looks at last month and this month, so a missed night catches up.
    assert mc.nightly_months(pd.Timestamp("2027-01-03")) == ["2026-12", "2027-01"]


# --- Collecting a month (recorded November 2026 data) -----------------------

def test_november_2026_finds_every_violation_notice():
    client = FakeClient()
    result = mc.collect(client, ["2026-11"], known_urls=set())
    rows = result.rows
    # Counted by hand from the fixture: twelve notice records created since
    # August (November plus the 3-month look-back), eleven at facilities with
    # an EGLE ID, plus one at Rust Doctors (no ID).
    assert len(rows) == 11
    assert rows.doc_url.is_unique and rows.nsite_record.is_unique
    assert set(rows.srn) == {"B2817", "P1383", "B1950", "N1369", "N7817", "P1711", "P1607", "N0911", "N8081", "P0663"}
    assert set(rows.type_simple) == {"VN"}
    assert set(rows.notice_type) == {"Violation Notice", "Second Violation Notice"}
    # No emails, cover letters or company replies.
    assert not rows.doc_url.str.endswith(("644754", "430892", "712789", "181817", "892958")).any()
    # A facility whose name carries no EGLE ID is reported, never silently dropped.
    assert [s["site_name"] for s in result.unmatched] == ["Rust Doctors Restoration"]


def test_rows_have_the_columns_the_parser_reads():
    rows = mc.collect(FakeClient(), ["2026-11"], known_urls=set()).rows
    for column in ["date", "year", "facility_name", "doc_url", "srn", "type_simple", "type_name",
                   "nsite_doc_id", "nsite_site_id", "nsite_record", "notice_type"]:
        assert column in rows.columns


def test_notices_already_collected_are_not_added_again():
    first = mc.collect(FakeClient(), ["2026-11"], known_urls=set()).rows
    by_url = mc.collect(FakeClient(), ["2026-11"], known_urls=set(first.doc_url)).rows
    by_record = mc.collect(FakeClient(), ["2026-11"], known_urls=set(), known_records=dict(zip(first.nsite_record, first.doc_url))).rows
    assert len(by_url) == 0 and len(by_record) == 0


def test_older_notices_outside_the_look_back_are_left_alone():
    # The same facilities have notices from 2025 and early 2026; asking for
    # November reaches back three months (to August), no further.
    rows = mc.collect(FakeClient(), ["2026-11"], known_urls=set()).rows
    assert rows.date.min() >= pd.Timestamp("2026-08-01")


def test_a_notice_created_before_its_issue_month_is_still_found():
    # N7817's notice file was created Oct 19 and issued Nov 16; the nightly
    # run for November must still pick it up.
    rows = mc.collect(FakeClient(), ["2026-11", "2026-12"], known_urls=set()).rows
    assert "VN-019999" in set(rows.nsite_record)


def test_one_document_request_per_facility_per_run():
    client = FakeClient()
    mc.collect(client, ["2026-10", "2026-11"], known_urls=set())
    doc_calls = [c for c in client.calls if c[0] == "documents"]
    assert len(doc_calls) == len({c[1] for c in doc_calls}) == 12


def test_each_month_runs_an_unfiltered_search_and_an_air_facility_search():
    # MiEnviro's site-type filter matches only sites with exactly that one
    # type, so Title V majors ("Air - Air Facility,Air - Title V Facility")
    # never matched; found Dec 31 2026 when 22 notices at majors were missing.
    client = FakeClient()
    mc.collect(client, ["2026-11"], known_urls=set())
    searches = [c[1] for c in client.calls if c[0] == "search" and c[2] == mc.MICHIGAN_BBOX]
    assert {mc.ISSUE_DATE_FILTER: "2026-11"} in searches
    assert {mc.SITE_TYPE_FILTER: "Air - Air Facility", mc.ISSUE_DATE_FILTER: "2026-11"} in searches


def test_a_title_v_major_found_only_without_the_type_filter_is_collected():
    major = {"siteId": "coke", "siteName": "EES Coke Battery, LLC (P0408)", "geographyWKT": "POINT(-83.1 42.3)"}
    wetland = {"siteId": "wet", "siteName": "Smith Wetland Permit", "geographyWKT": "POINT(-84 43)"}
    rust = {"siteId": "rust", "siteName": "Rust Doctors Restoration", "geographyWKT": "POINT(-83.9 42.6)"}

    def answer(filters, bbox):
        if mc.SITE_TYPE_FILTER in filters:          # exact-type search: no majors
            return {"totalSiteCount": 1, "insertUpdateList": [rust]}
        return {"totalSiteCount": 3, "insertUpdateList": [major, wetland, rust]}

    docs = {"coke": {"queryResults": [doc("Violation Notice", doc_id="vn", name="P0408_Air Violation Notice_111224",
                                          date="2026-11-12T00:00:00-05:00", record="VN-1")]}}
    client = FakeClient(search_response=answer, documents=docs)
    rows = mc.collect(client, ["2026-11"], known_urls=set()).rows
    assert list(rows.srn) == ["P0408"]
    read = {c[1] for c in client.calls if c[0] == "documents"}
    assert read == {"coke", "rust"}   # the no-ID non-air site is never read


def test_a_suspiciously_large_month_stops_the_run():
    # MiEnviro silently ignores a filter it doesn't recognise and returns every
    # site. If EGLE renames the date filter, a "month" would suddenly hold
    # thousands of sites; the collector must stop instead of pulling them all.
    huge = {"totalSiteCount": 30000, "insertUpdateList": []}
    with pytest.raises(mc.CollectorError, match="filter"):
        mc.collect(FakeClient(search_response=huge), ["2026-11"], known_urls=set())


def test_map_clusters_are_opened_up():
    # Statewide searches group nearby sites into clusters that carry only
    # names and IDs. The collector re-searches each cluster's own area.
    cluster = {"siteId": None, "clusterCount": 2, "minLat": 42.3, "maxLat": 42.6, "minLong": -83.2, "maxLong": -82.9,
               "clusterSites": json.dumps([{"siteId": "a", "siteName": "A Co (N0001)"}, {"siteId": "b", "siteName": "B Co (N0002)"}])}
    single = {"siteId": "c", "siteName": "C Co (N0003)", "geographyWKT": "POINT(-85 43)", "siteAddress": "1 Main", "city": "X", "zip": "49000"}
    inside = [{"siteId": "a", "siteName": "A Co (N0001)", "geographyWKT": "POINT(-83 42.4)", "siteAddress": "2 Elm", "city": "Y", "zip": "48000"},
              {"siteId": "b", "siteName": "B Co (N0002)", "geographyWKT": "POINT(-83.1 42.5)", "siteAddress": "3 Oak", "city": "Z", "zip": "48001"}]

    def answer(filters, bbox):
        if bbox == mc.MICHIGAN_BBOX:
            return {"totalSiteCount": 3, "insertUpdateList": [cluster, single]}
        return {"totalSiteCount": 2, "insertUpdateList": inside}

    sites = mc.find_sites(FakeClient(search_response=answer), "2026-11")
    assert {s["site_id"] for s in sites} == {"a", "b", "c"}
    assert all(s["lat"] is not None for s in sites)


# --- Facility directory ------------------------------------------------------

def directory():
    return pd.DataFrame([{"srn": "B2817", "facility_name": "AURORIUM ZEELAND LLC", "address_full": "old address",
                          "epa_class": "MINOR", "lat": 1.0, "long": 2.0, "geometry": "[2.0, 1.0]",
                          "facility_name_title": "Aurorium Zeeland LLC", "city": "Zeeland", "county": "Ottawa",
                          "epa_class_full": "True Minor Source", "epa_class_simple": "True Minor",
                          "vn_map_url": "dashboard.planetdetroit.org/?srn=B2817"}])


def test_new_facilities_are_added_and_existing_pins_stay_put():
    result = mc.collect(FakeClient(), ["2026-11"], known_urls=set())
    site_id = next(s["site_id"] for s in result.sites if s["srn"] == "P1711")
    client = FakeClient(details={site_id: {"siteCnty": "Osceola"}})
    added = mc.directory_additions(result.sites, directory(), client)
    assert "B2817" not in set(added.srn)  # existing facility untouched
    new = added.set_index("srn").loc["P1711"]
    assert new.county == "Osceola"
    assert new.lat and new.long and new.geometry == f"[{new.long}, {new.lat}]"
    assert new.epa_class_full == "Unknown"
    assert new.vn_map_url == "dashboard.planetdetroit.org/?srn=P1711"
    assert list(added.columns) == list(directory().columns)


# --- Recall check, pause switch, status file --------------------------------

def test_recall_flags_a_completed_month_below_95_percent():
    assert mc.recall_flag(found=18, expected=20, month="2026-10", current_month="2026-12") is True
    assert mc.recall_flag(found=19, expected=20, month="2026-10", current_month="2026-12") is False
    # The current month is still filling in, so it is reported but not flagged.
    assert mc.recall_flag(found=1, expected=20, month="2026-12", current_month="2026-12") is False
    assert mc.recall_flag(found=0, expected=0, month="2026-10", current_month="2026-12") is False


def test_pause_file_stops_collection_without_contacting_the_state(tmp_path):
    # If EGLE asks us to stop, creating PAUSE_COLLECTION halts every run.
    (tmp_path / mc.PAUSE_FILE).write_text("EGLE asked us to stop")
    client = FakeClient()
    outcome = mc.run(client, months=["2026-11"], root=tmp_path)
    assert outcome == "paused"
    assert client.calls == []


def test_status_file_records_the_run(tmp_path):
    mc.write_status(tmp_path, notices_added=3, recall=[{"month": "2026-11", "found": 8, "expected": 9, "flag": False}],
                    unmatched=[], now=pd.Timestamp("2026-12-31T09:00:00-05:00"))
    status = json.loads((tmp_path / "output" / "status.json").read_text())
    assert status["last_success"].startswith("2026-12-31")
    assert status["notices_added"] == 3
    js = (tmp_path / "output" / "status.js").read_text()
    assert js.startswith("var dataStatus = ")


def test_parser_reads_the_collector_output_not_shelbys_repo():
    parser = (Path(__file__).parent / "EGLE-AQD-violation-parser-mapbuilder.py").read_text()
    assert "srjouppi" not in parser
    assert "output/mienviro-documents.csv" in parser


def test_parser_counts_scanned_pdfs_without_crashing():
    # The counter must exist before the first scanned PDF adds to it;
    # otherwise the notice gets the generic "error with this PDF" text.
    parser = (Path(__file__).parent / "EGLE-AQD-violation-parser-mapbuilder.py").read_text()
    assert parser.index("unparsable_pdfs = 0") < parser.index("unparsable_pdfs = unparsable_pdfs + 1")


def test_recall_summary_flags_records_we_could_not_use_or_did_not_publish():
    records = [{"record": "VN-1", "month": "2026-10", "status": "collected", "doc_url": "u1", "srn": "N0001"},
               {"record": "VN-2", "month": "2026-10", "status": "already_had", "doc_url": "u2", "srn": "N0002"},
               {"record": "VN-3", "month": "2026-10", "status": "no_notice_file", "doc_url": None, "srn": "N0003"},
               {"record": "VN-4", "month": "2026-10", "status": "no_egle_id", "doc_url": "u4", "srn": None}]
    dataset_urls = {"u1", "u2"}
    summary = mc.recall_summary(records, dataset_urls, current_month="2026-12")
    october = summary[0]
    assert october["month"] == "2026-10"
    assert october["expected"] == 3 and october["found"] == 2   # no-ID sites can't be mapped; listed separately
    assert october["problems"] == ["VN-3 (N0003): no notice file or cover email found"]
    assert october["flag"] is True

    # A collected notice the parser failed to publish is a problem too.
    summary = mc.recall_summary(records[:1], set(), current_month="2026-12")
    assert summary[0]["found"] == 0 and "not in the published data" in summary[0]["problems"][0]


def test_finish_writes_status_but_not_when_paused(tmp_path):
    (tmp_path / "output").mkdir()
    pd.DataFrame({"srn": ["N0001"], "date": ["2026-11-03"], "doc_url": ["u1"]}).to_csv(
        tmp_path / mc.PARSED_FILE, index=False)
    pd.DataFrame({"run_date": ["2026-12-31"], "new_notices": [4]}).to_csv(tmp_path / mc.REPORT_FILE, index=False)
    (tmp_path / mc.RECORDS_FILE).write_text(json.dumps(
        [{"record": "VN-1", "month": "2026-11", "status": "collected", "doc_url": "u1", "srn": "N0001"}]))
    status = mc.finish(["2026-11"], root=tmp_path, now=pd.Timestamp("2026-12-31T09:00:00-05:00"))
    assert status["recall"][0]["found"] == 1 and status["recall_problem"] is False
    assert (tmp_path / "output" / "status.json").exists()

    (tmp_path / mc.PAUSE_FILE).write_text("stop")
    (tmp_path / "output" / "status.json").unlink()
    assert mc.finish(["2026-11"], root=tmp_path) == "paused"
    assert not (tmp_path / "output" / "status.json").exists()


def test_a_cluster_at_a_single_point_is_searched_with_a_small_margin():
    # Several permits at one address make a cluster whose area has zero size;
    # MiEnviro rejects that, so the collector widens it slightly.
    cluster = {"siteId": None, "minLat": 42.5, "maxLat": 42.5, "minLong": -83.1, "maxLong": -83.1,
               "clusterSites": json.dumps([{"siteId": "a", "siteName": "A (N0001)"}, {"siteId": "b", "siteName": "B (N0002)"}])}
    seen = []

    def answer(filters, bbox):
        seen.append(bbox)
        if bbox == mc.MICHIGAN_BBOX:
            return {"totalSiteCount": 2, "insertUpdateList": [cluster]}
        return {"totalSiteCount": 2, "insertUpdateList": [
            {"siteId": "a", "siteName": "A (N0001)", "geographyWKT": "POINT(-83.1 42.5)"},
            {"siteId": "b", "siteName": "B (N0002)", "geographyWKT": "POINT(-83.1 42.5)"}]}

    sites = mc.find_sites(FakeClient(search_response=answer), "2026-11")
    south, north, west, east = seen[1]
    assert south < 42.5 < north and west < -83.1 < east
    assert {s["site_id"] for s in sites} == {"a", "b"}


def test_a_rejected_zoom_in_falls_back_to_the_cluster_list():
    import requests
    cluster = {"siteId": None, "minLat": 42.3, "maxLat": 42.6, "minLong": -83.2, "maxLong": -82.9,
               "clusterSites": json.dumps([{"siteId": "a", "siteName": "A (N0001)"}])}

    def answer(filters, bbox):
        if bbox == mc.MICHIGAN_BBOX:
            return {"totalSiteCount": 1, "insertUpdateList": [cluster]}
        raise requests.HTTPError("400 Client Error: Bad Request")

    sites = mc.find_sites(FakeClient(search_response=answer), "2026-11")
    assert [s["srn"] for s in sites] == ["N0001"]


# Real records where "newest file without a description" picked the wrong paper.
@pytest.mark.parametrize("record,expected", [
    ([doc("Violation Notice", doc_id="vn", date="2024-09-05T00:00:00-04:00", name="P0727_Violation Notice_09-05-2024"),
      doc("Violation Notice", doc_id="rvn", date="2025-08-06T00:00:00-04:00",
          name="2024-9-26 Tribar-P5 RVN for 9-5 dynes VN(31120134.1).docx")], "vn"),
    ([doc("Violation Notice", doc_id="vn", date="2024-12-06T00:00:00-05:00", name="B7357 VN 12-6-24.pdf", descr="Violation Notice"),
      doc("Violation Notice", doc_id="reply", date="2024-12-24T00:00:00-05:00",
          name="Letter EGLE responding to NOV dated 12.6.24.pdf", descr="RVN"),
      doc("Violation Notice", doc_id="followup", date="2025-01-24T00:00:00-05:00", name="Follow up letter  01-24-2025.pdf")], "vn"),
    ([doc("Violation Notice", doc_id="vn", date="2025-07-23T00:00:00-04:00", name="N7379_Air Violation Notice_073025"),
      doc("Violation Notice", doc_id="body", date="2025-07-30T00:00:00-04:00", name="Email Body"),
      doc("Violation Notice", doc_id="reply", date="2025-08-05T00:00:00-04:00", name="EGLE VN Response Letter 8.5.25.pdf")], "vn"),
    ([doc("Violation Notice", doc_id="reply", date="2024-09-26T00:00:00-04:00",
          name="P0727_Violation Notice Response_09-26-2024")], None),
])
def test_the_notice_wins_over_replies_and_follow_ups(record, expected):
    picked = mc.pick_notice(record)
    assert (picked["docMgmtDocMgmtId"] if picked else None) == expected


def test_a_notice_filed_twice_on_the_same_day_is_kept_once():
    # B7357: the same notice under record VN-016866 and as a loose file.
    docs = {"site": {"queryResults": [
        doc("Violation Notice", doc_id="numbered", date="2024-12-06T00:00:00-05:00", name="B7357 VN 12-6-24.pdf",
            descr="Violation Notice", record="VN-016866"),
        doc("Violation Notice", doc_id="loose", date="2024-12-06T00:00:00-05:00", name="B7357_Violation Notice_12-06-2024",
            record=None)]}}
    search = {"totalSiteCount": 1, "insertUpdateList": [{"siteId": "site", "siteName": "Temperform LLC (B7357)",
                                                          "geographyWKT": "POINT(-83 42)"}]}
    rows = mc.collect(FakeClient(search_response=search, documents=docs), ["2024-12"], known_urls=set()).rows
    assert list(rows.nsite_doc_id) == ["numbered"]


def test_a_record_already_collected_is_checked_against_the_link_we_stored():
    first = mc.collect(FakeClient(), ["2026-11"], known_urls=set()).rows
    stored = dict(zip(first.nsite_record, first.doc_url))
    again = mc.collect(FakeClient(), ["2026-11"], known_urls=set(), known_records=stored)
    entry = next(r for r in again.records if r["record"] == "VN-019999")
    assert entry["status"] == "already_had" and entry["doc_url"] == stored["VN-019999"]


def test_the_document_name_is_kept_for_auditing():
    rows = mc.collect(FakeClient(), ["2026-11"], known_urls=set()).rows
    assert "N7817_ Violation Notice 11-16-26" in set(rows.nsite_doc_name)


@pytest.mark.parametrize("name", [
    "Violation Notice Email.docx", "2nd Violation Notice Email.docx", "VN Response.pdf",
    "06.03.2026 VN Response_COPY.pdf", "Response to Oct 14 2025 VN (002).pdf",
    "Bulk Guys VN Response October-9-2025_COPY.docx", "SunRyz RNV for 7-31 vn(30998908.1)[54].pdf",
    "EGLE letter to LOV response 11 6 2024 signed.pdf", "Picture Attached to Email VN Response 2",
    "P1280_RVN_20250121.docx", "P6-3 Malfuction Abatement Plan.docx",
    "NP Detroit Commerce LLC A8627 - Emails with External Parties.pdf",
])
def test_cover_emails_and_company_responses_are_never_picked(name):
    # Real file names that slipped through the Dec 31 backfill.
    assert mc.pick_notice([doc("Violation Notice", name=name)]) is None


def test_a_published_notice_without_egle_letterhead_is_flagged():
    rows = pd.DataFrame({"doc_url": ["a", "b", "c", "d"], "srn": ["N1", "N2", "N3", "N4"],
                         "full_text": ["STATE OF MICHIGAN DEPARTMENT OF ENVIRONMENT, GREAT LAKES, AND ENERGY ...",
                                       "Good morning. Please find attached a Violation Notice",
                                       None,  # a scan with no text: fine, the PDF is linked
                                       "  STATE OF MICHIGAN\\nDEPARTMENT OF ENVIRONMENT, GREAT LAKES AND ENERGY AIR QUALITY"]})
    assert mc.without_letterhead(rows) == ["N2 b"]


def test_a_bare_violation_notice_docx_is_a_cover_email():
    # E8117 (VN-017541): the real notice has a description; the newer file
    # named just "Violation Notice.docx" is EGLE's cover email.
    record = [doc("Violation Notice", doc_id="notice", date="2025-06-10T00:00:00-04:00",
                  name="VN No. 1 – First Violation Notice.docx", descr="Violation Notice issued 7-1-2025."),
              doc("Violation Notice", doc_id="cover", date="2025-07-01T00:00:00-04:00", name="Violation Notice.docx")]
    assert mc.pick_notice(record)["docMgmtDocMgmtId"] == "notice"
    # With only the cover email (N1662, P1496), there is no notice to publish.
    assert mc.pick_notice(record[1:]) is None


def test_finish_lists_new_notices_without_letterhead_for_review(tmp_path):
    (tmp_path / "output").mkdir()
    pd.DataFrame({"srn": ["N0001", "N0002"], "date": ["2026-11-03", "2026-11-04"], "doc_url": ["u1", "u2"],
                  "full_text": ["STATE OF MICHIGAN DEPARTMENT OF ENVIRONMENT, GREAT LAKES, AND ENERGY", "Good morning, attached is"]}
                 ).to_csv(tmp_path / mc.PARSED_FILE, index=False)
    (tmp_path / mc.RECORDS_FILE).write_text(json.dumps(
        [{"record": "VN-1", "month": "2026-11", "status": "collected", "doc_url": "u1", "srn": "N0001"},
         {"record": "VN-2", "month": "2026-11", "status": "collected", "doc_url": "u2", "srn": "N0002"}]))
    status = mc.finish(["2026-11"], root=tmp_path, now=pd.Timestamp("2026-12-31T09:00:00-05:00"))
    assert status["needs_review"] == ["N0002 u2"]


def test_the_letterhead_check_allows_the_egle_logo_text():
    # The logo's "EGLE" lands between "DEPARTMENT OF" and "ENVIRONMENT".
    rows = pd.DataFrame({"doc_url": ["a"], "srn": ["A2809"], "full_text": [
        "STATE OF MICHIGAN DEPARTMENT OF EGLE ENVIRONMENT, GREAT LAKES, AND ENERGY AIR QUALITY DIVISION"]})
    assert mc.without_letterhead(rows) == []


def test_a_loose_copy_with_a_numeric_record_number_is_still_a_duplicate():
    # B7357: the loose copy's "record number" is numeric (24860126).
    docs = {"site": {"queryResults": [
        doc("Violation Notice", doc_id="numbered", date="2024-12-06T00:00:00-05:00", name="B7357 VN 12-6-24.pdf",
            descr="Violation Notice", record="VN-016866"),
        doc("Violation Notice", doc_id="loose", date="2024-12-06T00:00:00-05:00",
            name="B7357_Violation Notice_12-06-2024", record="24860126")]}}
    search = {"totalSiteCount": 1, "insertUpdateList": [{"siteId": "site", "siteName": "Temperform LLC (B7357)"}]}
    rows = mc.collect(FakeClient(search_response=search, documents=docs), ["2024-12"], known_urls=set()).rows
    assert list(rows.nsite_doc_id) == ["numbered"]


def test_a_notice_named_for_another_facility_is_not_pinned_here():
    # P1318's document list holds "P1075_Violation Notice_06-18-2024".
    docs = {"site": {"queryResults": [
        doc("Violation Notice", doc_id="own", date="2024-06-18T00:00:00-04:00", name="P1318_Violation Notice_06-18-2024",
            record="24899762"),
        doc("Violation Notice", doc_id="other", date="2024-06-18T00:00:00-04:00", name="P1075_Violation Notice_06-18-2024",
            record="24899756")]}}
    search = {"totalSiteCount": 1, "insertUpdateList": [{"siteId": "site", "siteName": "Some Co (P1318)"}]}
    result = mc.collect(FakeClient(search_response=search, documents=docs), ["2024-06"], known_urls=set())
    assert list(result.rows.nsite_doc_id) == ["own"]
    assert {r["record"]: r["status"] for r in result.records}["24899756"] == "other_facility"


# --- Cases where EGLE sent a notice but never posted it (Nina, Dec 31 2026) --

def test_a_notice_saved_as_a_copy_is_still_the_notice():
    # N8081 (VN-017903): the only file is the notice, saved as "_COPY".
    record = [doc("Violation Notice", name="N8081 ReConserve of Michigan, Inc. VN Letter 3-27-25_COPY.docx")]
    assert mc.pick_notice(record) is not None


@pytest.mark.parametrize("record", [
    [doc("Violation Notice", name="Violation Notice Email.docx")],                       # P0249, B3658
    [doc("Second Violation Notice", name="2nd Violation Notice Email.docx")],             # N3955
    [doc("Violation Notice", name="Violation Notice.docx")],                              # N1662, P1496
    [doc("Violation Notice", name="N6281 - Omimex - Blue Lake E 18.msg",
         descr="Emailed Violation Notice to Jon Ptashnik"),
     doc("Violation Notice", name="N6281 - Omimex - Blue Lake E 18.eml", descr="response to VN-019173")],
])
def test_evidence_that_a_notice_was_sent(record):
    assert mc.pick_notice(record) is None
    assert mc.notice_sent_evidence(record) is not None


@pytest.mark.parametrize("record", [
    [doc("Violation Notice", name="B7348_Violation Notice Response_06-26-2024")],         # company's reply only
    [doc("Violation Notice", name="Odor Surveilance Form - Innotect 11-25-2026.pdf", descr="Odor Surveillance Form"),
     doc("Violation Notice", name="Tri-Packs for Scrubber.msg", descr="Email correspondence regarding tripack order")],
])
def test_replies_and_unrelated_papers_are_not_evidence(record):
    assert mc.notice_sent_evidence(record) is None


def unposted_case(date="2026-11-02T00:00:00-05:00"):
    docs = {"site": {"queryResults": [doc("Violation Notice", doc_id="cover", date=date,
                                          name="Violation Notice Email.docx", record="VN-018177")]}}
    search = {"totalSiteCount": 1, "insertUpdateList": [{"siteId": "site", "siteName": "Daejin Advanced Materials (N3955)"}]}
    return FakeClient(search_response=search, documents=docs)


def test_a_sent_but_unposted_notice_is_published_with_a_careful_note():
    result = mc.collect(unposted_case(), ["2026-11"], known_urls=set(), today=pd.Timestamp("2026-12-31"))
    row = result.rows.iloc[0]
    assert row.srn == "N3955" and row.date == pd.Timestamp("2026-11-02")
    assert row.notice_type == "Violation Notice" and row.nsite_record == "VN-018177"
    # No PDF exists: the link opens the facility's documents in MiEnviro.
    assert row.doc_url.startswith("https://mienviro.michigan.gov/nsite/DEFAULT/map/results/detail/site/Documents")
    assert "has not posted the notice itself" in row.posted_note and "VN-018177" in row.posted_note
    assert {r["record"]: r["status"] for r in result.records}["VN-018177"] == "sent_not_posted"


def test_a_recent_unposted_notice_waits_two_weeks_for_egle_to_post_it():
    # EGLE often posts the notice days after the cover email.
    result = mc.collect(unposted_case("2026-12-24T00:00:00-05:00"), ["2026-12"], known_urls=set(),
                        today=pd.Timestamp("2026-12-31"))
    assert len(result.rows) == 0
    assert {r["record"]: r["status"] for r in result.records}["VN-018177"] == "waiting_for_notice"


def test_a_notice_posted_after_we_published_the_placeholder_is_flagged():
    placeholder = "https://mienviro.michigan.gov/nsite/DEFAULT/map/results/detail/site/Documents#VN-018177"
    docs = {"site": {"queryResults": [doc("Violation Notice", doc_id="cover", name="Violation Notice Email.docx",
                                          record="VN-018177"),
                                      doc("Violation Notice", doc_id="notice", name="N3955_Air Violation Notice_100725",
                                          record="VN-018177")]}}
    client = unposted_case(); client.docs = docs
    result = mc.collect(client, ["2026-11"], known_urls=set(), known_records={"VN-018177": placeholder})
    entry = {r["record"]: r for r in result.records}["VN-018177"]
    assert entry["status"] == "notice_posted_later" and len(result.rows) == 0


def test_published_unposted_cases_count_as_found_and_are_listed():
    records = [{"record": "VN-1", "month": "2026-10", "status": "sent_not_posted", "doc_url": "p1", "srn": "N1"},
               {"record": "VN-2", "month": "2026-10", "status": "collected", "doc_url": "u2", "srn": "N2"},
               {"record": "VN-3", "month": "2026-10", "status": "waiting_for_notice", "doc_url": None, "srn": "N3"},
               {"record": "VN-4", "month": "2026-10", "status": "notice_posted_later", "doc_url": "p4", "srn": "N4"}]
    month = mc.recall_summary(records, {"p1", "u2", "p4"}, current_month="2026-12")[0]
    assert month["expected"] == 3 and month["found"] == 3     # waiting cases aren't counted yet
    assert month["published_without_notice"] == ["VN-1 (N1)"]
    assert any("now posted" in p for p in month["problems"])


def test_the_same_notice_filed_under_two_case_numbers_is_kept_once():
    # Real cases: N0034's second notice under VN-017437 and SVN-01743 (same
    # file name); N8081's letter under VN-017187 and, as "_COPY", VN-017903.
    docs = {"site": {"queryResults": [
        doc("Second Violation Notice", doc_id="a", date="2025-05-28T00:00:00-04:00",
            name="N0034_Air Second Violation Notice_05-28-25.pdf", record="VN-017437"),
        doc("Second Violation Notice", doc_id="b", date="2025-05-28T00:00:00-04:00",
            name="N0034_Air Second Violation Notice_05-28-25.pdf", record="SVN-01743")]}}
    search = {"totalSiteCount": 1, "insertUpdateList": [{"siteId": "site", "siteName": "Molded Plastic (N0034)"}]}
    result = mc.collect(FakeClient(search_response=search, documents=docs), ["2025-05"], known_urls=set())
    assert len(result.rows) == 1
    assert sorted(r["status"] for r in result.records) == ["collected", "duplicate"]


def test_a_copy_of_a_notice_we_already_published_is_not_added():
    docs = {"site": {"queryResults": [
        doc("Violation Notice", doc_id="orig", date="2025-03-25T00:00:00-04:00",
            name="N8081 ReConserve of Michigan, Inc. VN Letter 3-27-25.docx", record="VN-017187")]}}
    search = {"totalSiteCount": 1, "insertUpdateList": [{"siteId": "site", "siteName": "ReConserve (N8081)"}]}
    known_names = {("N8081", mc.notice_name_key("N8081 ReConserve of Michigan, Inc. VN Letter 3-27-25_COPY.docx"))}
    result = mc.collect(FakeClient(search_response=search, documents=docs), ["2025-03"], known_urls=set(),
                        known_names=known_names)
    assert len(result.rows) == 0 and result.records[0]["status"] == "duplicate"


def test_different_notices_on_the_same_day_are_both_kept():
    assert mc.notice_name_key("VN No. 2-B1493-MSC-2025 Q1 Downtime.docx") != \
        mc.notice_name_key("VN-B1493-MSC Bay City-CEMS Downtime-Q2 2025.docx")
