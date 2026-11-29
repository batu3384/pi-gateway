#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
die() { echo "[test-ops-report] HATA: $*" >&2; exit 1; }
ok() { echo "[test-ops-report] OK: $*"; }

ops="$ROOT/scripts/pi/ops-report.sh"
panels="$ROOT/scripts/lib/panel-links.py"
metrics="$ROOT/scripts/lib/ssd-usb-metrics.py"

[[ -x "$ops" ]] || die "ops-report.sh executable degil"
grep -q 'notify_enabled' "$ops" || die "ops-report notify yok"
grep -q 'recover onay' "$ops" || die "recover onay akisi yok"
grep -q 'ops-recover.lock' "$ops" || die "recover lock yok"
grep -q 'env-file' "$ops" || die "restic env-file yok"
for skill in menu dns ssd backup recover; do
  [[ -f "$ROOT/config/openbot/fleet/skills/$skill/SKILL.md" ]] || die "skill $skill yok"
done
grep -q -- '--stdout' "$ops" || die "ops-report --stdout modu yok"
python3 "$panels" self_check >/dev/null || die "panel-links self_check"
grep -q 'journalctl' "$metrics" || die "ssd-usb-metrics journalctl yok"
grep -q 'last_alert_sig' "$metrics" || die "ssd-usb-metrics alert dedup yok"
grep -q 'notify_ssd_usb_flap_ok' "$metrics" || die "ssd-usb-metrics recovery notify yok"
grep -q 'asili fail' "$metrics" || die "ssd-usb-metrics asili fail recover yok"
grep -q 'update --notify' "$ROOT/scripts/pi/export-gateway-state.sh" \
  || die "export-state ssd usb notify yok"
python3 "$metrics" --self-check || die "ssd-usb-metrics self-check"
grep -q 'notify_restic_offsite_missing' "$ROOT/scripts/lib/notify.sh" || die "offsite missing notify yok"
grep -q 'NOTIFY_USB_FLAP_REPEAT_SEC' "$ROOT/scripts/lib/notify.sh" || die "usb flap repeat yok"
grep -q 'gonderilmis fail sonrasi recover' "$ROOT/scripts/pi/test-notify-transitions.sh" \
  || die "notified fail recover yok"
grep -q 'NOTIFY_FAIL_DEBOUNCE_SEC' "$ROOT/scripts/lib/notify.sh" || die "fail debounce yok"
grep -q 'NOTIFY_GLOBAL_MAX_HOUR' "$ROOT/scripts/lib/notify.sh" || die "saatlik tavan yok"
! grep -q 'notify_html_alert.*<b>' "$ROOT/scripts/pi/dns-coverage-weekly.sh" \
  || die "dns-weekly double-html risk"
ok "ops report + review fixes"
