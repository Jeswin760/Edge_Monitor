#!/usr/bin/env bash
# ---------------------------------------------------------------------
# Deploy disk.py to every portal/edge device of ONE site over SSH.
#
# Run it on any device of that site (same LAN), from ~/auto-scripting,
# which must already contain the new disk.py, token.json,
# oauth_client.json and .env (SMTP/EMAIL settings).
#
#   ./deploy_site.sh devices_krishnagiri.txt            # deploy
#   ./deploy_site.sh devices_krishnagiri.txt --check    # only check
#
# Device list, one line per device (or per disk), columns separated by
# spaces; '#' starts a comment:
#
#   user@ip            SITE_NAME            MOUNT_POINT          [MONITOR_FOLDER]
#   royal@192.168.1.2  Portal-krishnagiri   /home/royal/HDD      /home/royal/HDD
#   royal@192.168.1.2  Portal-krishnagiri   /home/royal/HDD_New
#   vidatt@192.168.1.18 krishnagiri         /
#
# The same user@ip twice = a portal with two disks: the first line goes into
# .env, the next ones get extra cron lines with MOUNT_POINT=... .
#
# On each device it: copies the files, sets SITE_NAME / MOUNT_POINT /
# MONITOR_FOLDER (+ SPREADSHEET_ID from this machine) in .env, creates the
# venv if missing, replaces the disk.py cron lines with the 3 slot lines,
# then verifies md5 + a read-only Google Sheets check.
# Other cron lines and other files on the device are not touched.
# ---------------------------------------------------------------------
set -u

LIST=${1:?Usage: ./deploy_site.sh devices.txt [--check]}
MODE=${2:-deploy}
SRC=$(cd "$(dirname "$0")" && pwd)
MD5=$(md5sum "$SRC/disk.py" | cut -c1-32)
SHEET_ID=$(grep -m1 '^SPREADSHEET_ID=' "$SRC/.env" 2>/dev/null | cut -d= -f2-)
SSH_OPTS=(-o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new
          -o ControlMaster=auto -o "ControlPath=/tmp/deploy-%r@%h:%p"
          -o ControlPersist=120)

for f in disk.py token.json oauth_client.json .env; do
    [ -f "$SRC/$f" ] || { echo "Missing $SRC/$f"; exit 1; }
done

# ---- read the list: first line of a host = main disk, others = extra disks
declare -A SITE MOUNT FOLDER EXTRA
HOSTS=()
while read -r host site mount folder _; do
    [[ -z "${host:-}" || "$host" == \#* ]] && continue
    if [[ -z "${SITE[$host]:-}" ]]; then
        HOSTS+=("$host")
        SITE[$host]=$site; MOUNT[$host]=$mount; FOLDER[$host]=${folder:-}
    else
        EXTRA[$host]="${EXTRA[$host]:-} $mount"
    fi
done < "$LIST"

echo "disk.py md5: $MD5   devices: ${#HOSTS[@]}   mode: $MODE"
echo "============================================================"
RESULTS=()

MY_IPS=" $(hostname -I 2>/dev/null) "

for host in "${HOSTS[@]}"; do
    echo
    echo ">>> $host  (${SITE[$host]}  ${MOUNT[$host]}${EXTRA[$host]:-})"

    # Never deploy onto this machine itself (copying a file onto itself
    # can empty it). Set this machine up by hand.
    if [[ "$MY_IPS" == *" ${host#*@} "* ]]; then
        echo "SKIP: this is the machine running deploy_site.sh"
        RESULTS+=("SKIP  $host  (this machine)")
        continue
    fi

    if [[ "$MODE" != "--check" ]]; then
        ssh "${SSH_OPTS[@]}" "$host" 'mkdir -p ~/auto-scripting' \
          && scp -q "${SSH_OPTS[@]}" "$SRC/disk.py" "$SRC/token.json" \
                 "$SRC/oauth_client.json" "$host:auto-scripting/" \
          || { RESULTS+=("FAIL  $host  (cannot connect/copy)"); continue; }

        ssh "${SSH_OPTS[@]}" "$host" "test -f ~/auto-scripting/.env" \
          || scp -q "${SSH_OPTS[@]}" "$SRC/.env" "$host:auto-scripting/.env"
    fi

    # ssh joins arguments into one string, so quote each one (keeps empties).
    ARGS=$(printf '%q ' "$MODE" "$MD5" "${SITE[$host]}" "${MOUNT[$host]}" \
           "${FOLDER[$host]}" "$SHEET_ID" "${EXTRA[$host]:-}")
    ssh "${SSH_OPTS[@]}" "$host" "bash -s -- $ARGS" <<'REMOTE'
MODE=$1 MD5=$2 SITE=$3 MOUNT=$4 FOLDER=$5 SHEET_ID=$6 EXTRA=$7
DIR="$HOME/auto-scripting"
cd "$DIR" || { echo "RESULT FAIL no $DIR"; exit 1; }

set_key() {   # set KEY=VALUE in .env (replace or add)
    [ -z "$2" ] && return
    if grep -q "^$1=" .env; then
        sed -i "s|^$1=.*|$1=$2|" .env
    else
        echo "$1=$2" >> .env
    fi
}

if [ "$MODE" != "--check" ]; then
    chmod 600 .env token.json
    set_key SITE_NAME "$SITE"
    set_key MOUNT_POINT "$MOUNT"
    set_key MONITOR_FOLDER "$FOLDER"
    set_key SPREADSHEET_ID "$SHEET_ID"

    if [ ! -x venv/bin/python ]; then
        echo "Creating venv..."
        python3 -m venv venv && venv/bin/pip install -q gspread python-dotenv \
            google-auth google-auth-oauthlib requests \
            || { echo "RESULT FAIL venv/pip install"; exit 1; }
    fi

    PY="$DIR/venv/bin/python"
    CURRENT_CRON=$(crontab -l 2>/dev/null)   # read fully before rewriting
    {
        printf '%s\n' "$CURRENT_CRON" | grep -v 'disk.py --slot' \
            | grep -v 'disk.py --catch-up' \
            | grep -v '# disk-monitor' | grep -v '^$'
        echo "# disk-monitor (managed by deploy_site.sh)"
        for m in "" $EXTRA; do
            env=""; [ -n "$m" ] && env="MOUNT_POINT=$m "
            echo "0 9   * * * cd $DIR && ${env}$PY -u disk.py --slot 09:00 >> cron.log 2>&1"
            echo "25 12 * * * cd $DIR && ${env}$PY -u disk.py --slot 12:25 >> cron.log 2>&1"
            echo "0 17  * * * cd $DIR && ${env}$PY -u disk.py --slot 17:00 >> cron.log 2>&1"
            # store a missed slot when the device comes back (off / no network)
            echo "10,40 9-23 * * * cd $DIR && ${env}$PY -u disk.py --catch-up >> cron.log 2>&1"
            echo "@reboot sleep 180 && cd $DIR && ${env}$PY -u disk.py --catch-up >> cron.log 2>&1"
        done
    } | crontab -
fi

PY="$DIR/venv/bin/python"
GOT=$(md5sum disk.py | cut -c1-32)
SLOTS=$(crontab -l 2>/dev/null | grep -c 'disk.py --slot')
CATCH=$(crontab -l 2>/dev/null | grep -c 'disk.py --catch-up')
echo "md5   : $GOT"
echo "site  : $(grep '^SITE_NAME=' .env | cut -d= -f2-)   mount: $(grep '^MOUNT_POINT=' .env | cut -d= -f2-)"
echo "cron  : $SLOTS slot line(s), $CATCH catch-up line(s)"
systemctl is-enabled disk-monitor.timer >/dev/null 2>&1 \
    && echo "WARN  : disk-monitor.timer is enabled -> sudo systemctl disable --now disk-monitor.timer"

[ "$GOT" = "$MD5" ] || { echo "RESULT FAIL md5 mismatch"; exit 1; }
"$PY" -m py_compile disk.py || { echo "RESULT FAIL compile"; exit 1; }
timeout 120 "$PY" disk.py --create-sheet 2>&1 | tail -1
[ "${PIPESTATUS[0]}" = 0 ] || { echo "RESULT FAIL Google Sheets check"; exit 1; }
echo "RESULT OK"
REMOTE
    if [ $? -eq 0 ]; then RESULTS+=("OK    $host  ${SITE[$host]}")
    else RESULTS+=("FAIL  $host  ${SITE[$host]}"); fi
done

echo
echo "============================== SUMMARY"
printf '%s\n' "${RESULTS[@]}"
