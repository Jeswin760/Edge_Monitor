#!/usr/bin/env python3
"""
Rewrite old camera status words in TODAY's tab:
    NORMAL             -> WORKING
    WARNING: X down    -> NOT WORKING: X
    CRITICAL: all down -> NOT WORKING: all

Devices still running an older disk.py write the old words. Runs from the
laptop's cron every 30 minutes (ESI does the same in --mark-offline once it
is updated). One read per run; one write only when something changed.

    /home/vidatt/cv_env/bin/python fix_camera_words.py            # today
    /home/vidatt/cv_env/bin/python fix_camera_words.py 25-11-2026 # other tab
"""

import sys

import gspread

import disk


def main():
    tab = sys.argv[1] if len(sys.argv) > 1 else disk.now_ist().strftime("%d-%m-%Y")
    spreadsheet = disk.get_google_client().open_by_key(disk.SPREADSHEET_ID)
    try:
        worksheet = spreadsheet.worksheet(tab)
    except gspread.WorksheetNotFound:
        disk.log(f"{tab}: tab not created yet, nothing to do.")
        return
    rows = worksheet.get_all_values()
    if not rows:
        return
    disk.apply_layout(rows[0], tab)
    if disk.CAMERA_TOTAL_COL is None:
        disk.log(f"{tab}: no camera columns.")
        return

    updates = []
    for row_number, row in enumerate(rows[1:], start=2):
        row = list(row) + [""] * disk.ROW_WIDTH
        for cam_start in disk.CAMERA_SLOTS.values():
            new = disk.camera_status_word(row[cam_start + 2])
            if new:
                updates.append({
                    "range": gspread.utils.rowcol_to_a1(row_number, cam_start + 3),
                    "values": [[new]],
                })
    if updates:
        worksheet.batch_update(updates)
        disk.log(f"{tab}: {len(updates)} camera status value(s) changed "
                 f"to WORKING / NOT WORKING.")


if __name__ == "__main__":
    disk.with_sheets_retry(main, "camera words")
