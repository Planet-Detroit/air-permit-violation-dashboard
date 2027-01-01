# Maintaining the Michigan Air Permit Violation Dashboard

_Last updated: December 31, 2026_

## What this does

dashboard.planetdetroit.org maps every Michigan facility that EGLE's Air
Quality Division has sent a **violation notice** since 2018, with the text of
each notice and a link to the original PDF.

Every night, a GitHub Action (the "scrape" job) runs four steps:

1. **Collect.** `mienviro_collector.py` asks EGLE's MiEnviro portal which air
   facilities got a compliance notice last month and this month, reads each
   facility's document list, and keeps the violation notices it doesn't
   already have. Each month runs two searches: one with no site-type filter,
   because MiEnviro's filter misses Title V major sources, and one for air
   facilities without an EGLE ID. About 100 to 250 requests a night, one
   second apart, identified as Planet Detroit.
2. **Read.** `EGLE-AQD-violation-parser-mapbuilder.py` downloads each new
   notice PDF, pulls out what EGLE cited, and updates the map files.
3. **Check.** `mienviro_collector.py --finish` confirms that every
   violation-notice record MiEnviro showed for the facilities checked made it
   into the published data, then writes `output/status.json` (when the run
   finished, how many notices were added, anything missing). It makes no
   requests to the state.
4. **Publish.** The job writes `output/sheet/part-1.csv` … `part-8.csv` and commits the new
   data. GitHub Pages serves it within minutes.

**The public Google Sheet** ([Michigan Air Permit Violation Notices, 2018 to
present](https://docs.google.com/spreadsheets/d/1jkQB-G6Kc_IDIUZ9oFwN-95t_XyPdN-m7pT9055tgBE/edit))
is owned by Planet Detroit (Nina's Drive) and shared view-only with anyone
who has the link. The page's "Google Sheet" button opens it. Its `data` tab
is one formula in A1 that imports `output/sheet/part-1.csv` through
`part-8.csv` from GitHub (`IMPORTDATA`, refreshed by Google about hourly) and
stacks them. No key or service account is involved. The data is split
because Google won't import a file much over 1 MB. The parts hold up to 4,000
notices (2,241 in Dec 2026). `test_parser_helpers.py` fails while about two
years of room remain; then raise `SHEET_PARTS` in `parser_helpers.py` and
add the new parts to the Sheet's formula.
- `#REF!` in A1: open the Sheet and click "Allow access".
- `#VALUE!`: the parts came back with different column counts. Check that
  every part file has the same columns.
- Stale data: check that the nightly job ran.

The full text of each notice is left out (too long for Sheets); it's in the
full CSV. (Until Dec 31, 2026 the job wrote to
Shelby Jouppi's old Sheet with a service-account key. That step is gone,
and the `PYG_SHEETS_AUTH` GitHub secret is no longer used.)

## How to tell it's working

- **On the page:** under the title it says "Data updated _date_." If the last
  successful run is more than 48 hours old, a yellow "Heads up" banner
  appears at the top.
- **On GitHub:** [Actions tab → scrape](https://github.com/Planet-Detroit/air-permit-violation-dashboard/actions/workflows/scrape.yml)
  shows a green check for each night.
- **When it fails:** the job opens a GitHub issue labeled
  `data-update-failed` (later failures add comments to the same issue). GitHub
  emails people who watch the repository. **Make sure you are watching it**
  (repo page → Watch → All activity, or Custom → Issues).
- **Completeness:** `output/status.json` lists each month's check, for
  example "18 of 18 notice records published." `recall_problem: true` means
  a finished month is missing more than 5%, and each problem is spelled out:
  "no notice file found" (EGLE filed only emails or attachments under that
  record) or "collected but not in the published data" (the parser dropped
  it). Note: MiEnviro's own map filters can't serve as this check. They
  match a facility with a violation notice at *any* time plus *any*
  compliance letter that month.

## If EGLE or the State asks us to stop

Planet Detroit wrote to EGLE asking for permission to collect automatically
(no reply as of Dec 31, 2026). Michigan.gov's terms say automated access
needs a written agreement. **If anyone from the State asks us to stop, stop
the same day:**

1. In the repository, add a file named `PAUSE_COLLECTION` (any content, for
   example who asked and when). Ask Claude, or on GitHub: Add file → Create
   new file → name it `PAUSE_COLLECTION` → Commit.
2. That's it. Every later run sees the file and stops **before contacting
   MiEnviro**. The page keeps the existing data, and after 48 hours it shows
   the stale-data banner, so readers aren't misled.
3. To resume (only with the State's OK), delete the file.

## Common problems

| What you see | Likely cause | What to do |
|---|---|---|
| Red X on the nightly run, issue opened | Read the issue's link to the run. Usually one of the rows below. | Ask Claude to read the failed run's log. |
| "the issue-date filter was probably ignored" | EGLE renamed a filter in MiEnviro. The collector refused to pull every site. | Ask Claude to re-find the filter names (see the top of `mienviro_collector.py`). |
| A 4xx/5xx error from mienviro.michigan.gov | MiEnviro is down, or has changed. | Wait a day. If it persists, check MiEnviro in a browser. If access is blocked on purpose, treat it as a request to stop (above). |
| "Python version … not found", or install errors | GitHub updated its servers (this caused the Oct–Dec 2026 outage). | Ask Claude to update `.github/workflows/scrape.yml`. `test_workflow.py` checks this. |
| The run is green but the page shows the banner | The job was switched off. GitHub turns off scheduled jobs after 60 days with no commits. | Actions tab → scrape → "Enable workflow". |
| `recall_problem: true` | A record had no recognizable notice file, or a notice didn't make it through the parser. | The problems are listed in `output/status.json`. Look the record up in MiEnviro, or ask Claude to investigate. |
| "EGLE has now posted the notice; replace the 'not posted' entry" in `status.json` | A notice we'd published as "sent, not posted" (EGLE's cover email but no notice file, shown with a careful note and a link to the facility's MiEnviro documents) has since been posted. | Ask Claude to swap that entry for the real notice. The collector never adds both. |
| Notices at "sites without an EGLE ID" | A few MiEnviro sites have no facility ID (SRN) in their name, so they can't go on the map. | Listed in `output/collector-unmatched.json`. Usually a handful. |

## Files

- `mienviro_collector.py`: collection, completeness check, status file
- `EGLE-AQD-violation-parser-mapbuilder.py`: reads PDFs, builds map files
- `output/mienviro-documents.csv`: every notice collected from MiEnviro
- `output/EGLE-AQD-Violation-Notices-2018-Present.csv`: the public dataset
- `output/report-collector.csv`: one row per month per run (sites, new notices)
- `output/status.json` / `status.js`: what the page's "Data updated" line reads
- `docs/EGLE-AQD-source-directory-geocoded.csv`: facility directory (from 2022; new facilities are added automatically from MiEnviro)
- `archive/`: copies of notice PDFs from the nightly runs (the 2024–26 backfill did not save copies, to keep the site under GitHub Pages' size limit)

## Removing a notice that shouldn't be published

If something that isn't a violation notice gets published (a cover email, a
company's reply), remove it by its PDF link:

    python map_maintenance.py remove --reason "why it isn't a notice" LINK [LINK ...]

This takes it out of the dataset, the facility's popup, the counts and the
map file. It logs each removal, with the reason and date, in
`output/removed-notices.csv`, the public record of what was taken out. Then
run `python sheets-updater.py` and commit. The nightly parser also rebuilds
every facility's counts from the published notices (`recount()`), so counts
can't drift from the list.

## Backfilling a date range

Actions tab → scrape → "Run workflow". Enter months (for example
`2025-01:2025-06`) and set "archive_pdfs" to `0`. It collects that range,
skipping anything already in the data.

## Dependencies

- EGLE MiEnviro (nSITE) public map explorer: undocumented, no login
- GitHub Actions (nightly job) and GitHub Pages (the page)
- Google Sheets: Planet Detroit's Sheet imports `output/sheet/part-*.csv` (no key)
- Mapbox (map tiles)

## Tests

`python -m pytest` runs 50+ tests, also before every nightly run. They
use a real MiEnviro response recorded Dec 31, 2026 (`fixtures/`), so
they never contact the State.
