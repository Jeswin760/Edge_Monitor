#!/usr/bin/env python3
"""
Build the "Template" tab: the fixed device list (columns A-E) in a fixed order.

Devices are collected from the most recent date tabs (so a device that missed
one day is still included), duplicates are removed, and rows are ordered:

    Portal-krishnagiri, krishnagiri edge devices,
    Portal-Chengalpattu, Chengalpattu edge devices,
    Portal-Salem, Salem edge devices,
    Portal-Tiruppur, Tiruppur edge devices,
    then any other site (e.g. Erode) in the same way.

Each site gets its own division: a blank gap, a coloured title row
(e.g. "KRISHNAGIRI | Portal: 1 | Edge devices: 20"), then its devices.
Every new day's tab is a copy of Template, so the rows and divisions
never move.
Edit the Template tab in Google Sheets afterwards to add/remove/reorder rows.

Usage:
    python make_template.py              # show the rows it would write
    python make_template.py --apply      # create the Template tab
    python make_template.py --days 7     # look at the last 7 date tabs
"""

import argparse
import re
import sys

import disk

SITE_ORDER = ["krish", "cheng", "salem", "tirup"]   # first letters of each site
SITE_TITLES = {
    "krish": "KRISHNAGIRI",
    "cheng": "CHENGALPATTU",
    "salem": "SALEM",
    "tirup": "TIRUPPUR",
}
# Light background colours for the site title rows (repeat if more sites).
SECTION_COLOURS = [
    {"red": 0.81, "green": 0.89, "blue": 0.95},   # blue
    {"red": 0.85, "green": 0.92, "blue": 0.83},   # green
    {"red": 0.99, "green": 0.90, "blue": 0.80},   # orange
    {"red": 0.92, "green": 0.84, "blue": 0.93},   # purple
    {"red": 1.00, "green": 0.95, "blue": 0.80},   # yellow
]
DATE_TAB = re.compile(r"^\d{2}-\d{2}-\d{4}$")


def site_group(row):
    """Return (sort position, title) of the site this row belongs to."""
    site = row[0].strip().lower()
    base = site.replace("portal-", "").replace("portal", "").strip(" -_")
    for index, prefix in enumerate(SITE_ORDER):
        if base.startswith(prefix):
            return index, SITE_TITLES[prefix]
    return len(SITE_ORDER), base.upper() or "OTHER"


def sort_key(row):
    index, title = site_group(row)
    is_portal = row[0].strip().lower().startswith("portal")
    return (index, title, not is_portal)   # portal first in each site


def build_layout(ordered):
    """
    Rows for the Template: header, then for each site a blank gap,
    a title row ("KRISHNAGIRI  |  Portal: 1  |  Edge devices: 20")
    and its devices. Returns (rows, [(title row number, colour index)]).
    """
    rows = [list(disk.HEADERS)]
    sections = []
    groups = []
    for row in ordered:
        title = site_group(row)[1]
        if not groups or groups[-1][0] != title:
            groups.append((title, []))
        groups[-1][1].append(row)

    for number, (title, members) in enumerate(groups):
        portals = sum(r[0].strip().lower().startswith("portal") for r in members)
        if number:
            rows.append([""] * 26)                       # gap between sites
        rows.append([f"{title}   |   Portal: {portals}   |   "
                     f"Edge devices: {len(members) - portals}"] + [""] * 25)
        sections.append((len(rows), number % len(SECTION_COLOURS)))
        rows.extend(r + [""] * 21 for r in members)
    return rows, sections


def format_requests(sheet_id, sections):
    """Coloured header row and merged, coloured site title rows."""
    def cells(row, colour):
        return {"repeatCell": {
            "range": {"sheetId": sheet_id, "startRowIndex": row - 1,
                      "endRowIndex": row, "startColumnIndex": 0,
                      "endColumnIndex": 26},
            "cell": {"userEnteredFormat": {
                "backgroundColor": colour,
                "textFormat": {"bold": True},
            }},
            "fields": "userEnteredFormat(backgroundColor,textFormat)",
        }}

    requests = disk.header_format_requests(sheet_id)   # coloured header
    for row, colour in sections:
        requests.append(cells(row, SECTION_COLOURS[colour]))
        # Merge only A:B (both frozen); Google refuses to merge frozen and
        # scrolling columns. The colour still covers the whole row.
        requests.append({"mergeCells": {
            "range": {"sheetId": sheet_id, "startRowIndex": row - 1,
                      "endRowIndex": row, "startColumnIndex": 0,
                      "endColumnIndex": 2},
            "mergeType": "MERGE_ALL",
        }})
    return requests


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--apply", action="store_true",
                        help="Create the Template tab (otherwise only show it).")
    parser.add_argument("--days", type=int, default=3,
                        help="How many recent date tabs to read (default 3).")
    args = parser.parse_args()

    spreadsheet = disk.get_google_client().open_by_key(disk.SPREADSHEET_ID)
    worksheets = spreadsheet.worksheets()
    if any(ws.title == disk.TEMPLATE_SHEET for ws in worksheets):
        sys.exit(f"'{disk.TEMPLATE_SHEET}' tab already exists. Edit it in "
                 "Google Sheets, or delete it first to rebuild it.")

    date_tabs = sorted(
        (ws for ws in worksheets if DATE_TAB.match(ws.title)),
        key=lambda ws: tuple(reversed(ws.title.split("-"))),
    )[-args.days:]
    if not date_tabs:
        sys.exit("No date tabs found.")

    devices = {}
    for ws in reversed(date_tabs):            # newest first wins
        for row in ws.get_all_values()[1:]:
            row = [cell.strip() for cell in row[:5]] + [""] * 5
            if not row[1]:
                continue
            key = (row[0].lower(), row[1], row[2], row[4])
            devices.setdefault(key, row[:5])

    ordered = sorted(devices.values(), key=sort_key)
    layout, sections = build_layout(ordered)
    print(f"Read: {', '.join(ws.title for ws in date_tabs)}\n")
    for number, row in enumerate(layout[1:], start=2):
        if row[0] and not row[1]:
            print(f"{number:>3}  ===== {row[0]} =====")
        elif any(row[:5]):
            print(f"{number:>3}    {row[0]:<20} {row[1]:<24} "
                  f"{row[2]:<15} {row[4]}")
        else:
            print(f"{number:>3}")

    if not args.apply:
        print(f"\n{len(ordered)} devices. Nothing changed. "
              "Run with --apply to create the Template tab.")
        return

    template = spreadsheet.add_worksheet(
        title=disk.TEMPLATE_SHEET, rows=1000, cols=len(disk.HEADERS), index=0
    )
    template.update(
        range_name=f"A1:Z{len(layout)}",
        values=layout,
        value_input_option="RAW",
    )
    spreadsheet.batch_update(
        {"requests": format_requests(template.id, sections)}
    )
    disk.add_critical_colour_rules(spreadsheet, template.id)  # red at 75%+
    print(f"\nCreated '{disk.TEMPLATE_SHEET}' with {len(ordered)} devices.")


if __name__ == "__main__":
    main()
