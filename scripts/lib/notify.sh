#!/usr/bin/env bash
# shellcheck shell=bash
# Bildirim yardımcıları. NOTIFY_BACKEND=openbot → openbot-notify.sh → notify-outbox.py

# Kalıcı — /run reboot'ta silinir, recover bildirimi kaybolurdu.
NOTIFY_STATE_DIR="${NOTIFY_STATE_DIR:-/var/lib/pi-gateway/notify}"
NOTIFY_LAST_ALIVE_FILE="${NOTIFY_LAST_ALIVE_FILE:-/var/lib/pi-gateway/last-alive}"
NOTIFY_COOLDOWN_SEC="${NOTIFY_COOLDOWN_SEC:-300}"
NOTIFY_REPEAT_SEC="${NOTIFY_REPEAT_SEC:-21600}"
NOTIFY_SLO_REPEAT_SEC="${NOTIFY_SLO_REPEAT_SEC:-86400}"
NOTIFY_DISK_REPEAT_SEC="${NOTIFY_DISK_REPEAT_SEC:-86400}"
# Gürültülü kanallar: ilk fail hemen gitmez, bu kadar süre kalırsa gider
NOTIFY_FAIL_DEBOUNCE_SEC="${NOTIFY_FAIL_DEBOUNCE_SEC:-900}"
# Saatlik tavan (kritik kanallar hariç). 0 = kapalı
NOTIFY_GLOBAL_MAX_HOUR="${NOTIFY_GLOBAL_MAX_HOUR:-6}"
# Boot notify: last-alive'dan bu kadar kısaysa atla (timer yarışı)
NOTIFY_BOOT_MIN_DOWN_SEC="${NOTIFY_BOOT_MIN_DOWN_SEC:-90}"

LAN_DOMAIN="${LAN_DOMAIN:-home}"

_NOTIFY_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

_openbot_notify_lib() {
  local lib
  lib="${_NOTIFY_LIB_DIR}/openbot-notify.sh"
  [[ -r "$lib" ]] || return 1
  # shellcheck source=openbot-notify.sh
  source "$lib"
}

notify_backend() {
  printf '%s' "${NOTIFY_BACKEND:-openbot}"
}

notify_openbot_wanted() {
  case "$(notify_backend)" in
    openbot|both) return 0 ;;
    *) return 1 ;;
  esac
}

notify_enabled() {
  notify_openbot_wanted && _openbot_notify_lib && openbot_notify_enabled
}

panel_url() {
  local host="$1"
  local proto="${PANEL_PROTOCOL:-}"
  if [[ -z "$proto" ]]; then
    if [[ "${ENABLE_TLS:-true}" == "true" ]]; then
      proto=https
    else
      proto=http
    fi
  fi
  printf '%s://%s.%s' "$proto" "$host" "${LAN_DOMAIN}"
}

# Telegram bildirimlerinde panel linki (TS IP :PORT öncelikli)
notify_panel_url() {
  local panel_id="$1"
  local self_dir remote_dir panels_py url=""
  self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  remote_dir="${REMOTE_DIR:-${HOME}/pi-gateway}"
  if [[ "${EUID}" -eq 0 ]]; then
    panels_py="${self_dir}/panel-links.py"
  else
    panels_py="${remote_dir}/scripts/lib/panel-links.py"
    [[ -f "$panels_py" ]] || panels_py="${self_dir}/panel-links.py"
  fi
  if [[ -f "$panels_py" ]]; then
    url="$(PANEL_PROTOCOL="${PANEL_PROTOCOL:-}" ENABLE_TLS="${ENABLE_TLS:-}" \
      PI_STATIC_IP="${PI_STATIC_IP:-}" LAN_DOMAIN="${LAN_DOMAIN:-home}" \
      TS_PANEL_DIRECT_PORTS="${TS_PANEL_DIRECT_PORTS:-false}" \
      NETALERTX_PORT="${NETALERTX_PORT:-20211}" \
      python3 "$panels_py" panel_url "$panel_id" 2>/dev/null || true)"
  fi
  if [[ -n "$url" ]]; then
    printf '%s' "$url"
  else
    panel_url "$panel_id"
  fi
}

notify_owner() {
  local owner="${NOTIFY_OWNER:-${PI_USER:-}}"
  if [[ -z "$owner" || "$owner" == "root" ]]; then
    if [[ -n "${REMOTE_DIR:-}" && -d "${REMOTE_DIR}" ]]; then
      owner="$(stat -c '%U' "${REMOTE_DIR}" 2>/dev/null || true)"
    fi
  fi
  if [[ -z "$owner" || "$owner" == "root" ]]; then
    if [[ -d "${NOTIFY_STATE_DIR}" ]]; then
      owner="$(stat -c '%U' "${NOTIFY_STATE_DIR}" 2>/dev/null || true)"
    fi
  fi
  if [[ -z "$owner" || "$owner" == "root" ]]; then
    owner="pi"
  fi
  printf '%s' "$owner"
}

notify_ensure_dir() {
  local owner
  # Called by every notify helper; the directories only need creating once per process.
  [[ "${_NOTIFY_DIR_READY:-}" == "$NOTIFY_STATE_DIR" ]] && return 0
  owner="$(notify_owner)"
  if [[ "${EUID}" -eq 0 ]]; then
    install -d -m 0775 -o "$owner" -g "$owner" "$NOTIFY_STATE_DIR" 2>/dev/null \
      || mkdir -p "$NOTIFY_STATE_DIR"
    install -d -m 0775 -o "$owner" -g "$owner" "${NOTIFY_LAST_ALIVE_FILE%/*}" 2>/dev/null \
      || mkdir -p "${NOTIFY_LAST_ALIVE_FILE%/*}"
  else
    mkdir -p "$NOTIFY_STATE_DIR" 2>/dev/null || true
    mkdir -p "${NOTIFY_LAST_ALIVE_FILE%/*}" 2>/dev/null || true
  fi
  _NOTIFY_DIR_READY="${NOTIFY_STATE_DIR}"
}

# root (recover-ro/hotplug) yazdigi state dosyasi batu health'i kilitlemesin
notify_own() {
  [[ "${EUID}" -eq 0 ]] || return 0
  local owner
  owner="$(notify_owner)"
  chown -h "$owner:$owner" "$@" 2>/dev/null || true
}
# notify_write <dosya> <icerik> — symlink takip etmeden atomik yaz
notify_write() {
  local dst="$1" val="$2" tmp
  [[ ! -L "$dst" ]] || return 1
  tmp="$(mktemp "${dst}.tmp.XXXXXX" 2>/dev/null)" || return 1
  printf '%s\n' "$val" > "$tmp" 2>/dev/null || { rm -f "$tmp"; return 1; }
  notify_own "$tmp"
  chmod 664 "$tmp" 2>/dev/null || true
  mv -f "$tmp" "$dst" 2>/dev/null || { rm -f "$tmp"; return 1; }
}

notify_send_lock_acquire() {
  notify_ensure_dir
  command -v flock >/dev/null 2>&1 || return 0
  exec {NOTIFY_LOCK_FD}>"${NOTIFY_STATE_DIR}/send.lock" || {
    unset NOTIFY_LOCK_FD
    return 0
  }
  notify_own "${NOTIFY_STATE_DIR}/send.lock"
  flock -w 20 -x "$NOTIFY_LOCK_FD" || {
    exec {NOTIFY_LOCK_FD}>&-
    unset NOTIFY_LOCK_FD
    return 1
  }
}

notify_send_lock_release() {
  local fd="${NOTIFY_LOCK_FD:-}"
  [[ -n "$fd" ]] || return 0
  flock -u "$fd" 2>/dev/null || true
  exec {NOTIFY_LOCK_FD}>&-
  unset NOTIFY_LOCK_FD
}

# Health timer her tick — reboot downtime hesabı için.
notify_touch_alive() {
  local now
  notify_ensure_dir
  now="$(date +%s)"
  notify_write "$NOTIFY_LAST_ALIVE_FILE" "$now" || true
}

# Telegram sesi (kullanıcıya):
#   Başlık: emoji + Net/Profesyonel Türkçe Başlık (Pi Gateway spam yok)
#   Gövde: ne oldu (insan dili). Eng/ops jargon yok (inbox, stack, SLA, P2…).
#   Detay: teknik durum / servis tablosu (HTML bullets). Aksiyon: ne yapmalı.
notify_boot_up() {
  local host="$1"
  local down_sec="${2:-0}"
  local mins body detail gateway
  gateway="$(panel_url gateway)"
  mins=$(( (down_sec + 59) / 60 ))
  if (( down_sec <= 0 )); then
    detail="Sunucu yeniden başlatıldı; DNS ve çekirdek servisler devrede."
  else
    detail="Son sağlık kaydıyla açılış bildirimi arasında yaklaşık ${mins} dk var (${down_sec}s). Bu, ölçülen kesinti süresi değildir. Servisler devrede."
  fi
  body="$(notify_html_alert "$detail" "" "Durum: $(notify_escape_html "$gateway")")"
  notify_ensure_dir
  # Her boot ayrı olay: önceki state fail gibi (ok→ok susturulmasın).
  notify_write "${NOTIFY_STATE_DIR}/boot-lifecycle.state" fail || true
  notify_send_with_transition "boot-lifecycle" "ok" "✅ Sistem Başlatıldı" "$body" "HTML"
}

notify_repeat_sec_for() {
  local key="$1"
  case "$key" in
    health-slo-backup) printf '%s' "$NOTIFY_SLO_REPEAT_SEC" ;;
    ssd-usb-flap) printf '%s' "${NOTIFY_USB_FLAP_REPEAT_SEC:-21600}" ;;
    health-optional|health-latency|monitoring-stack|health-slo-ops) printf '%s' "${NOTIFY_NOISE_REPEAT_SEC:-21600}" ;;
    container-restart-*) printf '%s' "${CONTAINER_RESTART_REPEAT_SEC:-21600}" ;;
    watchdog-*) printf '%s' "${NOTIFY_NOISE_REPEAT_SEC:-21600}" ;;
    disk-*|memory-low|ssd-smart) printf '%s' "$NOTIFY_DISK_REPEAT_SEC" ;;
    adguard-filters) printf '%s' "$NOTIFY_SLO_REPEAT_SEC" ;;
    restic-ok) printf '%s' "${NOTIFY_BACKUP_OK_COOLDOWN_SEC:-86400}" ;;
    ibb-hki) printf '%s' "${NOTIFY_IBB_REPEAT_SEC:-21600}" ;;
    netalert-new-device|network-intel-new) printf '%s' "${NOTIFY_NEW_DEVICE_REPEAT_SEC:-60}" ;;
    *) printf '%s' "$NOTIFY_REPEAT_SEC" ;;
  esac
}

notify_is_noisy_key() {
  local key="$1"
  case "$key" in
    health-optional|health-latency|monitoring-stack|health-slo-ops|disk-*|memory-low|ssd-usb-flap|ibb-hki|adguard-filters)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

notify_is_critical_key() {
  local key="$1"
  case "$key" in
    health-dns|ssd-degraded|health-systemd|boot-lifecycle)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

notify_global_allow() {
  local key="$1"
  local cap="$NOTIFY_GLOBAL_MAX_HOUR"
  local logf now cutoff n
  [[ "$cap" =~ ^[0-9]+$ ]] || return 0
  if (( cap == 0 )); then
    return 0
  fi
  notify_is_critical_key "$key" && return 0
  notify_ensure_dir
  logf="${NOTIFY_STATE_DIR}/global-sent.log"
  now="$(date +%s)"
  cutoff=$((now - 3600))
  if [[ -f "$logf" ]]; then
    n="$(awk -v c="$cutoff" '$1+0 >= c {n++} END {print n+0}' "$logf")"
  else
    n=0
  fi
  if (( n < cap )); then
    return 0
  fi
  return 1
}

notify_global_commit() {
  local now logf kept updated
  notify_ensure_dir
  logf="${NOTIFY_STATE_DIR}/global-sent.log"
  now="$(date +%s)"
  kept=""
  if [[ -f "$logf" ]]; then
    kept="$(awk -v c="$((now - 3600))" '$1+0 >= c' "$logf" 2>/dev/null || true)"
  fi
  if [[ -n "$kept" ]]; then
    updated="${kept}"$'\n'"${now}"
  else
    updated="${now}"
  fi
  notify_write "$logf" "$updated" || true
}

notify_rate_ok() {
  local key="$1"
  local cooldown="${2:-$NOTIFY_COOLDOWN_SEC}"
  local now last
  notify_ensure_dir
  now="$(date +%s)"
  last="$(cat "${NOTIFY_STATE_DIR}/${key}" 2>/dev/null || echo 0)"
  # A corrupt state file must not suppress alerts or reach bash arithmetic.
  [[ "$last" =~ ^[0-9]+$ ]] || last=0
  if (( now - last < cooldown )); then
    return 1
  fi
  return 0
}

notify_rate_commit() {
  local key="$1"
  notify_ensure_dir
  notify_write "${NOTIFY_STATE_DIR}/${key}" "$(date +%s)" || true
}

notify_transition_peek() {
  local key="$1"
  local new_state="$2"
  local state_file stamp_file pending_file prev now last repeat debounce pending
  notify_ensure_dir
  state_file="${NOTIFY_STATE_DIR}/${key}.state"
  stamp_file="${NOTIFY_STATE_DIR}/${key}"
  pending_file="${NOTIFY_STATE_DIR}/${key}.pending"
  prev="$(cat "$state_file" 2>/dev/null || echo ok)"
  now="$(date +%s)"
  repeat="$(notify_repeat_sec_for "$key")"
  debounce="${NOTIFY_FAIL_DEBOUNCE_SEC:-0}"

  if [[ "$new_state" == "ok" ]]; then
    rm -f "$pending_file"
    # prev=fail = fail gonderildi; recover mesaji sart (asili kirmizi kart olmasin)
    [[ "$prev" != "ok" ]] || return 1
    return 0
  fi

  if notify_is_noisy_key "$key" && [[ "$prev" != "fail" ]] \
    && [[ "$debounce" =~ ^[0-9]+$ ]] && (( debounce > 0 )); then
    pending="$(cat "$pending_file" 2>/dev/null || echo 0)"
    if [[ ! "$pending" =~ ^[0-9]+$ ]] || (( pending == 0 )); then
      notify_write "$pending_file" "$now" || true
      return 1
    fi
    if (( now - pending < debounce )); then
      return 1
    fi
  fi

  if [[ "$prev" != "fail" ]]; then
    return 0
  fi
  last="$(cat "$stamp_file" 2>/dev/null || echo 0)"
  (( now - last >= repeat )) && return 0
  return 1
}

notify_transition_commit() {
  local key="$1"
  local new_state="$2"
  local state_file stamp_file now
  notify_ensure_dir
  state_file="${NOTIFY_STATE_DIR}/${key}.state"
  stamp_file="${NOTIFY_STATE_DIR}/${key}"
  now="$(date +%s)"
  notify_write "$state_file" "$new_state" || true
  notify_write "$stamp_file" "$now" || true
}

notify_state_clear() {
  local key="$1"
  notify_ensure_dir
  rm -f "${NOTIFY_STATE_DIR}/${key}.pending" 2>/dev/null || true
  notify_write "${NOTIFY_STATE_DIR}/${key}.state" "ok" || true
}

notify_send_with_transition() {
  local key="$1"
  local new_state="$2"
  local title="$3"
  local body="${4:-}"
  local parse_mode="${5:-}"
  local peek_rc=0

  notify_enabled || return 0
  notify_send_lock_acquire || return 1
  notify_transition_peek "$key" "$new_state" || peek_rc=$?
  if (( peek_rc == 1 )); then
    notify_send_lock_release
    return 0
  fi
  # A previously announced failure needs exactly one closure, even at quota.
  if [[ "$new_state" != ok ]] && ! notify_global_allow "$key"; then
    notify_send_lock_release
    return 1
  fi

  local text
  local title_fmt="$title"
  if [[ "$parse_mode" == "HTML" ]]; then
    title_fmt="$(notify_escape_html "$title")"
  fi
  if [[ -n "$body" ]]; then
    text="$(printf '<b>%s</b>\n\n%s' "$title_fmt" "$body")"
  else
    text="$(printf '<b>%s</b>' "$title_fmt")"
  fi
  local rc=0
  if NOTIFY_KEY="$key" notify_send_message "$text" "$parse_mode"; then
    notify_transition_commit "$key" "$new_state"
    rm -f "${NOTIFY_STATE_DIR}/${key}.pending"
    if [[ "$new_state" != ok ]]; then notify_global_commit; fi
  else
    rc=1
  fi
  notify_send_lock_release
  return "$rc"
}

notify_escape_html() {
  # ponytail: bash 3.2 (macOS /bin/bash) treats & in ${//} replacement as backref
  printf '%s' "$1" | sed \
    -e 's/&/\&amp;/g' \
    -e 's/</\&lt;/g' \
    -e 's/>/\&gt;/g' \
    -e "s/'/\&#39;/g"
}

notify_send_message() {
  local text="$1"
  local parse_mode="${2:-}"
  notify_openbot_wanted || return 1
  _openbot_notify_lib || return 1
  openbot_notify_enabled || return 1
  openbot_notify_send "$text" "$parse_mode"
}

notify_message() {
  local title="$1"
  local body="${2:-}"
  local key="${3:-alert}"
  local parse_mode="${4:-}"
  local cooldown
  cooldown="$(notify_repeat_sec_for "$key")"
  if [[ -n "${NOTIFY_COOLDOWN_SEC_OVERRIDE:-}" ]]; then
    cooldown="${NOTIFY_COOLDOWN_SEC_OVERRIDE}"
  elif [[ "${NOTIFY_COOLDOWN_SEC:-300}" == "0" ]]; then
    cooldown=0
  fi

  if ! notify_enabled; then
    [[ "${NOTIFY_STRICT_RETURN:-0}" != "1" ]] || return 2
    return 0
  fi
  notify_send_lock_acquire || { [[ "${NOTIFY_STRICT_RETURN:-0}" == "1" ]] && return 2; return 0; }
  if ! notify_rate_ok "$key" "$cooldown"; then
    notify_send_lock_release
    [[ "${NOTIFY_STRICT_RETURN:-0}" == "1" ]] && return 2
    return 0
  fi
  if ! notify_global_allow "$key"; then
    notify_send_lock_release
    [[ "${NOTIFY_STRICT_RETURN:-0}" == "1" ]] && return 2
    return 0
  fi

  local text
  local title_fmt="$title"
  if [[ "$parse_mode" == "HTML" ]]; then
    title_fmt="$(notify_escape_html "$title")"
  fi
  if [[ -n "$body" ]]; then
    text="$(printf '<b>%s</b>\n\n%s' "$title_fmt" "$body")"
  else
    text="$(printf '<b>%s</b>' "$title_fmt")"
  fi
  local rc=0
  if NOTIFY_KEY="$key" notify_send_message "$text" "$parse_mode"; then
    notify_rate_commit "$key"
    notify_global_commit
  else
    rc=1
  fi
  notify_send_lock_release
  return "$rc"
}

# HTML: güvenilir raw fragment → (aksiyon) → (dipnot)
notify_html_alert_raw() {
  local detail="${1:-}"
  local action="${2:-}"
  local footnote="${3:-}"
  local lines=""
  if [[ -n "$detail" ]]; then
    lines="$detail"
  fi
  if [[ -n "$action" ]]; then
    if [[ -n "$lines" ]]; then
      lines="$(printf '%s\n\n<b>Ne yapmalı?</b>\n%s' "$lines" "$action")"
    else
      lines="$(printf '<b>Ne yapmalı?</b>\n%s' "$action")"
    fi
  fi
  if [[ -n "$footnote" ]]; then
    if [[ -n "$lines" ]]; then
      lines="$(printf '%s\n\n<i>%s</i>' "$lines" "$footnote")"
    else
      lines="$(printf '<i>%s</i>' "$footnote")"
    fi
  fi
  printf '%s' "$lines"
}

notify_html_alert() {
  local detail="${1:-}"
  local action="${2:-}"
  local footnote="${3:-}"
  notify_html_alert_raw "$(notify_escape_html "$detail")" "$action" "$footnote"
}

notify_dns_fail() {
  local host="$1"
  local details="$2"
  local gateway body esc_gw
  gateway="$(panel_url gateway)"
  esc_gw="$(notify_escape_html "$gateway")"
  body="$(notify_html_alert \
    "$details" \
    "• Pi güç ve ağ bağlantısını kontrol edin
• Geçici çözüm: router DNS'ini modemin otomatik (ISP) DNS'ine al — WAN'a doğrudan :53 (8.8.8.8) modemde engelli" \
    "Durum: ${esc_gw}")"
  notify_send_with_transition "health-dns" "fail" "⚠️ Ev DNS Kesintisi" "$body" "HTML"
}

notify_dns_recovered() {
  local host="$1"
  local gateway body esc_gw
  gateway="$(panel_url gateway)"
  esc_gw="$(notify_escape_html "$gateway")"
  body="$(notify_html_alert \
    "Çekirdek DNS kontrolleri yeniden geçiyor; AdGuard ve Unbound yanıt veriyor." \
    "" \
    "Durum: ${esc_gw}")"
  notify_send_with_transition "health-dns" "ok" "✅ Ev DNS Normale Döndü" "$body" "HTML"
}

notify_optional_warn() {
  local host="$1"
  local details="$2"
  local body
  body="$(notify_html_alert \
    "$details" \
    "• İkincil servis loglarını inceleyin (DNS etkilenmez).")"
  notify_send_with_transition "health-optional" "fail" "📋 İkincil Servis Uyarısı" "$body" "HTML"
}

notify_optional_recovered() {
  notify_send_with_transition \
    "health-optional" "ok" "✅ İkincil Servisler Normal" \
    "Önceki ikincil servis uyarısı sona erdi; kontroller tekrar geçiyor." "HTML"
}

notify_monitoring_stack_warn() {
  local host="$1"
  local details="$2"
  local body
  body="$(notify_html_alert \
    "$details" \
    "• DNS etkilenmez; izleme/Grafana metrikleri eksik olabilir.
• Pi: <code>docker logs victoriametrics --tail 30</code>
• Yeniden başlatma: <code>restart-monitoring-stack.sh</code>")"
  notify_send_with_transition "monitoring-stack" "fail" "⚠️ İzleme Yığını Sorunu" "$body" "HTML"
}

notify_monitoring_stack_ok() {
  notify_send_with_transition \
    "monitoring-stack" "ok" "✅ İzleme Yığını Normale Döndü" \
    "VictoriaMetrics, Grafana ve node-exporter yeniden çalışıyor." "HTML"
}

notify_container_restart_warn() {
  local name="$1"
  local recent="$2"
  local status="$3"
  local lifetime="${4:-}"
  local hints window_min esc_name
  esc_name="$(notify_escape_html "$name")"
  window_min="${CONTAINER_RESTART_WINDOW_SEC:-900}"
  window_min=$((window_min / 60))
  case "$name" in
    victoriametrics)
      hints="• Pi: <code>docker logs victoriametrics --tail 40</code>
• İzleme: <code>restart-monitoring-stack.sh</code>"
      ;;
    adguard|unbound)
      hints="• Pi: <code>docker logs ${esc_name} --tail 40</code>
• DNS: <code>health-check.sh</code>"
      ;;
    crowdsec)
      hints="• Pi: <code>docker logs crowdsec --tail 40</code>
• Bozuk hub index: <code>REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/setup-crowdsec.sh --reset</code>"
      ;;
    *)
      hints="• Pi: <code>docker logs ${esc_name} --tail 40</code>"
      ;;
  esac
  local body
  body="$(notify_html_alert \
    "Konteyner: ${name}
Son ${window_min} dk restart: ${recent}
Toplam Docker restart: ${lifetime:-bilinmiyor}
Durum: ${status}" \
    "$hints")"
  notify_send_with_transition "container-restart-${name}" "fail" "⚠️ Konteyner Restart Döngüsü" "$body" "HTML"
}

notify_container_restart_ok() {
  local name="$1"
  notify_send_with_transition \
    "container-restart-${name}" "ok" "✅ Konteyner Normale Döndü" \
    "$(notify_html_alert "${name} yeniden stabil çalışıyor.")" "HTML"
}

notify_crowdsec_diary() {
  local body="$1"
  notify_message "🛡️ Gece Saldırı Defteri" "$(notify_escape_html "$body")" "crowdsec-diary" "HTML"
}

notify_backup_ok() {
  local stamp="$1"
  local body
  body="$(notify_html_alert "Son başarılı yedek zaman damgası: ${stamp}.")"
  notify_state_clear "restic-fail" 2>/dev/null || true
  notify_message "✅ Yedekleme Tamamlandı" "$body" "restic-ok" "HTML"
}

notify_backup_fail() {
  local details="${1:-}"
  if [[ -n "${2:-}" ]]; then
    details="${1} — ${2}"
  fi
  local body
  body="$(notify_html_alert \
    "$details" \
    "• Veri diski (SSD) takılı ve bağlı mı?
• <code>ENABLE_RESTIC=true</code> ayarı açık mı?
• Pi: <code>journalctl -u pi-gateway-backup -n 30</code>")"
  notify_send_with_transition "restic-fail" "fail" "⚠️ Yedekleme Başarısız" "$body" "HTML"
}

notify_adguard_filter_fail() {
  local host="$1"
  local details="${2:-AdGuard filtre güncellemesi başarısız.}"
  local body
  body="$(notify_html_alert \
    "$details" \
    "• Mevcut filtre kuralları korunuyor; internet ve DNS etkilenmez.
• Pi: <code>journalctl -u pi-gateway-adguard-filters.service -n 30</code>")"
  notify_send_with_transition "adguard-filters" "fail" "📋 DNS Filtre Güncelleme Uyarısı" "$body" "HTML"
}

notify_adguard_filter_ok() {
  notify_send_with_transition \
    "adguard-filters" "ok" "✅ DNS Filtreleri Güncellendi" \
    "Önceki filtre güncelleme uyarısı giderildi." "HTML"
}

notify_health_systemd_fail() {
  local host="$1"
  local details="${2:-}"
  local human action body

  if [[ -z "$details" ]]; then
    details="$(
      journalctl -t pi-gateway-health -n 30 --no-pager 2>/dev/null \
        | grep -E ' FAIL ' \
        | tail -5 \
        | sed -E 's/^[^ ]+ [^ ]+ [^ ]+ //; s/^pi-gateway-health\[[0-9]+\]: FAIL //' \
        | tr '\n' '; ' \
        | sed 's/; $//' || true
    )"
  fi

  human="${details//failures=/Sorunlar: }"
  human="${human//exit_code=1/Kontrol başarısız}"
  human="${human//; /$'\n'• }"
  [[ "$human" == •* ]] || human="• ${human}"

  action="• Pi: <code>journalctl -t pi-gateway-health -n 30</code>
• Durmuş kaplar: <code>docker ps --filter status=exited</code>"
  body="$(notify_html_alert "$human" "$action")"
  # DNS cekirdegi ayri anahtar: health-systemd zaten "fail" (kucuk sorun) iken
  # adguard/unbound cokmesi 6 saat susturulmasin. Sadece DNS arizasi varsa cift mesaj atma.
  if notify_details_dns_core_fail "$details"; then
    notify_dns_fail "$host" "$human"
    if [[ "$details" =~ container\ caddy\ down|gateway-http|docker-unresponsive|stack-recover-failed ]]; then
      notify_send_with_transition "health-systemd" "fail" "⚠️ Sistem Sağlık Uyarısı" "$body" "HTML"
    fi
  else
    notify_send_with_transition "health-systemd" "fail" "⚠️ Sistem Sağlık Uyarısı" "$body" "HTML"
  fi
}

notify_details_dns_core_fail() {
  # health-check note_fail dizeleri: "container adguard down", "adguard-dns-block", "unbound:5335"
  [[ "${1:-}" =~ container\ (adguard|unbound)\ down|adguard-dns-block|unbound:[0-9]+ ]]
}

notify_health_systemd_ok() {
  local st
  notify_ensure_dir
  st="$(cat "${NOTIFY_STATE_DIR}/health-dns.state" 2>/dev/null || echo ok)"
  [[ "$st" == "fail" ]] && notify_dns_recovered "${HOSTNAME:-pi}"
  notify_send_with_transition \
    "health-systemd" "ok" "✅ Sistem Sağlık Kontrolü Düzeldi" \
    "Önceki çekirdek sağlık uyarısı sona erdi." "HTML"
}

notify_slo_backup() {
  local host="$1"
  local details="$2"
  local body
  body="$(notify_html_alert \
    "Beklenen yedekleme veya geri yükleme aralığı aşıldı; ev DNS etkilenmez. Detay: ${details}" \
    "• Mac: <code>make backup-pull</code>
• Deneme: <code>make backup-restore-drill</code>")"
  notify_send_with_transition "health-slo-backup" "fail" "📋 Uzak Yedek Gecikti" "$body" "HTML"
}

notify_slo_backup_ok() {
  notify_send_with_transition \
    "health-slo-backup" "ok" "✅ Uzak Yedek Güncel" \
    "Yedek ve geri yükleme denemesi yeniden izin verilen aralıkta." "HTML"
}

notify_disk_warn() {
  local mount="$1"
  local detail="$2"
  local subject="${3:-Bağlantı noktası: ${mount}}"
  local key="disk-${mount//\//-}"
  local body
  body="$(notify_html_alert \
    "${subject}: ${detail}" \
    "• Pi: <code>df -hP ${mount}</code>")"
  notify_send_with_transition "$key" "fail" "📋 Disk Doluluk Uyarısı" "$body" "HTML"
}

notify_disk_ok() {
  local mount="$1"
  local key="disk-${mount//\//-}"
  notify_send_with_transition \
    "$key" "ok" "✅ Disk Kullanımı Normale Döndü" \
    "$(notify_html_alert "${mount} doluluk ve inode oranı yeniden eşik altında.")" "HTML"
}

notify_memory_warn() {
  local detail="$1"
  local body
  body="$(notify_html_alert \
    "Kullanılabilir bellek düşük: ${detail}" \
    "• Pi: <code>free -h</code> · <code>docker stats --no-stream</code>")"
  notify_send_with_transition "memory-low" "fail" "⚠️ Bellek Düşük Uyarısı" "$body" "HTML"
}

notify_memory_ok() {
  notify_send_with_transition \
    "memory-low" "ok" "✅ Bellek Normale Döndü" \
    "Kullanılabilir RAM yeniden güvenli eşik üzerinde." "HTML"
}

notify_smart_warn() {
  local detail="$1"
  local body
  body="$(notify_html_alert \
    "SSD SMART kontrolü uyarı verdi: ${detail}" \
    "• Durum: /ssd · <code>lsblk -o NAME,LABEL</code> → <code>sudo smartctl -a /dev/sdX</code>")"
  notify_send_with_transition "ssd-smart" "fail" "⚠️ SSD SMART Uyarısı" "$body" "HTML"
}

notify_smart_ok() {
  notify_send_with_transition \
    "ssd-smart" "ok" "✅ SSD SMART Normale Döndü" \
    "SSD SMART sağlık kontrolü yeniden geçti." "HTML"
}

notify_ssd_usb_flap() {
  local detail="${1:-}"
  local body
  body="$(notify_html_alert \
    "USB/SSD bağlantısı zayıflıyor olabilir. Yazılımsal kurtarma devrede; tekrarlarsa kabloyu, USB köprüsünü (JMS583) ve güç kaynağını kontrol et." \
    "• Detay: $(notify_escape_html "$detail")
• Durum: /ssd · kurtarma: /recover
• journal: <code>journalctl -k -g usb</code>")"
  notify_send_with_transition "ssd-usb-flap" "fail" "⚠️ SSD USB Erken Uyarı" "$body" "HTML"
}

notify_ssd_usb_flap_ok() {
  notify_send_with_transition \
    "ssd-usb-flap" "ok" "✅ SSD USB Stabil" \
    "CRC ve reset sayacı normale döndü." "HTML"
}

notify_restic_offsite_stale() {
  local age="$1"
  local body
  body="$(notify_html_alert \
    "Bulut offsite kopya ${age} gündür güncellenmedi." \
    "• .env: RESTIC_OFFSITE_* kontrol
• Manuel: <code>restic-offsite-copy.sh</code>")"
  notify_send_with_transition "restic-offsite" "fail" "📋 Bulut Yedek Gecikti" "$body" "HTML"
}

notify_restic_offsite_missing() {
  local body
  body="$(notify_html_alert \
    "Bulut offsite kopya hiç yapılmamış (RESTIC_OFFSITE_ENABLED=true)." \
    "• Local backup sonrası offsite copy çalışmalı
• .env: RESTIC_OFFSITE_REPOSITORY + anahtarlar")"
  notify_send_with_transition "restic-offsite" "fail" "📋 Bulut Yedek Eksik" "$body" "HTML"
}

notify_restic_offsite_ok() {
  notify_send_with_transition \
    "restic-offsite" "ok" "✅ Bulut Yedek Güncel" \
    "Offsite restic kopyası yenilendi." "HTML"
}

# A planned or power-cycle boot mounts the SSD a few seconds late; the boot notice
# (pi-gateway-boot-notify) already reports the restart, so recovery reports from the
# first minutes after boot are not separate incidents.
notify_in_boot_grace() {
  local up
  up="$(cut -d. -f1 /proc/uptime 2>/dev/null || echo 999999)"
  [[ "$up" =~ ^[0-9]+$ ]] || return 1
  (( up < ${NOTIFY_BOOT_GRACE_SEC:-300} ))
}

notify_ssd_post_recovery() {
  local detail="${1:-}"
  local body
  if notify_in_boot_grace; then
    logger -t pi-gateway-notify "ssd-post-recovery during boot grace — reported by boot notice" 2>/dev/null || true
    return 0
  fi
  body="$(notify_html_alert \
    "USB kopması sonrası yazılımsal kurtarma tamamlandı." \
    "• $(notify_escape_html "$detail")
• /ssd · /backup ile doğrula")"
  notify_ensure_dir
  notify_write "${NOTIFY_STATE_DIR}/ssd-post-recovery.state" fail || true
  notify_send_with_transition "ssd-post-recovery" "ok" "✅ SSD Olay Raporu" "$body" "HTML"
}

notify_sd_warn() {
  local host="$1"
  local details="$2"
  local recovered="${3:-0}"
  local action
  if [[ "$recovered" == "1" ]]; then
    action="• Otomatik kurtarma yetersiz kaldı; sistemi güvenli yeniden başlatın.
• SD kart sağlığını kontrol edin."
  else
    action="• Pi’yi yeniden başlatın.
• Tekrar ederse SD kartı değiştirin."
  fi
  local body
  body="$(notify_html_alert "$details" "$action")"
  notify_send_with_transition "sd-health" "fail" "⚠️ SD Kart Sağlık Uyarısı" "$body" "HTML"
}

notify_sd_recovered() {
  local host="$1"
  local gateway body esc_gw
  gateway="$(panel_url gateway)"
  esc_gw="$(notify_escape_html "$gateway")"
  body="$(notify_html_alert \
    "Salt okunur mod giderildi; servisler yeniden başlatıldı." \
    "" \
    "Durum: ${esc_gw}")"
  notify_send_with_transition "sd-health" "ok" "✅ Sistem Diski Kurtarıldı" "$body" "HTML"
}

notify_stack_recovered() {
  if notify_in_boot_grace; then
    logger -t pi-gateway-notify "stack-recovered during boot grace — reported by boot notice" 2>/dev/null || true
    return 0
  fi
  local host="$1"
  local details="$2"
  local gateway body esc_gw
  gateway="$(panel_url gateway)"
  esc_gw="$(notify_escape_html "$gateway")"
  body="$(notify_html_alert \
    "$details" \
    "" \
    "Durum: ${esc_gw}")"
  notify_ensure_dir
  # Recover her zaman "ok" — önceki state fail gibi görünsün ki peek açılsın.
  notify_write "${NOTIFY_STATE_DIR}/stack-recovered.state" fail || true
  notify_send_with_transition "stack-recovered" "ok" "✅ Otomatik Kurtarma Tamamlandı" "$body" "HTML"
}

notify_ssd_fail_closed() {
  local host="$1"
  local details="${2:-}"
  local body
  body="$(notify_html_alert \
    "SSD erişilemedi. Korumalı kapatma politikası nedeniyle DNS ve bağlı servisler otomatik olarak kapatıldı." \
    "• SSD/USB güç ve bağlantısını kontrol edin.
• Bağlantı düzeldikten sonra otomatik kurtarma yeniden denenecek." \
    "${details:+Teknik detay: $(notify_escape_html "$details")}")"
  notify_send_with_transition "ssd-degraded" "fail" "⚠️ Veri Diski Koptu — DNS Kapatıldı" "$body" "HTML"
}

notify_ssd_degraded() {
  local host="$1"
  local details="${2:-}"
  if [[ "${DNS_DEGRADED_ON_SSD_LOSS:-true}" != "true" \
    && "${STORAGE_FALLBACK_SD:-false}" != "true" ]]; then
    notify_ssd_fail_closed "$host" "$details"
    return
  fi
  local body
  local detail_text="• <b>DNS & İnternet:</b> Kesintisiz aktif (AdGuard ve Unbound SD karta alındı).
• <b>İkincil Servisler:</b> Veri güvenliği için geçici durduruldu (paneller ve izleme).
• <b>Otomatik Kurtarma:</b> Sistem arka planda USB bağlantısını yeniden kurmayı deniyor."

  if [[ -n "$details" && "$details" != *"DNS degraded"* && "$details" != *"Veri diski bağlı değil"* ]]; then
    detail_text="${detail_text}
• <b>Teknik Detay:</b> $(notify_escape_html "$details")"
  fi

  body="$(notify_html_alert_raw \
    "$detail_text" \
    "• Fiziksel müdahale gerekmez; otomatik kurtarma bekleniyor.
• Sorun devam ederse USB bağlantısını kontrol edin.")"
  notify_send_with_transition "ssd-degraded" "fail" "⚠️ Veri Diski (SSD) Koptu — Korumalı Mod" "$body" "HTML"
}

notify_ssd_recovery_failed() {
  local host="$1"
  local details="${2:-}"
  local body
  body="$(notify_html_alert \
    "SSD bağlantısı geri geldi; ancak tüm servislerin sağlığı doğrulanamadı." \
    "• Sistem kısmi çalışıyor olabilir; DNS ve panel durumunu kontrol edin.
• Bir sonraki sağlık döngüsü kurtarmayı yeniden deneyecek." \
    "${details:+Teknik detay: $(notify_escape_html "$details")}")"
  notify_send_with_transition \
    "ssd-degraded" "fail" "⚠️ SSD Kurtarma Tamamlanamadı" "$body" "HTML"
}

notify_ssd_restored() {
  local host="$1"
  local details="${2:-}"
  local gateway esc_gw
  gateway="$(panel_url gateway)"
  esc_gw="$(notify_escape_html "$gateway")"
  local detail_text="• <b>Depolama:</b> SSD (/mnt/ssd) mount edildi, veri dizini senkronize.
• <b>Docker & Servisler:</b> Caddy, Glance, Gatus, NetAlertX ve izleme panelleri tam kapasite devrede.
• <b>DNS:</b> Normal çalışma düzenine alındı."

  if [[ -n "$details" ]]; then
    detail_text="${detail_text}
• <b>Kurtarma Notu:</b> $(notify_escape_html "$details")"
  fi

  local body
  body="$(notify_html_alert_raw \
    "$detail_text" \
    "" \
    "Durum: ${esc_gw}")"
  notify_send_with_transition "ssd-degraded" "ok" "✅ Veri Diski & Servisler Kurtarıldı" "$body" "HTML"
}

notify_latency_slow() {
  local host="$1"
  local details="$2"
  local body
  body="$(notify_html_alert \
    "Gecikme süresi yükseldi (${details}). Hizmet ayakta." \
    "• Durum kartında ms güncellenir. Sürerse Unbound / AdGuard / WAN bakın.")"
  notify_send_with_transition "health-latency" "fail" "📋 Ağ / DNS Gecikme Uyarısı" "$body" "HTML"
}

notify_latency_ok() {
  notify_send_with_transition \
    "health-latency" "ok" "✅ Gecikme Normale Döndü" \
    "DNS ve panel yanıt süreleri yeniden eşik içinde." "HTML"
}

notify_ibb_hki_warn() {
  local detail="$1"
  local body graf=""
  if [[ "${ENABLE_GRAFANA:-false}" == "true" ]]; then
    graf="Grafik: $(notify_escape_html "$(notify_panel_url grafana)")"
  fi
  body="$(notify_html_alert \
    "İBB açık veri istasyon ölçümü eşik üstü (${detail})." \
    "• Hassas gruplar dışarıda temkinli olsun." \
    "$graf")"
  notify_send_with_transition "ibb-hki" "fail" "📋 Hava Kalitesi Uyarısı (HKI)" "$body" "HTML"
}

notify_ibb_hki_ok() {
  local body
  body="$(notify_html_alert "Ölçüm yeniden iyi bandı içinde.")"
  notify_send_with_transition "ibb-hki" "ok" "✅ Hava Kalitesi Normale Döndü" "$body" "HTML"
}

notify_test() {
  local gateway body
  gateway="$(panel_url gateway)"
  body="$(notify_html_alert "Bildirim kanalı ve servisler aktif." "" "Durum: $(notify_escape_html "$gateway")")"
  notify_message "✅ Bildirim Testi" "$body" "test-once" "HTML"
}
