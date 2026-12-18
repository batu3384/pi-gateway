#!/usr/bin/env bash
# Mac: gunluk (varsayilan) veya haftalik backup-pull icin launchd agent kurar
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"
load_env

LABEL="com.pi-gateway.backup-pull"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
BACKUP_SCRIPT="$PROJECT_DIR/scripts/mac/backup-pull.sh"
LOG_DIR="$HOME/Library/Logs/pi-gateway"
SCHEDULE_WEEKDAY="${BACKUP_CRON_WEEKDAY:-}"
SCHEDULE_HOUR="${BACKUP_CRON_HOUR:-3}"
SCHEDULE_MINUTE="${BACKUP_CRON_MINUTE:-15}"

log() { echo "[backup-cron] $*"; }

[[ -x "$BACKUP_SCRIPT" ]] || chmod +x "$BACKUP_SCRIPT"
mkdir -p "$LOG_DIR" "$(dirname "$PLIST")"

weekday_xml=""
schedule_label="Her gun ${SCHEDULE_HOUR}:$(printf '%02d' "$SCHEDULE_MINUTE")"
if [[ -n "$SCHEDULE_WEEKDAY" ]]; then
  weekday_xml="    <key>Weekday</key>
    <integer>${SCHEDULE_WEEKDAY}</integer>
"
  schedule_label="Haftalik (Weekday=${SCHEDULE_WEEKDAY}) ${SCHEDULE_HOUR}:$(printf '%02d' "$SCHEDULE_MINUTE")"
fi

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>${BACKUP_SCRIPT}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>${HOME}</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:${HOME}/.orbstack/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StartCalendarInterval</key>
  <dict>
${weekday_xml}    <key>Hour</key>
    <integer>${SCHEDULE_HOUR}</integer>
    <key>Minute</key>
    <integer>${SCHEDULE_MINUTE}</integer>
  </dict>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/backup-pull.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/backup-pull.err</string>
  <key>RunAtLoad</key>
  <false/>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/${LABEL}" 2>/dev/null || true

log "Kuruldu: ${schedule_label}"
log "Log: ${LOG_DIR}/backup-pull.log"
log "Manuel test: make backup-pull"
