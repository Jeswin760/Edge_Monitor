#!/usr/bin/env bash
# Build install_disk.sh: ONE block you paste into a device terminal to install
# the current disk.py (keeps that device's SITE_NAME / SPREADSHEET_ID in .env).
# Use it for devices deploy_site.sh cannot reach over SSH.
set -e
cd "$(dirname "$0")"
MD5=$(md5sum disk.py | cut -c1-32)
{
cat <<'HEAD'
cd "$HOME/auto-scripting" || { echo "Folder $HOME/auto-scripting not found"; exit 1; }
OLD_SITE=$(grep -oP '^SITE_NAME = "\K[^"]+' disk.py 2>/dev/null)
OLD_SHEET=$(grep -oP '^SPREADSHEET_ID = "\K[^"]+' disk.py 2>/dev/null)
cp disk.py "disk.py.old-$(date +%Y%m%d-%H%M)" 2>/dev/null
base64 -d > disk.py.gz <<'B64'
HEAD
gzip -9c disk.py | base64 -w 76
cat <<TAIL
B64
gunzip -f disk.py.gz
touch .env
if [ -n "\$OLD_SITE" ] && ! grep -q '^SITE_NAME=' .env; then echo "SITE_NAME=\$OLD_SITE" >> .env; fi
if [ -n "\$OLD_SHEET" ] && ! grep -q '^SPREADSHEET_ID=' .env; then echo "SPREADSHEET_ID=\$OLD_SHEET" >> .env; fi
echo "md5  : \$(md5sum disk.py | cut -c1-32)  (expect $MD5)"
echo "site : \$(grep '^SITE_NAME=' .env || echo 'SITE_NAME not set -> krishnagiri')"
python3 -m py_compile disk.py && echo "INSTALL OK"
TAIL
} > install_disk.sh
echo "Created install_disk.sh for disk.py md5 $MD5"
echo "Open it, copy ALL of it, paste into the device terminal."
