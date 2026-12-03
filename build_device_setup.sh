#!/usr/bin/env bash
# ---------------------------------------------------------------------
# Build ONE setup file for a new (or old) device. Paste it on the device
# with nano, run it once, then delete it (it contains token.json and the
# SMTP settings).
#
#   ./build_device_setup.sh krishnagiri                         # edge
#   ./build_device_setup.sh Erode
#   ./build_device_setup.sh Portal-Tiruppur /home/USER/HDD /home/USER/HDD
#   ./build_device_setup.sh krishnagiri / "" "" "192.168.1.51,192.168.1.52"   # + cameras
#
# Args: SITE_NAME [MOUNT_POINT=/] [MONITOR_FOLDER=/home/vidatt/Desktop/New_Edge/]
#       [EXTRA_MOUNTS] [CAMERA_IPS]   (CAMERA_IPS empty = keep the device's own)
# Output: setup_<SITE_NAME>.sh in this folder (chmod 600, git-ignored).
# ---------------------------------------------------------------------
set -e
cd "$(dirname "$0")"
SITE=${1:?Usage: ./build_device_setup.sh SITE_NAME [MOUNT_POINT] [MONITOR_FOLDER] [EXTRA_MOUNTS]}
MOUNT=${2:-/}
FOLDER=${3:-/home/vidatt/Desktop/New_Edge/}
EXTRA=${4:-}      # portal with more disks: "/home/royal/HDD_New" (space separated)
CAMERAS=${5:-}    # "192.168.1.51,192.168.1.52" or "ip:Name,ip:Name"
for f in disk.py token.json oauth_client.json .env; do
    [ -f "$f" ] || { echo "Missing $f in $(pwd)"; exit 1; }
done
MD5=$(md5sum disk.py | cut -c1-32)
OUT="${OUT:-setup_${SITE}.sh}"   # OUT=setup_X.sh to name it after a device

pack() { gzip -9c "$1" | base64 -w 76; }

umask 077
{
cat <<EOF
#!/usr/bin/env bash
# Device setup for SITE_NAME=$SITE  MOUNT_POINT=$MOUNT
# Run once:  bash setup.sh     then delete it:  rm setup.sh
SITE='$SITE'
MOUNT='$MOUNT'
FOLDER='$FOLDER'
EXTRA='$EXTRA'
CAMERAS='$CAMERAS'
EXPECT=$MD5
EOF
cat <<'EOF'
set -e
# Guard against using the wrong setup file: a portal file needs its HDD.
for m in "$MOUNT" $EXTRA; do
    if [ "$m" != "/" ] && ! mountpoint -q "$m"; then
        echo "STOP: this setup file is for SITE_NAME=$SITE with disk $m,"
        echo "      but $m is not mounted on $(hostname). Wrong setup file? Nothing was changed."
        exit 1
    fi
done
echo "Setting up $(hostname) as SITE_NAME=$SITE  MOUNT_POINT=$MOUNT"
DIR="$HOME/auto-scripting"
mkdir -p "$DIR" && cd "$DIR"
[ -f disk.py ] && cp disk.py "disk.py.old-$(date +%Y%m%d-%H%M)"
unpack() { base64 -d | gunzip > "$1"; }

unpack disk.py <<'B64'
EOF
pack disk.py
echo "B64"
echo "unpack token.json <<'B64'"
pack token.json
echo "B64"
echo "unpack oauth_client.json <<'B64'"
pack oauth_client.json
echo "B64"
echo "if [ ! -f .env ]; then unpack .env <<'B64'"
grep -vE '^(SITE_NAME|MOUNT_POINT|MONITOR_FOLDER|CAMERA_IPS)=' .env | gzip -9c | base64 -w 76
echo "B64"
echo "fi"
cat <<'EOF'
chmod 600 .env token.json

set_key() {
    if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env
    else echo "$1=$2" >> .env; fi
}
set_key SITE_NAME "$SITE"
set_key MOUNT_POINT "$MOUNT"
set_key MONITOR_FOLDER "$FOLDER"
[ -n "$CAMERAS" ] && set_key CAMERA_IPS "$CAMERAS"

# (Re)create the venv unless it already works (a failed earlier attempt
# can leave a broken venv folder behind).
if ! venv/bin/python -c "import gspread, dotenv, google_auth_oauthlib, requests" 2>/dev/null; then
    echo "Creating Python venv (needs internet)..."
    rm -rf venv
    if ! python3 -m venv venv >/dev/null 2>&1; then
        rm -rf venv
        PYV=$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
        echo "FAILED: Python venv support is missing. Run this, then run this file again:"
        echo "    sudo apt install -y python3-venv python${PYV}-venv"
        exit 1
    fi
    venv/bin/pip install -q gspread python-dotenv google-auth google-auth-oauthlib requests \
        || { echo "FAILED: pip install (internet?). Run this file again."; rm -rf venv; exit 1; }
fi

# Replace only the device lines (--slot / --catch-up). ESI's central lines
# (--create-sheet, --mark-offline, --daily-report) are kept as they are.
CENTRAL='--(create-sheet|mark-offline|daily-report|format-sheet)'
( { crontab -l 2>/dev/null | grep -vE 'disk\.py' ; crontab -l 2>/dev/null | grep -E "disk\.py.*$CENTRAL"; } || true
  echo "0 9   * * * cd $DIR && venv/bin/python -u disk.py --slot 09:00 >> cron.log 2>&1"
  echo "25 12 * * * cd $DIR && venv/bin/python -u disk.py --slot 12:25 >> cron.log 2>&1"
  echo "0 17  * * * cd $DIR && venv/bin/python -u disk.py --slot 17:00 >> cron.log 2>&1"
  echo "10,40 9-23 * * * cd $DIR && venv/bin/python -u disk.py --catch-up >> cron.log 2>&1"
  echo "@reboot sleep 180 && cd $DIR && venv/bin/python -u disk.py --catch-up >> cron.log 2>&1"
  for m in $EXTRA; do   # each extra disk: same 5 lines with MOUNT_POINT=...
    E="MOUNT_POINT=$m CAMERA_IPS="   # cameras are checked once, with the main disk
    echo "0 9   * * * cd $DIR && $E venv/bin/python -u disk.py --slot 09:00 >> cron.log 2>&1"
    echo "25 12 * * * cd $DIR && $E venv/bin/python -u disk.py --slot 12:25 >> cron.log 2>&1"
    echo "0 17  * * * cd $DIR && $E venv/bin/python -u disk.py --slot 17:00 >> cron.log 2>&1"
    echo "10,40 9-23 * * * cd $DIR && $E venv/bin/python -u disk.py --catch-up >> cron.log 2>&1"
    echo "@reboot sleep 180 && cd $DIR && $E venv/bin/python -u disk.py --catch-up >> cron.log 2>&1"
  done
) | crontab -
NDISK=$(( 1 + $(echo $EXTRA | wc -w) ))

echo
echo "================ RESULT"
GOT=$(md5sum disk.py | cut -c1-32)
[ "$GOT" = "$EXPECT" ] && echo "disk.py   : OK ($GOT)" || echo "disk.py   : WRONG md5 $GOT (expected $EXPECT)"
venv/bin/python -m py_compile disk.py && echo "compile   : OK"
echo "cron      : $(crontab -l | grep disk.py | grep -cvE -- "$CENTRAL") disk.py lines (expect $((5 * NDISK)))"
NCENTRAL=$(crontab -l | grep -cE -- "disk\.py.*$CENTRAL" || true)
[ "$NCENTRAL" -gt 0 ] && echo "central   : $NCENTRAL ESI lines kept (create-sheet / mark-offline / daily-report)"
echo "timezone  : $(timedatectl show -p Timezone --value 2>/dev/null)   (must be Asia/Kolkata)"
echo "site      : $(grep '^SITE_NAME=' .env)   $(grep '^MOUNT_POINT=' .env)"
if grep -q '^CAMERA_IPS=.' .env; then
    echo "cameras   : $(grep '^CAMERA_IPS=' .env)"
    venv/bin/python -u disk.py --check-cameras | sed 's/^/            /'
fi
echo "google    : testing now - can take up to 5 minutes, DO NOT press any key..."
for m in "" $EXTRA; do
    MP=""; [ -n "$m" ] && MP="MOUNT_POINT=$m"
    env $MP SHEETS_START_JITTER=0 timeout 330 venv/bin/python -u disk.py --catch-up 2>&1 \
        | grep --line-buffered -E 'updated|FAILED|CATCH|retrying|Another' | sed 's/^/            /'
done
echo "google    : done (no 'updated' line = this slot was already stored, also OK)"
echo
echo ">>> Send these 2 values for the Template tab:"
echo "hostname  : $(hostname)"
echo "ip        : $(hostname -I | awk '{print $1}')"
echo
echo "Now delete this setup file:  rm -f setup.sh"
EOF
} > "$OUT"
chmod 600 "$OUT"
echo "Created $OUT  ($(wc -l < "$OUT") lines) for SITE_NAME=$SITE MOUNT_POINT=$MOUNT"
echo "On the device:  nano setup.sh  -> paste all of $OUT -> Ctrl+O, Enter, Ctrl+X -> bash setup.sh"
