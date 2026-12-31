"""Writes output/sheet-data.csv, the copy of the dataset that Planet
Detroit's public Google Sheet reads.

Since Dec 31, 2026 the Sheet is owned by Planet Detroit and pulls this file
itself: cell A1 holds =IMPORTDATA("https://raw.githubusercontent.com/
Planet-Detroit/air-permit-violation-dashboard/main/output/sheet-data.csv").
Google refreshes it about hourly. No service account or key is involved
(the old Sheet was written with a key whose owner we didn't know).
"""
import pandas as pd

from parser_helpers import sheet_copy

df = pd.read_csv('output/EGLE-AQD-Violation-Notices-2018-Present.csv')
sheet_copy(df).to_csv('output/sheet-data.csv', index=False)
print(f"Wrote output/sheet-data.csv: {len(df)} notices")
