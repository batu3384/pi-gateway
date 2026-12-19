#!/usr/bin/env bash
# notify edge-trigger mantik self-check (Telegram yok)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"

export NOTIFY_STATE_DIR NOTIFY_BACKEND=openbot OPENBOT_JARVIS_AUTOMATION=true
NOTIFY_STATE_DIR="$(mktemp -d)"
export TELEGRAM_BOT_TOKEN='' TELEGRAM_CHAT_ID=''
export NOTIFY_REPEAT_SEC=3600
export NOTIFY_FAIL_DEBOUNCE_SEC=0
export NOTIFY_GLOBAL_MAX_HOUR=0

fail() { echo "[test-notify] FAIL: $*"; exit 1; }
ok() { echo "[test-notify] OK: $*"; }

if ! notify_enabled; then
  fail "OpenBot notify kapalı"
fi
ok "OpenBot notify açık"

notify_transition_peek "t" "fail" || fail "ilk fail peek"
notify_transition_commit "t" "fail"
notify_transition_peek "t" "fail" && fail "ikinci fail peek susturulmali"
ok "fail susturma"

# Basarisiz gonderim: commit yoksa peek fail acik kalir (sonraki timer yeniden dener)
notify_transition_peek "retry" "fail" || fail "retry ilk peek"
notify_transition_peek "retry" "fail" || fail "retry peek commit oncesi hala acik"
notify_transition_commit "retry" "fail"
notify_transition_peek "retry" "fail" && fail "retry peek commit sonrasi susturulmali"
ok "fail commit sonrasi susturma"

notify_transition_peek "t" "ok" || fail "recover peek"
notify_transition_commit "t" "ok"
notify_transition_peek "t" "ok" && fail "ok->ok peek susturulmali"
ok "recover"

NOTIFY_REPEAT_SEC=3600
export TELEGRAM_BOT_TOKEN=test-token TELEGRAM_CHAT_ID=test-chat
notify_send_message() { return 1; }
notify_message "Başarısız gönderim" "" "send-fail" || true
[[ ! -f "${NOTIFY_STATE_DIR}/send-fail" ]] || fail "başarısız gönderim cooldown tüketti"
notify_send_message() { return 0; }
notify_message "Başarılı gönderim" "" "send-fail"
[[ -f "${NOTIFY_STATE_DIR}/send-fail" ]] || fail "başarılı gönderim cooldown yazmadı"
unset -f notify_send_message
ok "send-failure cooldown"

escaped="$(notify_html_alert 'a < b & c')"
[[ "$escaped" == *'a &lt; b &amp; c'* ]] || fail "HTML detail escape yok"
[[ "$(notify_html_alert_raw '<b>güvenli</b>')" == '<b>güvenli</b>' ]] \
  || fail "HTML raw fragment bozuldu"
captured=""
notify_send_message() { captured="$1"; return 0; }
notify_send_with_transition "title-escape" "fail" "A & B" "" "HTML" \
  || fail "başarılı gönderim 0 dönmedi"
[[ "$captured" == '<b>A &amp; B</b>' ]] || fail "HTML title escape yok"
notify_send_message() { return 1; }
if notify_send_with_transition "send-rc" "fail" "x" "" "HTML"; then
  fail "başarısız gönderim 0 döndü"
fi
unset -f notify_send_message
source "$SCRIPT_DIR/../lib/notify.sh"
OPENBOT_JARVIS_AUTOMATION=false \
  notify_send_message "kapalı" && fail "kapalı kanal başarılı sayıldı"
rc=0
OPENBOT_JARVIS_AUTOMATION=false NOTIFY_STRICT_RETURN=1 notify_message "kapalı" "" "disabled" || rc=$?
[[ "$rc" == 2 && ! -e "$NOTIFY_STATE_DIR/disabled" ]] || fail "kapalı kanal gönderilmiş sayıldı"
ok "HTML detail contract"

NOTIFY_REPEAT_SEC=0
notify_transition_peek "t" "fail" || fail "repeat fail peek"
ok "repeat fail"

notify_transition_commit "blip" "fail"
notify_transition_peek "blip" "ok" || fail "gonderilmis fail sonrasi recover acik"
ok "notified fail recover"

NOTIFY_FAIL_DEBOUNCE_SEC=3600
peek_rc=0
notify_transition_peek "health-optional" "fail" || peek_rc=$?
[[ "$peek_rc" -eq 1 ]] || fail "debounce fail peek (rc=$peek_rc)"
peek_rc=0
notify_transition_peek "health-optional" "ok" || peek_rc=$?
[[ "$peek_rc" -eq 1 ]] || fail "debounce blip recover yok (rc=$peek_rc)"
ok "debounce blip recover yok"

NOTIFY_FAIL_DEBOUNCE_SEC=3600
peek_rc=0
notify_transition_peek "health-optional" "fail" || peek_rc=$?
[[ "$peek_rc" -eq 1 ]] || fail "debounce ilk fail susturulmali (rc=$peek_rc)"
[[ -f "${NOTIFY_STATE_DIR}/health-optional.pending" ]] || fail "debounce pending yok"
NOTIFY_FAIL_DEBOUNCE_SEC=0
notify_transition_peek "health-optional" "fail" || fail "debounce 0 fail acik"
ok "fail debounce"

NOTIFY_GLOBAL_MAX_HOUR=1
notify_global_commit
notify_global_commit
notify_global_allow "health-optional" && fail "saatlik tavan asilmali"
notify_global_allow "health-dns" || fail "kritik kanal tavan disi"
sent=""
notify_send_message() { sent+="$1"; }
notify_transition_commit "container-restart-queue" fail
notify_send_with_transition "container-restart-queue" ok "recovered" || fail "quota lost recovery"
notify_send_with_transition "container-restart-queue" ok "duplicate" || fail "repeated recovery"
[[ "$sent" == '<b>recovered</b>' ]] || fail "recovery not queued exactly once"
notify_send_with_transition "other-queue" fail "blocked" && fail "capped failure reported as delivered"
[[ ! -e "$NOTIFY_STATE_DIR/other-queue.state" ]] || fail "capped state committed"
unset -f notify_send_message
NOTIFY_GLOBAL_MAX_HOUR=0
ok "saatlik tavan"

# health-systemd zaten fail (kucuk sorun) iken DNS cekirdegi cokmesi susturulmamali
NOTIFY_REPEAT_SEC=3600
sent=""
notify_send_message() { sent+="$1"$'\n'; return 0; }
panel_url() { printf 'http://x'; }
notify_health_systemd_fail pi "failures=adguard-rewrites-low(3)"
[[ "$sent" == *"Sistem Sağlık"* && "$sent" != *"Ev DNS"* ]] || fail "kucuk sorun DNS alarmi uretti"
sent=""
notify_health_systemd_fail pi "failures=container adguard down; unbound:5335"
[[ "$sent" == *"Ev DNS Kesintisi"* ]] || fail "DNS cekirdek cokmesi susturuldu"
sent=""
notify_health_systemd_ok
[[ "$sent" == *"Ev DNS Normale"* ]] || fail "DNS recover yok"
unset -f notify_send_message panel_url
ok "DNS cekirdek eskalasyon"

# Default path kalici olmali (/run reboot'ta silinir)
grep -q '/var/lib/pi-gateway/notify' "$SCRIPT_DIR/../lib/notify.sh" \
  || fail "NOTIFY_STATE_DIR kalici path degil"
grep -q 'notify_touch_alive' "$SCRIPT_DIR/../lib/notify.sh" || fail "notify_touch_alive yok"
grep -q 'notify_boot_up' "$SCRIPT_DIR/../lib/notify.sh" || fail "notify_boot_up yok"
[[ -f "$SCRIPT_DIR/boot-notify.sh" ]] || fail "boot-notify.sh yok"
grep -q '_notify_stack_ok\|notify_stack_recovered' "$SCRIPT_DIR/recover-readonly-root.sh" \
  || fail "recover-readonly stack notify yok"
grep -q 'Sistem Başlatıldı' "$SCRIPT_DIR/../lib/notify.sh" \
  || fail "boot basligi yok"
! grep -qiE 'Inbox geri|Telegram inbox|getUpdates|stack ayağa|degraded mod|P2 —|saatte en fazla|Yedek SLA|· Yavaş|· Opsiyonel|· Stack' \
  "$SCRIPT_DIR/../lib/notify.sh" \
  || fail "kullaniciya jargon kalmis"
grep -q 'notify_ssd_restored' "$SCRIPT_DIR/../lib/notify.sh" \
  || fail "notify_ssd_restored yok"
grep -q 'notify_ssd_degraded' "$SCRIPT_DIR/../lib/notify.sh" \
  || fail "notify_ssd_degraded yok"
grep -q 'notify_ssd_fail_closed' "$SCRIPT_DIR/../lib/notify.sh" \
  || fail "notify_ssd_fail_closed yok"
grep -q 'notify_rate_commit' "$SCRIPT_DIR/../lib/notify.sh" \
  || fail "notify_rate_commit yok"
ok "boot+persist+stack recover wiring"

rm -rf "$NOTIFY_STATE_DIR"
ok "tum transition testleri gecti"
