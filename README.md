# Disk Monitor – portal & edge devices → Google Sheets → email

Every portal and edge device checks its own disk three times a day, writes the
result into its **own fixed row** of today's Google Sheet tab, and emails the
result. Sites do not need to reach each other – only the internet.

```
 KRISHNAGIRI       CHENGALPATTU      SALEM            TIRUPPUR         ERODE
 Portal + Edges    Portal + Edges    Portal + Edges   Portal + Edges   Portal + Edges
 each: disk.py     each: disk.py     each: disk.py    each: disk.py    each: disk.py
      │                 │                 │                │                │
      └─────────────────┴────────┬────────┴────────────────┴────────────────┘
                                 │ HTTPS (443)            SMTP (587)
                                 ▼                            ▼
              GOOGLE SHEETS  "DD-MM-YYYY" tab per day      EMAIL
              copy of the "Template" tab:                  - per check, from every device
              one fixed row per device/disk,               - OFFLINE list + daily report
              site blocks, red cells at 75 %+                from ONE machine (ESI)
```

## Files

| File | Purpose |
|---|---|
| `disk.py` | The monitor. Runs on every device (`--slot`, `--catch-up`) and on ESI (`--create-sheet`, `--mark-offline`, `--daily-report`, `--format-sheet`). |
| `make_template.py` | Builds the **Template** tab (fixed device rows in site blocks) from recent days. Run once. |
| `check_sheet.py` | Read-only report: which device stored which slot, duplicates, conflict tabs. |
| `deploy_site.sh` | From one device of a site: installs `disk.py` + cron on all devices of that site over SSH. |
| `sites/devices_<site>.txt` | Device lists for `deploy_site.sh` (fill in the `TODO` lines). |
| `check_device.sh` | Paste on a device that misses slots: shows version, cron, timezone, uptime, internet, last log lines. |
| `build_device_setup.sh` | **Adding a device:** `./build_device_setup.sh <SITE_NAME> [MOUNT] [FOLDER]` → `setup_<SITE>.sh`. On the device: `nano setup.sh`, paste, `bash setup.sh`, `rm setup.sh`. Installs disk.py, token, .env, venv, cron and tests Google. Contains secrets – delete after use. |
| `build_installer.sh` | Creates `install_disk.sh`, a single paste block that installs `disk.py` on a device without SSH. |
| `cron/*.cron` | Cron lines: every device, portal second disk, ESI only. |
| `.env.example` | Settings template. Each device has its own `.env`. |
| `requirements-device.txt` | Python packages a device needs. |

Not in this folder (secrets, copy them yourself, never share): `token.json`,
`oauth_client.json`, `.env`.

## Daily flow

| Time (IST) | Where | What |
|---|---|---|
| 08:55 | ESI | `--create-sheet`: today's tab = copy of Template |
| 09:00 / 12:25 / 17:00 | every device | `--slot`: disk read at the slot time, upload spread over 5 min, only that slot's 7 cells written, email sent |
| 09:15 / 12:40 / 17:15 | ESI | `--mark-offline`: devices with no data → `OFFLINE` + one email listing them |
| every 30 min + at boot | every device | `--catch-up`: if the device missed the slot (off / no network), store it now |
| 17:20 | ESI | `--daily-report` email |

Sheet columns: A–E device (site, hostname, IP, folder, mount) · F–L 09:00 ·
M–S 12:25 · T–Z 17:00. A device's row is found by site + hostname + IP + mount,
so devices at different sites with the same LAN IP never mix.

## Setting up a site

> **Current network:** every portal/edge device is on its own separate LAN
> (each router uses 192.168.1.x), so devices cannot reach each other and
> `deploy_site.sh` fails with "No route to host". Update each device through
> its remote terminal instead: `nano disk.py` → paste → check `md5sum disk.py`
> → add the `cron/device.cron` lines with `crontab -e`.
> The steps below only apply if a site's devices ever share one LAN.

1. **One device of the site** (e.g. ESI for Krishnagiri) needs in `~/auto-scripting`:
   `disk.py`, `deploy_site.sh`, `token.json`, `oauth_client.json`, `.env`,
   and the site's `devices_<site>.txt`. Copy with `nano <file>` + paste.
2. Check, then deploy:
   ```bash
   cd ~/auto-scripting
   ./deploy_site.sh devices_krishnagiri.txt --check
   ./deploy_site.sh devices_krishnagiri.txt
   ```
   Every device should end with `OK`. `FAIL` = device off / wrong user or IP /
   no SSH – fix and run again (safe to repeat). The machine running the script
   is skipped; set it up by hand.
3. A device that cannot be reached over SSH: run `./build_installer.sh` here,
   paste `install_disk.sh` into its terminal, then add the lines from
   `cron/device.cron` with `crontab -e`.
4. ESI only: add `cron/central_esi.cron`.

### Device `.env`
| | Edge | Portal |
|---|---|---|
| `SITE_NAME` | `krishnagiri` | `Portal-krishnagiri` |
| `MOUNT_POINT` | `/` | the HDD mount (`df -h \| grep -i hdd`) |
| `MONITOR_FOLDER` | `/home/vidatt/Desktop/New_Edge/` | the HDD folder |

A portal with two disks (ANPR): `.env` holds the first disk; the second disk
gets the extra lines from `cron/portal_second_disk.cron` (deploy_site.sh does
this when the same `user@ip` is listed twice).

## Template tab

Created once: `venv/bin/python make_template.py --days 3` (preview) then `--apply`.
Edit it in Google Sheets to add devices or reorder. Columns A, B, C, E must match
each device's site, hostname, IP and mount exactly; keep columns F–Z empty.
A device not in Template is added at the bottom of the day's tab – move it into
its site block in Template so it gets a fixed place from the next day.

## Checking

```bash
venv/bin/python check_sheet.py                    # today
venv/bin/python check_sheet.py --date 13-11-2026
```
| Shows | Meaning |
|---|---|
| a time | stored at that time (`!` = CRITICAL, red in the Sheet) |
| `OFFLINE` | device did not report for that slot |
| `-` | nothing yet (before `--mark-offline` ran, or the device is not deployed) |

On a device that keeps missing slots, paste `check_device.sh` and read:
no cron lines → deploy; timezone not `Asia/Kolkata` → `sudo timedatectl set-timezone Asia/Kolkata`;
`up since` after the slot → device was off; `internet: FAIL` → network/firewall.

## Notes

- Google limits reads to ~60 per minute for the shared `token.json`; that is why
  uploads are spread over 5 minutes. The check time in the Sheet is still the
  real slot time.
- Every day gets a fixed tab ID, so `_conflict` tabs cannot appear.
- Only one run per device/disk at a time (lock file), so overlapping cron/systemd
  runs cannot add duplicate rows. Disable the old `disk-monitor.timer` /
  `scheduler.py` anyway.
# Edge_Monitor
