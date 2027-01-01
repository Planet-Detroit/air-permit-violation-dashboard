"""Tests for map_maintenance.py: removing notices and keeping the map's
counts equal to the published notice list. Run: python -m pytest test_map_maintenance.py
"""
import json

import pandas as pd

import map_maintenance as mm


def block(url, date):
    return f"<a href='{url}' target='_blank'>{date}</a><img class='icon' src='img/doc-link.svg'/><br><p><ul><li>x</li></ul></p><br>"


def test_removing_a_notice_takes_only_its_entry_out_of_the_popup():
    article = block("u1", "Oct 7, 2026") + block("u2", "Sept 16, 2026") + block("u3", "May 1, 2025")
    assert mm.remove_entries(article, {"u2"}) == block("u1", "Oct 7, 2026") + block("u3", "May 1, 2025")
    assert mm.remove_entries(article, {"nope"}) == article


def map_and_table():
    map_df = pd.DataFrame({
        "srn": ["A0001", "B0002"], "properties.srn": ["A0001", "B0002"], "facility_name": ["A", "B"],
        "properties.violationCount": [9, 1], "2025": [7, 0], "2026": [2, 1],
        "properties.most_recent_vn": ["2026-10-07", "2026-09-16"],
        "properties.violation_article": [block("a1", "x") + block("a2", "y"), block("b1", "z")],
        "geometry.coordinates": ["[-83.0, 42.0]", "[-84.0, 43.0]"], "type": ["Feature"] * 2,
        "geometry.type": ["Point"] * 2})
    table = pd.DataFrame({"srn": ["A0001", "B0002"], "violation_count": [9, 1],
                          "most_recent_vn": ["2026-10-07", "2026-09-16"]})
    return map_df, table


def test_recount_sets_totals_years_and_latest_date_from_the_notices():
    map_df, table = map_and_table()
    dataset = pd.DataFrame({"srn": ["A0001", "A0001", "A0001"], "doc_url": ["a1", "a2", "a3"],
                            "date": pd.to_datetime(["2025-03-01", "2025-06-01", "2026-02-01"])})
    map_df, table = mm.recount(map_df, table, dataset)
    a = map_df.set_index("srn").loc["A0001"]
    assert a["properties.violationCount"] == 3 and a["2025"] == 2 and a["2026"] == 1
    assert a["properties.most_recent_vn"] == "2026-02-01"
    assert table.set_index("srn").loc["A0001", "violation_count"] == 3
    # B0002 has no notices left: it comes off the map rather than showing zero.
    assert "B0002" not in set(map_df.srn) and "B0002" not in set(table.srn)


def write_fixture(root):
    (root / "output").mkdir()
    map_df, table = map_and_table()
    pd.DataFrame({"srn": ["A0001", "A0001", "B0002"], "doc_url": ["a1", "a2", "b1"],
                  "date": ["2026-10-07", "2025-05-01", "2026-09-16"], "facility_name_title": ["A", "A", "B"]}
                 ).to_csv(root / mm.DATASET, index=False)
    map_df.to_csv(root / mm.MAP_DATA, index=False)
    table.to_csv(root / mm.SOURCE_TABLE, index=False)


def test_removing_notices_updates_every_file_and_logs_the_reason(tmp_path):
    write_fixture(tmp_path)
    mm.remove_notices(tmp_path, ["a1", "b1"], reason="EGLE cover email, not a notice", today="2027-01-01")
    dataset = pd.read_csv(tmp_path / mm.DATASET)
    assert list(dataset.doc_url) == ["a2"]
    map_df = pd.read_csv(tmp_path / mm.MAP_DATA).set_index("srn")
    assert map_df.loc["A0001", "properties.violationCount"] == 1
    assert "a1" not in map_df.loc["A0001", "properties.violation_article"]
    assert "B0002" not in map_df.index
    geo = json.loads((tmp_path / mm.GEO_DATA).read_text().removeprefix("var infoData = "))
    assert [f["properties"]["srn"] for f in geo["features"]] == ["A0001"]
    log = pd.read_csv(tmp_path / mm.REMOVED_LOG)
    assert set(log.doc_url) == {"a1", "b1"} and (log.reason == "EGLE cover email, not a notice").all()
    assert (log.removed_on == "2027-01-01").all()


def test_removing_a_link_that_is_not_published_stops():
    import pytest
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        write_fixture(root)
        with pytest.raises(ValueError, match="not in the published"):
            mm.remove_notices(root, ["typo"], reason="x")


def test_parser_adds_one_per_notice_to_the_year_count():
    # The year count used to add a running total (1, then 2, then 3...), so
    # several notices for one facility in one run were overcounted.
    from pathlib import Path
    parser = (Path(__file__).parent / "EGLE-AQD-violation-parser-mapbuilder.py").read_text()
    assert "= new_violation_count + map_df.loc[map_df.srn == facility][f'{year}']" not in parser
    assert "recount(" in parser
