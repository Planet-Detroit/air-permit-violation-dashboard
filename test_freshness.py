"""Tests for the page's freshness line and stale-data banner (docs/freshness.js).
Run: python -m pytest test_freshness.py   (needs Node, which GitHub's runners have)

Requirement: the page says when the data was last updated, and shows a
visible banner if the last successful run is more than 48 hours old, or if
the status file is missing altogether.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def freshness(status, now_iso):
    script = (f"const f = require({json.dumps(str(ROOT / 'docs' / 'freshness.js'))});"
              f"console.log(JSON.stringify(f.freshness({json.dumps(status)}, Date.parse({json.dumps(now_iso)}))));")
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def test_fresh_data_shows_the_date_and_no_banner():
    result = freshness({"last_success": "2026-12-31T04:10:00-05:00"}, "2027-01-01T12:00:00-05:00")
    assert result == {"stale": False, "updatedText": "December 31, 2026"}


def test_data_older_than_48_hours_shows_the_banner():
    result = freshness({"last_success": "2026-12-29T04:10:00-05:00"}, "2026-12-31T12:00:00-05:00")
    assert result["stale"] is True
    assert result["updatedText"] == "December 29, 2026"


def test_missing_status_counts_as_stale():
    assert freshness(None, "2026-12-31T12:00:00-05:00") == {"stale": True, "updatedText": None}
    assert freshness({"last_success": "garbage"}, "2026-12-31T12:00:00-05:00")["stale"] is True


def test_page_loads_the_status_before_the_dashboard():
    page = (ROOT / "index.html").read_text()
    assert page.index("output/status.js") < page.index("docs/freshness.js") < page.index("docs/dashboard.js")
    assert "no longer updating" not in page.lower()
    assert 'id="stale-banner"' in page


def test_old_popup_placeholders_stay_hidden():
    # Shelby's dashboard.js (left untouched so GitHub doesn't re-scan its
    # Mapbox token) looks up the old "no longer updating" pop-up and its close
    # button; without them the script crashes and the "Read more" buttons die.
    # The page keeps empty placeholders that CSS hides for good.
    page = (ROOT / "index.html").read_text()
    css = (ROOT / "docs" / "violation-map.css").read_text()
    assert 'id="constructionPopup"' in page and 'class="close-construction"' in page
    assert "#constructionPopup" in css and "display: none !important" in css


def test_google_sheet_button_points_to_planet_detroits_sheet():
    # The old Sheet (tinyurl.com/mi-air-violations) belongs to Shelby and no
    # longer updates; the button opens Planet Detroit's own Sheet.
    page = (ROOT / "index.html").read_text()
    assert "tinyurl.com/mi-air-violations" not in page
    assert "docs.google.com/spreadsheets/d/1jkQB-G6Kc_IDIUZ9oFwN-95t_XyPdN-m7pT9055tgBE" in page
