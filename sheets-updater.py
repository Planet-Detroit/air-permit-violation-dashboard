"""Writes output/sheet/part-1.csv ... part-8.csv, the copy of the dataset
that Planet Detroit's public Google Sheet reads.

Since Dec 31, 2026 the Sheet is owned by Planet Detroit and pulls these files
itself: cell A1 of its data tab stacks them with IMPORTDATA (see
MAINTENANCE.md for the formula). Google refreshes it about hourly. No
service account or key is involved. The files are split because Google's
IMPORTDATA rejects files much over 1 MB.
"""
from pathlib import Path

import pandas as pd

from parser_helpers import sheet_copy, sheet_parts

df = sheet_copy(pd.read_csv('output/EGLE-AQD-Violation-Notices-2018-Present.csv'))
out = Path('output/sheet')
out.mkdir(exist_ok=True)
for number, text in enumerate(sheet_parts(df), start=1):
    (out / f'part-{number}.csv').write_text(text)
Path('output/sheet-data.csv').unlink(missing_ok=True)  # the single file Google couldn't import
print(f"Wrote {len(df)} notices to output/sheet/part-1.csv ... part-8.csv")
