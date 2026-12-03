#!/usr/bin/env python3
"""
Ubuntu disk monitor - Google Sheets only (no SQLite/local monitoring history).

Initial version checks the machine on which this script runs.
Remote SSH collection for the 80-90 edge devices is a separate integration step.
"""

import argparse
import fcntl
import functools
import math
import os
import random
import re
import shutil
import smtplib
import socket
import subprocess
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import gspread
import requests
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow


# ---------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

IST = ZoneInfo("Asia/Kolkata")

SPREADSHEET_ID = os.getenv(
    "SPREADSHEET_ID", "1MUcEJU9bHwAWo0l1_h04ixlwLGphMOlAipzI51kcPXo"
)
# Tab holding the fixed device list (columns A-E) in the order to show.
# Each day's tab is a copy of it; devices fill only their slot columns.
TEMPLATE_SHEET = os.getenv("TEMPLATE_SHEET", "Template")
SITE_NAME = os.getenv("SITE_NAME", "krishnagiri")
OAUTH_CLIENT_FILE = BASE_DIR / "oauth_client.json"
TOKEN_FILE = BASE_DIR / "token.json"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

MOUNT_POINT = os.getenv("MOUNT_POINT", "/")
MONITOR_FOLDER = os.getenv(
    "MONITOR_FOLDER",
    "/home/vidatt/Desktop/New_Edge/"
)

WARNING_THRESHOLD = 70.0
CRITICAL_THRESHOLD = 75.0

# Google Sheets quota (429) and temporary server errors are retried.
# Waits are 30s, 60s, 120s, 120s (about 5.5 minutes in total).
SHEETS_MAX_ATTEMPTS = 5
SHEETS_RETRY_WAIT = 30
SHEETS_RETRY_WAIT_MAX = 120
SHEETS_RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Random wait (seconds) before the first Sheets request, so devices that
# start in the same minute do not all hit Google at the same second.
SHEETS_START_JITTER = int(os.getenv("SHEETS_START_JITTER", "300"))

SLOTS = {
    "09:00": 5,   # F:L (zero-based row index 5)
    "12:25": 12,  # M:S
    "17:00": 19,  # T:Z
}

HEADERS = [
    "site_name",
    "Hostname",
    "IP Address",
    "Folder Path",
    "Mount Point",

    "09:00 Check Time",
    "09:00 Total GB",
    "09:00 Used GB",
    "09:00 Available GB",
    "09:00 Usage %",
    "09:00 Disk Status",
    "09:00 Device Status",

    "12:25 Check Time",
    "12:25 Total GB",
    "12:25 Used GB",
    "12:25 Available GB",
    "12:25 Usage %",
    "12:25 Disk Status",
    "12:25 Device Status",

    "17:00 Check Time",
    "17:00 Total GB",
    "17:00 Used GB",
    "17:00 Available GB",
    "17:00 Usage %",
    "17:00 Disk Status",
    "17:00 Device Status",
]

# ---------------------------------------------------------------------
# Camera check (optional). Set in .env, e.g.
#   CAMERA_IPS=192.168.1.51,192.168.1.52
#   CAMERA_IPS=192.168.1.51:Entry,192.168.1.52:Exit     (with names)
# Devices without CAMERA_IPS skip the check and leave the columns blank.
# Columns AA-AJ, after the disk columns (old devices only use A-Z):
#   AA = Total Cameras, then per slot: Reachable, Unreachable, Status.
# ---------------------------------------------------------------------
CAMERA_IPS = os.getenv("CAMERA_IPS", "")
CAMERA_PORTS = [int(p) for p in os.getenv("CAMERA_PORTS", "554,80").split(",")
                if p.strip()]
CAMERA_TOTAL_COL = 26          # AA (zero-based)
CAMERA_SLOTS = {
    "09:00": 27,   # AB:AD
    "12:25": 30,   # AE:AG
    "17:00": 33,   # AH:AJ
}
CAMERA_HEADERS = ["Total Cameras"] + [
    f"{slot} {name}"
    for slot in CAMERA_SLOTS
    for name in ("Cameras Reachable", "Cameras Unreachable", "Camera Status")
]
ROW_WIDTH = 36                 # A..AJ

# The column positions above are only the defaults (the "classic" layout).
# The real positions are read from each tab's header row (row 1) by
# apply_layout(), so the Template may also use the "grouped" layout, where
# each slot's camera columns sit right after that slot's disk columns:
#   A-E device | F-L 09:00 | M Total Cameras | N-P 09:00 cameras |
#   Q-W 12:25 | X-Z 12:25 cameras | AA-AG 17:00 | AH-AJ 17:00 cameras
GROUPED_HEADERS = (
    HEADERS[:12] + CAMERA_HEADERS[:4]
    + HEADERS[12:19] + CAMERA_HEADERS[4:7]
    + HEADERS[19:26] + CAMERA_HEADERS[7:10]
)


def _norm(text):
    return " ".join(str(text).split()).lower()


def apply_layout(header, title="worksheet"):
    """
    Find every slot's columns by their header names and store them in
    SLOTS / CAMERA_SLOTS / CAMERA_TOTAL_COL / ROW_WIDTH. Names are matched
    ignoring upper/lower case and extra spaces. Raises "Header mismatch"
    when a disk column is missing, so nothing is written to wrong cells.
    """
    global CAMERA_TOTAL_COL, ROW_WIDTH
    names = [_norm(cell) for cell in header]

    def group_at(group):
        wanted = [_norm(h) for h in group]
        for i in range(len(names) - len(wanted) + 1):
            if names[i:i + len(wanted)] == wanted:
                return i
        return None

    if names[:5] != [_norm(h) for h in HEADERS[:5]]:
        raise RuntimeError(f"Header mismatch in worksheet: {title}")
    slots = {}
    for i, slot in enumerate(SLOTS):
        start = group_at(HEADERS[5 + 7 * i:12 + 7 * i])
        if start is None:
            raise RuntimeError(f"Header mismatch in worksheet: {title}")
        slots[slot] = start

    cam_total = group_at(CAMERA_HEADERS[:1])
    cam_slots = {}
    for i, slot in enumerate(SLOTS):
        start = group_at(CAMERA_HEADERS[1 + 3 * i:4 + 3 * i])
        if start is not None:
            cam_slots[slot] = start
    if cam_total is None or len(cam_slots) != len(SLOTS):
        cam_total, cam_slots = None, {}   # no (complete) camera columns

    SLOTS.update(slots)
    CAMERA_SLOTS.clear()
    CAMERA_SLOTS.update(cam_slots)
    CAMERA_TOTAL_COL = cam_total
    ROW_WIDTH = max([len(header), 26]
                    + [start + 7 for start in slots.values()]
                    + [start + 3 for start in cam_slots.values()])

# Email settings are read from .env. Never put SMTP passwords in this file.
SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
EMAIL_FROM = os.getenv("EMAIL_FROM") or SMTP_USERNAME
EMAIL_TO = [
    item.strip()
    for item in os.getenv("EMAIL_TO", "").split(",")
    if item.strip()
]


# ---------------------------------------------------------------------
# Time and device information
# ---------------------------------------------------------------------

def now_ist():
    return datetime.now(IST)


def log(*parts, file=None, flush=True):
    """Print one log line prefixed with the IST time (goes to cron.log)."""
    stamp = now_ist().strftime("%d-%m-%Y %H:%M:%S")
    print(f"[{stamp}]", *parts, file=file or sys.stdout, flush=True)


def mount_tag():
    """File-name safe name of the monitored mount, e.g. home_royal_HDD."""
    return re.sub(r"[^A-Za-z0-9]+", "_", MOUNT_POINT).strip("_") or "root"


# A tiny marker of which slots this device/disk already stored today, so
# --catch-up does not ask Google every 30 minutes. Not monitoring history:
# it only holds today's slot names.
def _stored_file():
    return BASE_DIR / f".stored-{mount_tag()}"


def slot_already_stored(slot):
    today = now_ist().strftime("%d-%m-%Y")
    try:
        lines = _stored_file().read_text().split("\n")
    except OSError:
        return False
    return f"{today} {slot}" in lines


def remember_slot_stored(slot):
    today = now_ist().strftime("%d-%m-%Y")
    try:
        lines = [l for l in _stored_file().read_text().split("\n")
                 if l.startswith(today)]
    except OSError:
        lines = []
    if f"{today} {slot}" not in lines:
        lines.append(f"{today} {slot}")
    _stored_file().write_text("\n".join(lines) + "\n")


def current_slot():
    """Latest slot whose time has passed today, or None before 09:00."""
    now = now_ist().strftime("%H:%M")
    passed = [slot for slot in SLOTS if slot <= now]
    return passed[-1] if passed else None


def acquire_run_lock():
    """
    Allow only one disk.py run at a time on this machine. If cron and an
    old systemd timer start it together, the second run exits instead of
    writing to the sheet (or adding a row) a second time.
    """
    # One lock per mount point: a portal that monitors two disks
    # (e.g. /home/royal/HDD and /home/royal/HDD_New) can run both at once.
    handle = open(BASE_DIR / f".disk-{mount_tag()}.lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("Another disk.py run is already in progress; exiting.")
        sys.exit(0)
    return handle  # keep a reference so the lock is held until exit


def get_hostname():
    return socket.gethostname()


def get_ip_address():
    """Find the primary outbound interface IP without sending application data."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))  # TEST-NET address; UDP connect sends no packet
            return sock.getsockname()[0]
    except OSError:
        try:
            output = subprocess.check_output(
                ["hostname", "-I"], text=True, timeout=5
            ).strip()
            return output.split()[0] if output else "Unavailable"
        except Exception:
            return "Unavailable"


def get_device_metadata():
    return {
        "hostname": get_hostname(),
        "ip_address": get_ip_address(),
        "folder": MONITOR_FOLDER,
        "mount_point": MOUNT_POINT,
    }


# ---------------------------------------------------------------------
# Disk collection and status
# ---------------------------------------------------------------------

def get_disk_usage():
    # A portal HDD that is not mounted would silently report the system
    # disk's numbers (the empty mount folder lives on /). Refuse instead:
    # the slot then stays empty and --mark-offline flags the device.
    if MOUNT_POINT != "/" and not os.path.ismount(MOUNT_POINT):
        raise RuntimeError(f"Disk is not mounted: {MOUNT_POINT}")

    disk = shutil.disk_usage(MOUNT_POINT)

    total = disk.total
    used = disk.used
    available = disk.free

    # df-style percentage, rounded up to a whole percentage.
    usage_percent = (
        math.ceil((used / (used + available)) * 100)
        if (used + available)
        else 0
    )

    return {
        **get_device_metadata(),
        "check_time": now_ist().strftime("%d-%m-%Y %H:%M:%S IST"),
        "total_gb": round(total / (1024 ** 3), 2),
        "used_gb": round(used / (1024 ** 3), 2),
        "available_gb": round(available / (1024 ** 3), 2),
        "usage_percent": usage_percent,
    }


# ---------------------------------------------------------------------
# Camera reachability (local LAN only: works even without internet)
# ---------------------------------------------------------------------

def parse_cameras():
    """CAMERA_IPS -> [(ip, name)]. Name defaults to the IP."""
    cameras = []
    for item in CAMERA_IPS.split(","):
        item = item.strip()
        if not item:
            continue
        ip, _, name = item.partition(":")
        cameras.append((ip.strip(), name.strip() or ip.strip()))
    return cameras


def camera_reachable(ip):
    """UP if the camera answers ping, or accepts a TCP connection on the
    RTSP/HTTP port (some cameras block ping)."""
    try:
        if subprocess.run(
            ["ping", "-c", "2", "-W", "2", ip],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        ).returncode == 0:
            return True
    except Exception:
        pass
    for port in CAMERA_PORTS:
        try:
            with socket.create_connection((ip, port), timeout=3):
                return True
        except OSError:
            continue
    return False


CAMERA_OK = {"WORKING", "NORMAL", "0", "N/A", "NO CAMERA"}


def check_cameras():
    """
    Check all cameras in parallel. Returns None when no cameras are set,
    otherwise {"total", "reachable", "unreachable", "status", "down"}.
    Status: WORKING (all up), NOT WORKING: <names> / NOT WORKING: all.
    """
    cameras = parse_cameras()
    if not cameras:
        return None
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(16, len(cameras))) as pool:
        results = list(pool.map(lambda cam: camera_reachable(cam[0]), cameras))
    down = [f"{name} ({ip})" if name != ip else ip
            for (ip, name), up in zip(cameras, results) if not up]
    total, unreachable = len(cameras), len(down)
    if unreachable == 0:
        status = "WORKING"
    elif unreachable == total:
        status = "NOT WORKING: all"
    else:
        status = "NOT WORKING: " + ", ".join(down)
    return {"total": total, "reachable": total - unreachable,
            "unreachable": unreachable, "status": status, "down": down,
            "checked_at": now_ist().strftime("%H:%M")}


# The scheduled run checks the cameras AT the slot time and keeps the
# result here; if the internet is down, catch-up later uploads this
# slot-time result instead of a new (late) check.
def _camera_file():
    return BASE_DIR / f".cameras-{mount_tag()}.json"


def save_camera_result(slot, result):
    import json
    today = now_ist().strftime("%d-%m-%Y")
    try:
        data = json.loads(_camera_file().read_text())
        if data.get("date") != today:
            data = {}
    except (OSError, ValueError):
        data = {}
    data["date"] = today
    data[slot] = result
    _camera_file().write_text(json.dumps(data))


def load_camera_result(slot):
    import json
    try:
        data = json.loads(_camera_file().read_text())
    except (OSError, ValueError):
        return None
    if data.get("date") != now_ist().strftime("%d-%m-%Y"):
        return None
    return data.get(slot)


def determine_status(usage_percent):
    if usage_percent >= CRITICAL_THRESHOLD:
        return "CRITICAL"
    if usage_percent >= WARNING_THRESHOLD:
        return "WARNING"
    return "NORMAL"


# ---------------------------------------------------------------------
# Google Sheets authentication and worksheet
# ---------------------------------------------------------------------

def with_sheets_retry(action, description):
    """
    Run a Google Sheets action, retrying on quota (429) and temporary
    server errors. The action must be safe to repeat from the start.
    """
    wait = SHEETS_RETRY_WAIT

    for attempt in range(1, SHEETS_MAX_ATTEMPTS + 1):
        try:
            return action()
        except gspread.exceptions.APIError as exc:
            status_code = getattr(
                getattr(exc, "response", None), "status_code", None
            )
            if (
                status_code not in SHEETS_RETRYABLE_STATUS
                or attempt == SHEETS_MAX_ATTEMPTS
            ):
                raise

            # Random extra wait so devices do not all retry at the same moment.
            delay = wait + random.randint(0, wait // 2)
            log(
                f"Google Sheets {description} failed with HTTP {status_code}; "
                f"retrying in {delay}s "
                f"(attempt {attempt}/{SHEETS_MAX_ATTEMPTS})"
            )
            time.sleep(delay)
            wait = min(wait * 2, SHEETS_RETRY_WAIT_MAX)
        except requests.exceptions.RequestException as exc:
            # Network errors/timeouts, and server errors whose reply is not
            # JSON (seen as JSONDecodeError under load). Safe to retry.
            if attempt == SHEETS_MAX_ATTEMPTS:
                raise
            delay = wait + random.randint(0, wait // 2)
            log(
                f"Google Sheets {description} failed "
                f"({type(exc).__name__}); retrying in {delay}s "
                f"(attempt {attempt}/{SHEETS_MAX_ATTEMPTS})"
            )
            time.sleep(delay)
            wait = min(wait * 2, SHEETS_RETRY_WAIT_MAX)


def get_google_client():
    if not OAUTH_CLIENT_FILE.exists():
        raise FileNotFoundError(
            f"OAuth client file not found: {OAUTH_CLIENT_FILE}"
        )

    credentials = None

    if TOKEN_FILE.exists():
        credentials = Credentials.from_authorized_user_file(
            str(TOKEN_FILE), SCOPES
        )

    if credentials and credentials.expired and credentials.refresh_token:
        session = requests.Session()
        session.request = functools.partial(session.request, timeout=60)
        credentials.refresh(Request(session=session))

    if not credentials or not credentials.valid:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(OAUTH_CLIENT_FILE), SCOPES
        )
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            open_browser=True,
            success_message=(
                "Google authentication successful. "
                "You can close this browser window."
            ),
        )

    # token.json is an authentication credential, not monitoring history.
    # Write it only when it changed, and atomically (temp file + rename), so
    # a power cut or a killed run can never leave an empty/broken token.json.
    token_json = credentials.to_json()
    try:
        current = TOKEN_FILE.read_text(encoding="utf-8")
    except OSError:
        current = None
    if token_json != current:
        temp_file = TOKEN_FILE.with_name(f".{TOKEN_FILE.name}.{os.getpid()}.tmp")
        try:
            temp_file.write_text(token_json, encoding="utf-8")
            os.replace(temp_file, TOKEN_FILE)
        except OSError:
            # e.g. disk full: keep the old token.json, never leave temp files.
            temp_file.unlink(missing_ok=True)
            raise
    client = gspread.authorize(credentials)
    # Never wait forever on a stalled connection: give up after 60 s per
    # request (connect 15 s) so with_sheets_retry tries again.
    client.set_timeout((15, 60))
    return client


def write_headers(worksheet):
    worksheet.update(
        range_name="A1:Z1",
        values=[HEADERS],
        value_input_option="RAW"
    )


# Red background for CRITICAL usage (75% or above). Applied as a Google
# Sheets conditional-format rule, so the Sheet colours the cells itself and
# devices need no extra API requests. Copied with the Template every day.
CRITICAL_RED = {"red": 0.96, "green": 0.42, "blue": 0.42}
CRITICAL_MARK = "disk-critical"   # used to recognise our own rules


# Header row colours: one colour per column group, white bold text.
DEVICE_COLOUR = {"red": 0.20, "green": 0.27, "blue": 0.36}   # device info: slate
SLOT_COLOURS = {
    "09:00": {"red": 0.16, "green": 0.38, "blue": 0.67},      # blue
    "12:25": {"red": 0.18, "green": 0.49, "blue": 0.20},      # green
    "17:00": {"red": 0.80, "green": 0.40, "blue": 0.07},      # orange
}
CAMERA_HEADER_COLOUR = {"red": 0.42, "green": 0.25, "blue": 0.63}   # purple


def header_groups():
    """(start, end, colour) of every header group in the current layout."""
    groups = [(0, 5, DEVICE_COLOUR)]
    groups += [(start, start + 7, SLOT_COLOURS[slot])
               for slot, start in SLOTS.items()]
    if CAMERA_TOTAL_COL is not None:
        groups.append((CAMERA_TOTAL_COL, CAMERA_TOTAL_COL + 1,
                       CAMERA_HEADER_COLOUR))
        groups += [(start, start + 3, CAMERA_HEADER_COLOUR)
                   for start in CAMERA_SLOTS.values()]
    return groups


def header_format_requests(sheet_id):
    """Colour the header row by group (current layout), freeze it and A-B."""
    requests = []
    for start, end, colour in header_groups():
        requests.append({"repeatCell": {
            "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1,
                      "startColumnIndex": start, "endColumnIndex": end},
            "cell": {"userEnteredFormat": {
                "backgroundColor": colour,
                "horizontalAlignment": "CENTER",
                "verticalAlignment": "MIDDLE",
                "wrapStrategy": "WRAP",
                "textFormat": {
                    "bold": True,
                    "foregroundColor": {"red": 1, "green": 1, "blue": 1},
                },
                "borders": {
                    side: {"style": "SOLID",
                           "color": {"red": 1, "green": 1, "blue": 1}}
                    for side in ("left", "right")
                },
            }},
            "fields": ("userEnteredFormat(backgroundColor,horizontalAlignment,"
                       "verticalAlignment,wrapStrategy,textFormat,borders)"),
        }})
    requests.append({"updateDimensionProperties": {
        "range": {"sheetId": sheet_id, "dimension": "ROWS",
                  "startIndex": 0, "endIndex": 1},
        "properties": {"pixelSize": 42},
        "fields": "pixelSize",
    }})
    requests.append({"updateSheetProperties": {
        "properties": {"sheetId": sheet_id, "gridProperties": {
            "frozenRowCount": 1, "frozenColumnCount": 2}},
        "fields": "gridProperties(frozenRowCount,frozenColumnCount)",
    }})
    return requests


def add_camera_columns(spreadsheet, worksheet):
    """
    Make sure the tab has the camera columns. A tab that already has them
    (in any layout) is left alone; otherwise the 10 camera headers are
    added after the last header (AA-AJ for the classic layout), purple.
    Safe to repeat. Returns True when something was added.
    """
    header = worksheet.row_values(1)
    apply_layout(header, worksheet.title)
    if CAMERA_TOTAL_COL is not None:
        return False
    start = len(header)
    end = start + len(CAMERA_HEADERS)
    if worksheet.col_count < end:
        spreadsheet.batch_update({"requests": [{"appendDimension": {
            "sheetId": worksheet.id, "dimension": "COLUMNS",
            "length": end - worksheet.col_count}}]})
        worksheet._properties["gridProperties"]["columnCount"] = end
    first = gspread.utils.rowcol_to_a1(1, start + 1)
    last = gspread.utils.rowcol_to_a1(1, end)
    worksheet.update(range_name=f"{first}:{last}", values=[CAMERA_HEADERS],
                     value_input_option="RAW")
    apply_layout(header + CAMERA_HEADERS, worksheet.title)
    spreadsheet.batch_update({"requests": [{"repeatCell": {
        "range": {"sheetId": worksheet.id, "startRowIndex": 0,
                  "endRowIndex": 1, "startColumnIndex": start,
                  "endColumnIndex": end},
        "cell": {"userEnteredFormat": {
            "backgroundColor": CAMERA_HEADER_COLOUR,
            "horizontalAlignment": "CENTER",
            "verticalAlignment": "MIDDLE",
            "wrapStrategy": "WRAP",
            "textFormat": {"bold": True, "foregroundColor":
                           {"red": 1, "green": 1, "blue": 1}},
        }},
        "fields": ("userEnteredFormat(backgroundColor,horizontalAlignment,"
                   "verticalAlignment,wrapStrategy,textFormat)"),
    }}]})
    return True


def format_header(spreadsheet, sheet_id):
    spreadsheet.batch_update({"requests": header_format_requests(sheet_id)})


def add_critical_colour_rules(spreadsheet, sheet_id):
    """
    For each slot, colour "Usage %" and "Disk Status" red when that slot's
    usage is 75% or more. Does nothing if the rules are already there.
    """
    metadata = spreadsheet.fetch_sheet_metadata(params={
        "fields": "sheets(properties(sheetId),conditionalFormats)"
    })
    for sheet in metadata.get("sheets", []):
        if sheet["properties"]["sheetId"] != sheet_id:
            continue
        for rule in sheet.get("conditionalFormats", []):
            values = (rule.get("booleanRule", {}).get("condition", {})
                      .get("values", []))
            if any(CRITICAL_MARK in v.get("userEnteredValue", "")
                   for v in values):
                return False  # already added

    requests = []
    for slot, start in SLOTS.items():
        usage_col = start + 4                      # e.g. J for 09:00
        letter = gspread.utils.rowcol_to_a1(1, usage_col + 1)[:-1]
        formula = (f'=AND(ISNUMBER(${letter}2), ${letter}2>={CRITICAL_THRESHOLD:g},'
                   f' N("{CRITICAL_MARK}")=0)')
        requests.append({"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [{
                "sheetId": sheet_id,
                "startRowIndex": 1,                 # below the header
                "startColumnIndex": usage_col,      # Usage %
                "endColumnIndex": usage_col + 2,    # .. Disk Status
            }],
            "booleanRule": {
                "condition": {"type": "CUSTOM_FORMULA",
                              "values": [{"userEnteredValue": formula}]},
                "format": {"backgroundColor": CRITICAL_RED,
                           "textFormat": {"bold": True}},
            },
        }}})
    spreadsheet.batch_update({"requests": requests})
    return True


def _find_sheet(metadata, title):
    for sheet in metadata.get("sheets", []):
        if sheet["properties"]["title"] == title:
            return sheet["properties"]
    return None


def get_daily_worksheet():
    """
    Return today's worksheet and all of its rows.

    Today's tab is a copy of the "Template" tab (fixed device rows in a
    fixed order). If there is no Template tab, an empty tab is created.
    """
    client = get_google_client()
    spreadsheet = client.open_by_key(SPREADSHEET_ID)
    sheet_name = now_ist().strftime("%d-%m-%Y")

    metadata = spreadsheet.fetch_sheet_metadata()
    properties = _find_sheet(metadata, sheet_name)

    if properties:
        worksheet = gspread.Worksheet(
            spreadsheet, properties, spreadsheet.id, spreadsheet.client
        )
        log(f"Using existing worksheet: {sheet_name}")
    else:
        # Every device asks Google for the SAME fixed sheet ID for a given
        # day (e.g. 20261112). Only the first request can succeed; all the
        # others are rejected, so Google never makes "_conflict" copies.
        sheet_id = int(now_ist().strftime("%Y%m%d"))
        template = _find_sheet(metadata, TEMPLATE_SHEET)
        position = len(metadata.get("sheets", []))

        if template:
            request = {"duplicateSheet": {
                "sourceSheetId": template["sheetId"],
                "newSheetId": sheet_id,
                "newSheetName": sheet_name,
                "insertSheetIndex": position,
            }}
        else:
            request = {"addSheet": {"properties": {
                "sheetId": sheet_id,
                "title": sheet_name,
                "index": position,
                "gridProperties": {
                    "rowCount": 1000,
                    "columnCount": len(HEADERS),
                },
            }}}

        try:
            reply = spreadsheet.batch_update({"requests": [request]})
            reply = reply["replies"][0]
            created = (reply.get("duplicateSheet") or reply["addSheet"])
            worksheet = gspread.Worksheet(
                spreadsheet, created["properties"],
                spreadsheet.id, spreadsheet.client,
            )

            # Safety net: if Google still renamed our sheet, remove it.
            if worksheet.title != sheet_name:
                log(f"Removing duplicate worksheet: {worksheet.title}")
                spreadsheet.del_worksheet(worksheet)
                worksheet = spreadsheet.worksheet(sheet_name)
            else:
                source = f" from '{TEMPLATE_SHEET}'" if template else ""
                log(f"Created worksheet: {sheet_name}{source}")
                if not template:
                    write_headers(worksheet)
                    apply_layout(HEADERS, worksheet.title)
                    format_header(spreadsheet, worksheet.id)
                # (A copy of the Template keeps the Template's colours.)
                if add_critical_colour_rules(spreadsheet, worksheet.id):
                    log("Added red colour rule for CRITICAL usage.")

        except gspread.exceptions.APIError as exc:
            if exc.response.status_code != 400:
                raise  # 429/5xx: let with_sheets_retry handle it
            # Another device created today's sheet first. Use that one.
            try:
                worksheet = spreadsheet.worksheet(sheet_name)
            except gspread.WorksheetNotFound:
                raise exc
            log(f"Worksheet already exists. Using: {sheet_name}")

    rows = worksheet.get_all_values()

    # New empty tab, or a previous attempt failed before writing headers.
    if not rows or not any(rows[0]):
        write_headers(worksheet)
        apply_layout(HEADERS, worksheet.title)
        return worksheet, [list(HEADERS)] + rows[1:]

    # Read the column positions from this tab's header row.
    apply_layout(rows[0], worksheet.title)

    return worksheet, rows


# ---------------------------------------------------------------------
# Google Sheets: one fixed row per device, update only one time slot
# ---------------------------------------------------------------------

def find_device_row(rows, device):
    """
    Return the sheet row number of this device, or None if it has no row.

    A row matches on Hostname (B) + Mount Point (E), plus IP (C) or site (A).
    The mount point is included because one machine can monitor two disks
    (e.g. ANPR: /home/royal/HDD and /home/royal/HDD_New). IP alone is not
    used because different sites reuse the same LAN addresses.
    """
    ip_address = device["ip_address"].strip()
    if not ip_address or ip_address == "Unavailable":
        raise RuntimeError("Could not determine this device's IP address.")

    hostname = device["hostname"].strip()
    mount = device["mount_point"].strip()
    site = SITE_NAME.strip().lower()

    candidates = []
    for row_number, row in enumerate(rows[1:], start=2):
        row = [str(cell).strip() for cell in row] + [""] * 5
        if row[1] != hostname or row[4] != mount:
            continue
        same_ip = row[2] == ip_address
        same_site = row[0].lower() == site
        if same_ip or same_site:
            candidates.append((same_ip and same_site, row_number))

    if not candidates:
        return None
    candidates.sort(key=lambda item: not item[0])  # exact matches first
    return candidates[0][1]


def camera_values(cameras):
    """The 3 per-slot camera cells: Reachable, Unreachable, Status."""
    return [cameras["reachable"], cameras["unreachable"], cameras["status"]]


def upsert_slot(worksheet, rows, slot, device, online=True, disk=None, status="",
                device_status="ONLINE", cameras=None):
    """
    Write only this slot's 7 cells (e.g. F:L for 09:00) in the device's row.
    Columns A-E (site, hostname, IP, folder, mount) are never changed, so
    the fixed layout from the Template tab stays as it is.
    """
    if slot not in SLOTS:
        raise ValueError(f"Invalid slot '{slot}'. Choose one of {list(SLOTS)}.")

    if online and disk:
        slot_values = [
            disk["check_time"],
            disk["total_gb"],
            disk["used_gb"],
            disk["available_gb"],
            disk["usage_percent"],
            status,
            device_status,
        ]
    else:
        # OFFLINE: disk fields are blank; device status is OFFLINE.
        slot_values = [
            now_ist().strftime("%d-%m-%Y %H:%M:%S IST"),
            "", "", "", "", "",
            "OFFLINE",
        ]

    start = SLOTS[slot]
    row_number = find_device_row(rows, device)

    if row_number:
        first = gspread.utils.rowcol_to_a1(row_number, start + 1)
        last = gspread.utils.rowcol_to_a1(row_number, start + 7)
        if cameras and CAMERA_TOTAL_COL is None:
            # Tab has no camera columns yet (run --format-sheet once).
            # Never lose the disk values because of that.
            log("Sheet has no camera columns yet; storing disk only. "
                "Run: disk.py --format-sheet")
            cameras = None
        if not cameras:
            worksheet.update(
                range_name=f"{first}:{last}",
                values=[slot_values],
                value_input_option="USER_ENTERED",
            )
            return row_number
        # Disk cells + camera cells in ONE request (no extra quota).
        cam_start = CAMERA_SLOTS[slot]
        worksheet.batch_update([
            {"range": f"{first}:{last}", "values": [slot_values]},
            {"range": gspread.utils.rowcol_to_a1(
                row_number, CAMERA_TOTAL_COL + 1),
             "values": [[cameras["total"]]]},
            {"range": "{}:{}".format(
                gspread.utils.rowcol_to_a1(row_number, cam_start + 1),
                gspread.utils.rowcol_to_a1(row_number, cam_start + 3)),
             "values": [camera_values(cameras)]},
        ], value_input_option="USER_ENTERED")
        return row_number

    # Device is not in the Template yet: add it at the bottom. Append lets
    # Google give every such device its own row, even at the same second.
    log("Device not found in the sheet; adding it at the bottom. "
          f"Add it to the '{TEMPLATE_SHEET}' tab to give it a fixed place.")
    if cameras and CAMERA_TOTAL_COL is None:
        cameras = None
    new_row = [""] * ROW_WIDTH
    new_row[0:5] = [
        SITE_NAME,
        device["hostname"],
        device["ip_address"],
        device["folder"],
        device["mount_point"],
    ]
    new_row[start:start + 7] = slot_values
    if cameras:
        new_row[CAMERA_TOTAL_COL] = cameras["total"]
        cam_start = CAMERA_SLOTS[slot]
        new_row[cam_start:cam_start + 3] = camera_values(cameras)
    response = worksheet.append_row(
        new_row,
        value_input_option="USER_ENTERED",
        insert_data_option="INSERT_ROWS",
        table_range="A1:Z1",
    )
    updated_range = response.get("updates", {}).get("updatedRange", "")
    match = re.search(r"![A-Z]+(\d+)", updated_range)
    return int(match.group(1)) if match else updated_range


# ---------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------

def send_email(subject, body):
    if not EMAIL_TO:
        log("Email skipped: EMAIL_TO is empty in .env")
        return False

    required = {
        "SMTP_USERNAME": SMTP_USERNAME,
        "SMTP_PASSWORD": SMTP_PASSWORD,
        "EMAIL_FROM": EMAIL_FROM,
    }
    missing = [key for key, value in required.items() if not value]
    if missing:
        log("Email skipped; missing .env values: " + ", ".join(missing))
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = EMAIL_FROM
    message["To"] = ", ".join(EMAIL_TO)
    message.set_content(body)

    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
            server.starttls()
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
            server.send_message(message)
        log("Email sent successfully.")
        return True
    except Exception as exc:
        log(f"Email sending failed: {exc}")
        return False


def send_check_email(disk, status, slot, device_status="ONLINE", cameras=None):
    late = "" if device_status == "ONLINE" else " (LATE)"
    cam = ""
    if cameras and cameras["unreachable"]:
        cam = f" | CAMERA {cameras['unreachable']}/{cameras['total']} NOT WORKING"
    subject = (
        f"[DISK {status}] {disk['hostname']} "
        f"- {disk['usage_percent']}% - {slot}{late}{cam}"
    )
    camera_text = ""
    if cameras:
        camera_text = (
            f"\nTotal Cameras  : {cameras['total']}\n"
            f"Reachable      : {cameras['reachable']}\n"
            f"Unreachable    : {cameras['unreachable']}\n"
            f"Camera Status  : {cameras['status']}\n"
            f"Camera Checked : {cameras.get('checked_at', '')}\n"
        )
    body = f"""Ubuntu Disk Monitoring Check

Hostname       : {disk['hostname']}
IP Address     : {disk['ip_address']}
Folder Path    : {disk['folder']}
Mount Point    : {disk['mount_point']}
Scheduled Slot : {slot}
Check Time     : {disk['check_time']}

Total          : {disk['total_gb']:.2f} GB
Used           : {disk['used_gb']:.2f} GB
Available      : {disk['available_gb']:.2f} GB
Usage          : {disk['usage_percent']}%
Disk Status    : {status}
Device Status  : {device_status}
{camera_text}
Thresholds:
NORMAL         : below 70%
WARNING        : 70% to below 75%
CRITICAL       : 75% or above

This is an automated monitoring email.
"""
    return send_email(subject, body)


def send_daily_report(rows):
    # Skip site title rows and blank gap rows (they have no hostname).
    rows = [rows[0]] + [r for r in rows[1:] if len(r) > 1 and r[1].strip()]
    if len(rows) <= 1:
        log("Daily report skipped: no device rows found.")
        return False

    today = now_ist().strftime("%d-%m-%Y")
    lines = [
        f"Daily Ubuntu Disk Monitoring Report - {today}",
        "",
        f"Devices recorded: {len(rows) - 1}",
        "",
    ]

    # Summarize the latest populated slot for each device.
    counts = {"NORMAL": 0, "WARNING": 0, "CRITICAL": 0, "OFFLINE": 0, "NO DATA": 0}
    late_devices = []

    camera_down = []

    for row in rows[1:]:
        row += [""] * (ROW_WIDTH - len(row))
        # Any slot today with a camera not NORMAL.
        for slot, cam_start in CAMERA_SLOTS.items():
            cam_status = row[cam_start + 2].strip()
            # Portals have no cameras (0); old devices still write NORMAL.
            if cam_status and cam_status.upper() not in CAMERA_OK:
                camera_down.append(f"{row[1]} ({row[0]}) {slot}: {cam_status}")
        latest = None
        for start in reversed(list(SLOTS.values())):   # 17:00 first
            if row[start] or row[start + 6]:
                latest = row[start:start + 7]
                break

        if not latest:
            counts["NO DATA"] += 1
            continue

        device_status = latest[6]
        disk_status = latest[5]
        if device_status == "OFFLINE":
            counts["OFFLINE"] += 1
        elif disk_status in counts:
            counts[disk_status] += 1
        else:
            counts["NO DATA"] += 1

        lines.append(
            f"{row[1]} ({row[2]}): "
            f"{device_status or 'UNKNOWN'} / {disk_status or 'N/A'} / "
            f"Usage {latest[4] or 'N/A'}%"
        )
        # Slots today where the device was offline at the slot time
        # (OFFLINE, or LATE = stored later when the network came back).
        missed = [slot for slot, start in SLOTS.items()
                  if row[start + 6] == "OFFLINE"
                  or row[start + 6].startswith("LATE")]
        if missed:
            late_devices.append(
                f"{row[1]} ({row[0]}): offline at {', '.join(missed)}")

    lines.extend([
        "",
        "Latest recorded status totals:",
        *(f"{key}: {value}" for key, value in counts.items()),
        "",
        f"Devices offline at one or more slots today: {len(late_devices)}",
        *late_devices,
        "",
        f"Camera problems today: {len(camera_down)}",
        *camera_down,
    ])

    return send_email(
        f"[DAILY DISK REPORT] {today}",
        "\n".join(lines),
    )


def camera_status_word(value):
    """New word for an old camera status, or None if it needs no change."""
    value = value.strip()
    if value == "NORMAL":
        return "WORKING"
    if value.startswith("CRITICAL"):
        return "NOT WORKING: all"
    if value.startswith("WARNING"):
        down = value.split(":", 1)[-1].strip()
        return "NOT WORKING: " + re.sub(r"\s*down$", "", down)
    return None


def mark_offline(slot):
    """
    Run on ONE machine after a slot (e.g. 09:15). Every device row with no
    data for this slot is marked OFFLINE with the check time; disk cells
    stay blank and other slots are untouched. All rows are written in a
    single batch request. Sends one email listing the offline devices.
    """
    worksheet, rows = get_daily_worksheet()
    start = SLOTS[slot]
    check_time = now_ist().strftime("%d-%m-%Y %H:%M:%S IST")
    updates, offline = [], []

    for row_number, row in enumerate(rows[1:], start=2):
        row = list(row) + [""] * ROW_WIDTH
        if not row[1].strip():
            continue  # site title row or blank gap row
        if row[start].strip() or row[start + 6].strip():
            continue  # this device already reported for this slot
        first = gspread.utils.rowcol_to_a1(row_number, start + 1)
        last = gspread.utils.rowcol_to_a1(row_number, start + 7)
        updates.append({
            "range": f"{first}:{last}",
            "values": [[check_time, "", "", "", "", "", "OFFLINE"]],
        })
        offline.append(f"{row[0]} / {row[1]} ({row[2]}) {row[4]}")

    # Devices still on an older disk.py write NORMAL / WARNING / CRITICAL
    # as camera status: rewrite those to WORKING / NOT WORKING (same request).
    old_words = 0
    for row_number, row in enumerate(rows[1:], start=2):
        if CAMERA_TOTAL_COL is None:
            break  # tab without camera columns
        row = list(row) + [""] * ROW_WIDTH
        for cam_start in CAMERA_SLOTS.values():
            new = camera_status_word(row[cam_start + 2])
            if new:
                updates.append({"range": gspread.utils.rowcol_to_a1(
                    row_number, cam_start + 3), "values": [[new]]})
                old_words += 1
    if old_words:
        log(f"Camera status: {old_words} old NORMAL/WARNING/CRITICAL "
            f"value(s) changed to WORKING / NOT WORKING.")

    if not offline:
        if updates:
            worksheet.batch_update(updates, value_input_option="USER_ENTERED")
        log(f"All devices reported for slot {slot}. Nothing marked OFFLINE.")
        return []

    worksheet.batch_update(updates, value_input_option="USER_ENTERED")
    log(f"Marked {len(offline)} device(s) OFFLINE for slot {slot}.")
    for line in offline:
        log(f"  OFFLINE: {line}")
    return offline


def send_offline_email(slot, offline):
    if not offline:
        return False
    today = now_ist().strftime("%d-%m-%Y")
    body = "\n".join([
        f"These devices did not report for the {slot} IST check on {today}:",
        "",
        *offline,
        "",
        "They are marked OFFLINE in the Google Sheet for this slot.",
        "This is an automated monitoring email.",
    ])
    return send_email(
        f"[DISK OFFLINE] {len(offline)} device(s) - {slot} - {today}", body
    )


# ---------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Ubuntu disk monitor using Google Sheets only."
    )
    parser.add_argument(
        "--slot",
        choices=list(SLOTS),
        help="Required scheduled slot: 09:00, 12:25, or 17:00",
    )
    parser.add_argument(
        "--daily-report",
        action="store_true",
        help="Send a daily summary email from today's Google worksheet.",
    )
    parser.add_argument(
        "--create-sheet",
        action="store_true",
        help=(
            "Only create today's worksheet if missing. Run this from ONE "
            "machine before 09:00 so devices never create it at the same time."
        ),
    )
    parser.add_argument(
        "--mark-offline",
        choices=list(SLOTS),
        metavar="SLOT",
        help=(
            "Run on ONE machine after a slot (e.g. 09:15 for 09:00): mark "
            "devices with no data for that slot as OFFLINE and email the list."
        ),
    )
    parser.add_argument(
        "--format-sheet",
        action="store_true",
        help=(
            "Colour the header row and add the red CRITICAL (75%%+) rule to "
            "today's worksheet and the Template tab (safe to repeat)."
        ),
    )
    parser.add_argument(
        "--catch-up",
        action="store_true",
        help=(
            "Run every 30 minutes and at boot: if this device missed the "
            "latest slot (switched off, no network), store it now. Does "
            "nothing when the slot is already stored."
        ),
    )
    parser.add_argument(
        "--check-cameras",
        action="store_true",
        help=("Test only: ping the cameras in CAMERA_IPS and print the "
              "result. Writes nothing to Google and sends no email."),
    )
    args = parser.parse_args()

    if args.check_cameras:
        cams = parse_cameras()
        if not cams:
            print("No cameras set. Add CAMERA_IPS=ip1,ip2 to .env")
            return
        for ip, name in cams:
            up = camera_reachable(ip)
            print(f"  {name:<20} {ip:<16} {'REACHABLE' if up else 'UNREACHABLE'}")
        result = check_cameras()
        print(f"Total Cameras: {result['total']}  Reachable: {result['reachable']}"
              f"  Unreachable: {result['unreachable']}  Status: {result['status']}")
        return

    if args.catch_up:
        slot = current_slot()
        if not slot or slot_already_stored(slot):
            return  # nothing to do (quiet: runs every 30 minutes)
        lock = acquire_run_lock()

        # No local marker (e.g. first run after an update): check the Sheet
        # once, so a slot that is already stored is not overwritten.
        offline_mark = {}

        def already_in_sheet():
            _, rows = get_daily_worksheet()
            row_number = find_device_row(rows, get_device_metadata())
            if not row_number:
                return False
            row = list(rows[row_number - 1]) + [""] * ROW_WIDTH
            start = SLOTS[slot]
            if row[start + 6].strip() == "OFFLINE":
                # Keep when ESI marked it OFFLINE, e.g. "12:40".
                found = re.search(r"\d\d:\d\d", row[start])
                offline_mark["time"] = found.group(0) if found else ""
                return False
            return bool(row[start].strip())

        # All devices start catch-up at the same minute: spread the check.
        time.sleep(random.randint(0, min(120, SHEETS_START_JITTER)))
        if with_sheets_retry(already_in_sheet, "catch-up check"):
            remember_slot_stored(slot)
            return
        log(f"CATCH-UP: slot {slot} was missed on this device; storing it now.")
        args.slot = slot
        # The device was NOT online at the slot time: never write "ONLINE"
        # for a catch-up. Write LATE (and when it was marked OFFLINE).
        late_at = now_ist().strftime("%H:%M")
        if "time" in offline_mark:
            device_status = (f"LATE {late_at} "
                             f"(OFFLINE at {offline_mark['time'] or slot})")
        else:
            device_status = f"LATE {late_at}"
    else:
        device_status = "ONLINE"

    if args.format_sheet:
        def format_sheets():
            worksheet, _ = get_daily_worksheet()
            spreadsheet = worksheet.spreadsheet
            targets = [worksheet]
            try:
                targets.append(spreadsheet.worksheet(TEMPLATE_SHEET))
            except gspread.WorksheetNotFound:
                pass
            for target in targets:
                # Colours follow this tab's own layout (classic or grouped).
                apply_layout(target.row_values(1), target.title)
                format_header(spreadsheet, target.id)
                log(f"{target.title}: header colours applied")
                added = add_critical_colour_rules(spreadsheet, target.id)
                log(f"{target.title}: "
                    f"{'red CRITICAL rule added' if added else 'rule already present'}")
                cams = add_camera_columns(spreadsheet, target)
                log(f"{target.title}: "
                    f"{'camera columns added' if cams else 'camera columns present'}")
        with_sheets_retry(format_sheets, "format")
        return

    if args.create_sheet:
        lock = acquire_run_lock()
        with_sheets_retry(get_daily_worksheet, "create")
        return

    if args.mark_offline:
        lock = acquire_run_lock()
        offline = with_sheets_retry(
            lambda: mark_offline(args.mark_offline), "offline marking"
        )
        send_offline_email(args.mark_offline, offline)
        return

    if args.daily_report:
        _, rows = with_sheets_retry(get_daily_worksheet, "read")
        send_daily_report(rows)
        return

    if not args.slot:
        parser.error("Pass --slot 09:00, --slot 12:25, or --slot 17:00")

    if not args.catch_up:
        lock = acquire_run_lock()

    log("=" * 60)
    log(f"DISK MONITORING - SLOT {args.slot} IST")
    log("=" * 60)

    # This initial version checks the central/local machine only.
    disk = get_disk_usage()
    status = determine_status(disk["usage_percent"])

    log(f"Hostname       : {disk['hostname']}")
    log(f"IP Address     : {disk['ip_address']}")
    log(f"Folder Path    : {disk['folder']}")
    log(f"Mount Point    : {disk['mount_point']}")
    log(f"Check Time     : {disk['check_time']}")
    log(f"Total GB       : {disk['total_gb']}")
    log(f"Used GB        : {disk['used_gb']}")
    log(f"Available GB   : {disk['available_gb']}")
    log(f"Usage          : {disk['usage_percent']}%")
    log(f"Disk Status    : {status}")
    log(f"Device Status  : {device_status}")

    # Cameras: the on-time run checks them now (at the slot time) and keeps
    # the result; a catch-up uses that slot-time result when it exists.
    cameras = None
    if parse_cameras():
        if args.catch_up:
            cameras = load_camera_result(args.slot)
        if cameras is None:
            cameras = check_cameras()
            save_camera_result(args.slot, cameras)
        log(f"Cameras        : {cameras['reachable']}/{cameras['total']} reachable"
            f" - {cameras['status']} (checked {cameras['checked_at']})")

    def update_sheet():
        worksheet, rows = get_daily_worksheet()
        return upsert_slot(
            worksheet=worksheet,
            rows=rows,
            slot=args.slot,
            device=disk,
            online=True,
            disk=disk,
            status=status,
            device_status=device_status,
            cameras=cameras,
        )

    if SHEETS_START_JITTER > 0:
        delay = random.randint(0, SHEETS_START_JITTER)
        log(f"Waiting {delay}s before updating Google Sheets...", flush=True)
        time.sleep(delay)

    row_number = with_sheets_retry(update_sheet, "update")
    log(f"Google Sheets updated: row {row_number}")
    remember_slot_stored(args.slot)

    # Per-check email: on-time runs always; a late (catch-up) run only for
    # WARNING/CRITICAL, so a flapping network does not flood the inbox with
    # OFFLINE -> ONLINE -> OFFLINE mails. The sheet still shows LATE.
    camera_problem = bool(cameras and cameras["unreachable"])
    if device_status == "ONLINE" or status != "NORMAL" or camera_problem:
        send_check_email(disk, status, args.slot, device_status, cameras)
    else:
        log("Late NORMAL reading: email skipped (stored in the sheet as LATE).")

    log("Monitoring check completed.")
    log("=" * 60)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"MONITORING FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
