#!/usr/bin/env python3
"""
Rearrange the Template tab into the "grouped" layout (each slot's camera
columns right after that slot's disk columns):

  A-E device | F-L 09:00 | M Total Cameras | N-P 09:00 cameras |
  Q-W 12:25 | X-Z 12:25 cameras | AA-AG 17:00 | AH-AJ 17:00 cameras

Columns are MOVED (not rewritten), so colours and the red CRITICAL rules
move with them. From the next day, ESI's 08:55 copy uses the new layout.

ONLY run --apply when EVERY device runs disk.py md5 bb94b5fd... or newer
(reads column positions from the header). Older devices would fail with
"Header mismatch" or write into the wrong columns.

Usage:
    venv/bin/python switch_template_layout.py            # preview only
    venv/bin/python switch_template_layout.py --apply
    venv/bin/python switch_template_layout.py --apply --tab 25-11-2026
"""

import argparse

import disk


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--tab", default=disk.TEMPLATE_SHEET)
    args = parser.parse_args()

    spreadsheet = disk.get_google_client().open_by_key(disk.SPREADSHEET_ID)
    worksheet = spreadsheet.worksheet(args.tab)
    if not disk.add_camera_columns(spreadsheet, worksheet):
        pass  # camera columns already there (any layout)
    current = [disk._norm(h) for h in worksheet.row_values(1)]
    wanted = [disk._norm(h) for h in disk.GROUPED_HEADERS]

    requests = []
    for index, name in enumerate(wanted):
        source = current.index(name)
        if source != index:
            requests.append({"moveDimension": {
                "source": {"sheetId": worksheet.id, "dimension": "COLUMNS",
                           "startIndex": source, "endIndex": source + 1},
                "destinationIndex": index,
            }})
            current.insert(index, current.pop(source))

    if not requests:
        print(f"{args.tab}: already in the grouped layout.")
        return
    print(f"{args.tab}: {len(requests)} column move(s) needed.")
    if not args.apply:
        print("Preview only. Add --apply to change the tab.")
        return
    spreadsheet.batch_update({"requests": requests})
    header = worksheet.row_values(1)
    disk.apply_layout(header, args.tab)
    ok = [disk._norm(h) for h in header] == wanted
    print(f"{args.tab}: done, header {'OK' if ok else 'NOT as expected!'}")


if __name__ == "__main__":
    main()
