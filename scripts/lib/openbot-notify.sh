#!/usr/bin/env bash
# shellcheck shell=bash
# Pi Gateway → OpenBot Jarvis uyarı köprüsü (workflow/routine webhook).

_OPENBOT_NOTIFY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

_openbot_outbox_py() {
  printf '%s' "${_OPENBOT_NOTIFY_DIR}/notify-outbox.py"
}

openbot_notify_enabled() {
  [[ "${OPENBOT_JARVIS_AUTOMATION:-}" == "true" && -f "$(_openbot_outbox_py)" ]]
}

# HTML → Heimdall kartı. Emoji başlık ve "Ne yapmalı?" Telegram kalıntısı burada biter.
openbot_notify_plaintext() {
  local raw="$1"
  printf '%s' "$raw" | python3 -c '
import re, sys
raw = sys.stdin.read()
raw = re.sub(r"(?i)<br\s*/?>", "\n", raw)
raw = re.sub(r"(?i)</p>", "\n", raw)
raw = re.sub(r"<[^>]+>", "", raw)
raw = (raw.replace("&amp;", "&").replace("&lt;", "<")
       .replace("&gt;", ">").replace("&#39;", "\u0027").replace("&quot;", "\""))
lines = [ln.rstrip() for ln in raw.strip().splitlines()]
while lines and not lines[0].strip():
    lines.pop(0)
if not lines:
    print("Heimdall · durum\nBoş bildirim")
    raise SystemExit(0)
title = re.sub(r"^[^\wÇĞİÖŞÜçğıöşü]+", "", lines[0].strip())
body = "\n".join(lines[1:]).strip().replace("Ne yapmalı?", "Sonraki")
low = title.casefold()
kind = "uyarı"
if any(w in low for w in ("normale", "döndü", "tamamlandı", "güncel", "aktif", "stabil", "düzeldi", "başlatıldı")):
    kind = "durum"
out = f"Heimdall · {kind} (otomatik bildirim)\n{title}"
if body:
    out += "\n\n" + body
print(out)
'
}

# Alerts are queued on the SD card first (durable), then a delivery attempt runs.
# OpenBot being down or the LLM turn failing never loses the alert: the
# pi-gateway-notify-outbox timer retries and coalesces queued alerts.
openbot_notify_send() {
  local text="$1" parse_mode="${2:-}" plain outbox
  outbox="$(_openbot_outbox_py)"
  if [[ "$parse_mode" == "HTML" ]]; then
    plain="$(openbot_notify_plaintext "$text")"
  else
    plain="$text"
  fi
  printf '%s' "$plain" | python3 "$outbox" enqueue --key "${NOTIFY_KEY:-alert}" >/dev/null || return 1
  # Watchdog and high-frequency batch callers enqueue non-blocking; outbox timer delivers.
  if [[ "${OPENBOT_NOTIFY_ASYNC:-0}" == "1" ]]; then
    return 0
  fi
  # Both inventory streams share a 60s unit. Let the existing outbox timer batch them.
  case "${NOTIFY_KEY:-}" in
    network-intel-new|netalert-new-device) return 0 ;;
  esac
  timeout 45 python3 "$outbox" flush >/dev/null 2>&1 || true
  return 0
}
