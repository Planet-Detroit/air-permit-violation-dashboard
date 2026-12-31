"""Tests for the daily GitHub Actions job. Run: python -m pytest test_workflow.py

Why this exists: on Oct 26, 2026 GitHub moved its runners to Ubuntu 26.04,
which no longer offers Python 3.9. The job failed in setup every day for two
months and nobody noticed. These checks catch that class of problem on a
laptop, before it reaches GitHub.
"""
import re
from pathlib import Path

WORKFLOW = Path(__file__).parent / ".github" / "workflows" / "scrape.yml"
OLDEST_SUPPORTED_PYTHON = (3, 11)


def _text():
    return WORKFLOW.read_text()


def test_python_version_is_still_supported():
    # The job must ask for a Python new enough that GitHub still provides it.
    match = re.search(r"python-version:\s*['\"]?(\d+)\.(\d+)", _text())
    assert match, "scrape.yml should pin a python-version"
    version = (int(match.group(1)), int(match.group(2)))
    assert version >= OLDEST_SUPPORTED_PYTHON, f"Python {version} is too old for current GitHub runners"


def test_actions_use_current_major_versions():
    # checkout@v4 and setup-python@v5 run on the deprecated Node 20.
    text = _text()
    assert "actions/checkout@v4" not in text
    assert "actions/setup-python@v5" not in text


def test_tests_run_before_scraping():
    # A broken parser should stop the job before it touches the data.
    text = _text()
    assert text.index("pytest") < text.index("EGLE-AQD-violation-parser-mapbuilder.py")


def test_pandas_is_held_below_version_3():
    # pandas 3 (released 2026) changes how missing values and copies behave.
    # The scraper was written and verified on pandas 2; move to 3 deliberately,
    # with a full test run, not by surprise on a nightly install.
    assert re.search(r"pandas[^\s]*<3", _text()), "pin pandas below 3 in scrape.yml"


def test_collector_runs_before_the_parser_and_the_check_after():
    text = _text()
    collect = text.index("python mienviro_collector.py\n")
    parse = text.index("python EGLE-AQD-violation-parser-mapbuilder.py")
    finish = text.index("python mienviro_collector.py --finish")
    assert collect < parse < finish


def test_a_failed_run_opens_an_issue():
    # Silence is never the failure mode again: on failure the job opens (or
    # comments on) a GitHub issue, which emails the repo's watchers.
    text = _text()
    assert "if: failure()" in text
    assert "gh issue" in text
    assert "issues: write" in text


def test_backfill_months_reach_the_script_through_an_env_var():
    # Workflow inputs are passed via env, never pasted into the shell command.
    text = _text()
    assert "${{ inputs.months }}" not in text.split("env:")[0]
    assert 'MONTHS: ${{ inputs.months }}' in text
