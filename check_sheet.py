#!/usr/bin/env python3
"""
Read-only check of today's Google Sheet tab (changes nothing).

Shows, for each device row, whether each slot was stored, and flags:
devices with no data, OFFLINE devices, duplicate device rows,
rows added outside the Template, and "_conflict" tabs.

Usage:
    python check_sheet.py                  # today
    python check_sheet.py --date 13-11-2026
"""

import argparse
import collections

import disk


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--date", help="Tab to check, DD-MM-YYYY (default: today)")
    args = parser.parse_args()
    tab = args.date or disk.now_ist().strftime("%d-%m-%Y")

    spreadsheet = disk.get_google_client().open_by_key(disk.SPREADSHEET_ID)
    titles = [ws.title for ws in spreadsheet.worksheets()]
    conflicts = [t for t in titles if "conflict" in t.lower()]

    if tab not in titles:
        print(f"Tab '{tab}' does not exist yet.")
        return

    rows = spreadsheet.worksheet(tab).get_all_values()
    disk.apply_layout(rows[0], tab)   # column positions from the header row
    template_rows = set()
    if disk.TEMPLATE_SHEET in titles:
        for row in spreadsheet.worksheet(disk.TEMPLATE_SHEET).get_all_values()[1:]:
            row = [c.strip() for c in row] + [""] * 5
            if row[1]:
                template_rows.add((row[0].lower(), row[1], row[2], row[4]))

    print(f"Tab: {tab}    checked at {disk.now_ist():%H:%M:%S} IST\n")
    print(f"{'Row':>3}  {'Site':<18} {'Hostname':<20} {'Mount':<18} "
          f"{'09:00':<9} {'12:25':<9} {'17:00':<9}")

    totals = {slot: collections.Counter() for slot in disk.SLOTS}
    keys = collections.Counter()
    extra = []
    devices = 0

    for number, row in enumerate(rows[1:], start=2):
        row = [c.strip() for c in row] + [""] * disk.ROW_WIDTH
        if not row[1]:
            continue  # site title row / blank gap
        devices += 1
        key = (row[0].lower(), row[1], row[2], row[4])
        keys[key] += 1
        if template_rows and key not in template_rows:
            extra.append(f"row {number}: {row[0]} / {row[1]} ({row[2]}) {row[4]}")

        cells = []
        for slot, start in disk.SLOTS.items():
            if row[start + 6] == "OFFLINE":
                state = "OFFLINE"
            elif row[start]:
                state = row[start][11:19] or "stored"   # check time HH:MM:SS
                if row[start + 5] == "CRITICAL":
                    state += "!"
            else:
                state = "-"
            totals[slot]["stored" if state not in ("-", "OFFLINE") else state] += 1
            cells.append(f"{state:<9}")
        print(f"{number:>3}  {row[0][:18]:<18} {row[1][:20]:<20} "
              f"{row[4][:18]:<18} {''.join(cells)}")

    print(f"\nDevices: {devices}")
    for slot, count in totals.items():
        print(f"  {slot}: stored {count['stored']:>3}   OFFLINE {count['OFFLINE']:>3}"
              f"   missing {count['-']:>3}")

    dupes = [k for k, v in keys.items() if v > 1]
    print("\nDuplicate device rows :", "none" if not dupes else "")
    for k in dupes:
        print(f"   {k[0]} / {k[1]} ({k[2]}) {k[3]}  x{keys[k]}")
    print("Conflict tabs         :", ", ".join(conflicts) or "none")
    if not template_rows:
        print("Template tab          : missing (run make_template.py --apply)")
    else:
        print("Rows not in Template  :", "none" if not extra else "")
        for line in extra:
            print("  ", line)
    print("\n'!' = CRITICAL (red in the Sheet)   '-' = no data stored for that slot")


if __name__ == "__main__":
    main()
