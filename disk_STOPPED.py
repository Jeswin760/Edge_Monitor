#!/usr/bin/env python3
# Disk monitoring is STOPPED on this device.
# cron still starts this file, but it exits at once: nothing is read,
# nothing is written to Google Sheets and no email is sent.
# To turn monitoring back on, paste the full disk.py again.
import sys

sys.exit(0)
