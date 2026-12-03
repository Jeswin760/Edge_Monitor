cd "$HOME/auto-scripting" 2>/dev/null || { echo "NO ~/auto-scripting FOLDER"; exit 1; }
echo "===== $(hostname)  $(hostname -I | awk '{print $1}')"
echo "md5      : $(md5sum disk.py | cut -c1-32)   (compare with md5sum disk.py on the deploy machine)"
echo "lines    : $(wc -l < disk.py)"
echo "timezone : $(timedatectl show -p Timezone --value)   synced: $(timedatectl show -p NTPSynchronized --value)   now: $(date '+%d-%m %H:%M')"
echo "uptime   : up since $(uptime -s)"
echo "site/mnt : $(grep -E '^(SITE_NAME|MOUNT_POINT)=' .env | tr '\n' ' ')"
echo "cron     :"; crontab -l 2>/dev/null | grep disk.py || echo "   NO disk.py CRON LINES"
for u in disk-monitor.service disk-monitor.timer; do echo "systemd  : $u $(systemctl is-enabled $u 2>/dev/null)"; done
echo "internet : $(curl -s -o /dev/null -m 10 -w '%{http_code}' https://sheets.googleapis.com/ || echo FAIL)"
LOG=$(ls -t cron.log monitor.log 2>/dev/null | head -1)
echo "----- last runs in ${LOG:-NO LOG FILE}"
[ -n "$LOG" ] && grep -E "SLOT|updated|FAILED|Error|error|429|not found|Traceback|Email" "$LOG" | tail -15
