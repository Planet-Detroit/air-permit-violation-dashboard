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
    by_record = mc.collect(FakeClient(), ["2026-11"], known_urls=set(), known_records=set(first.nsite_record)).rows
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


def test_search_asks_for_air_facilities_with_a_notice_that_month():
    client = FakeClient()
    mc.collect(client, ["2026-11"], known_urls=set())
    filters = [c[1] for c in client.calls if c[0] == "search"][0]
    assert filters == {mc.SITE_TYPE_FILTER: "Air - Air Facility", mc.ISSUE_DATE_FILTER: "2026-11"}


def test_a_suspiciously_large_month_stops_the_run():
    # MiEnviro silently ignores a filter it doesn't recognise and returns every
    # site. If EGLE renames the date filter, a "month" would suddenly hold
    # thousands of sites; the collector must stop instead of pulling them all.
    huge = {"totalSiteCount": 2290, "insertUpdateList": []}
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


def test_recall_matches_nsite_facilities_against_the_dataset():
    # nSITE lists the facilities with a Violation Notice that month; each one
    # should have a notice in our data dated within the look-back.
    nsite = {"totalSiteCount": 3, "insertUpdateList": [
        {"siteId": "1", "siteName": "A (N0001)"}, {"siteId": "2", "siteName": "B (N0002)"},
        {"siteId": "3", "siteName": "No ID Co"}]}
    dataset = pd.DataFrame({"srn": ["N0001", "N0002"], "date": pd.to_datetime(["2026-10-20", "2025-01-01"])})
    check = mc.recall_check(FakeClient(search_response=nsite), "2026-11", dataset, current_month="2026-12")
    assert check["expected"] == 2 and check["found"] == 1   # N0002's only notice is too old
    assert check["missing"] == ["N0002"] and check["no_egle_id"] == 1
    assert check["flag"] is True


def test_finish_writes_status_but_not_when_paused(tmp_path):
    (tmp_path / "output").mkdir()
    pd.DataFrame({"srn": ["N0001"], "date": ["2026-11-03"], "doc_url": ["u"]}).to_csv(
        tmp_path / mc.PARSED_FILE, index=False)
    pd.DataFrame({"run_date": ["2026-12-31"], "new_notices": [4]}).to_csv(tmp_path / mc.REPORT_FILE, index=False)
    nsite = {"totalSiteCount": 1, "insertUpdateList": [{"siteId": "1", "siteName": "A (N0001)"}]}
    status = mc.finish(FakeClient(search_response=nsite), ["2026-11"], root=tmp_path,
                       now=pd.Timestamp("2026-12-31T09:00:00-05:00"))
    assert status["recall"][0]["found"] == 1 and status["recall_problem"] is False
    assert (tmp_path / "output" / "status.json").exists()

    (tmp_path / mc.PAUSE_FILE).write_text("stop")
    (tmp_path / "output" / "status.json").unlink()
    assert mc.finish(FakeClient(), ["2026-11"], root=tmp_path) == "paused"
    assert not (tmp_path / "output" / "status.json").exists()
