#!/usr/bin/env bash
# Adversarial BLOCK/WARNING regression contracts (C1–C6, key W*)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
makefile="$ROOT/Makefile"
die() { echo "[test-adversarial] HATA: $*" >&2; exit 1; }
ok() { echo "[test-adversarial] OK: $*"; }

compose_up="$ROOT/scripts/pi/recover-compose-up.sh"
restic="$ROOT/scripts/pi/restic-backup.sh"
pull="$ROOT/scripts/mac/backup-pull.sh"
recover="$ROOT/scripts/pi/recover-readonly-root.sh"
hotplug="$ROOT/scripts/pi/ssd-hotplug-handler.sh"
symlink="$ROOT/scripts/lib/ensure-data-symlink.sh"
post="$ROOT/scripts/pi/post-deploy.sh"
health="$ROOT/scripts/pi/health-check.sh"
deploy="$ROOT/scripts/mac/deploy.sh"
restore="$ROOT/scripts/mac/restore-check.sh"
config_drift="$ROOT/scripts/mac/config-drift-check.sh"
smoke="$ROOT/scripts/pi/smoke-test.sh"
firewall="$ROOT/scripts/pi/setup-firewall.sh"
install_priv="$ROOT/scripts/pi/install-privileged-scripts.sh"
flash="$ROOT/scripts/mac/flash-ssd.sh"
harden="$ROOT/scripts/pi/harden-host.sh"
sync_cfg="$ROOT/scripts/mac/sync-rendered-configs.sh"
predeploy="$ROOT/scripts/mac/pre-deploy-check.sh"
ssd_setup="$ROOT/scripts/pi/setup-ssd-data.sh"
docker_ssd="$ROOT/scripts/pi/setup-docker-ssd.sh"
docker_fallback="$ROOT/scripts/pi/setup-docker-fallback.sh"
prune_sd_space="$ROOT/scripts/pi/prune-sd-space.sh"
backup_snapshot="$ROOT/scripts/pi/backup.sh"
backup_drill="$ROOT/scripts/mac/backup-restore-drill.sh"
heartbeat="$ROOT/scripts/pi/push-slo-heartbeat.sh"
env_loader="$ROOT/scripts/lib/env-file.sh"
health_unit="$ROOT/host/systemd/pi-gateway-health.service"
compose="$ROOT/compose/docker-compose.yml"
tailscale_acl="$ROOT/config/tailscale/acl.hujson.example"
tailscale_acl_script="$ROOT/scripts/pi/setup-tailscale-acl.sh"
tailscale_remote="$ROOT/scripts/pi/setup-tailscale-remote.sh"
tailscale_serve="$ROOT/scripts/pi/setup-tailscale-serve.sh"
tailscale_ports="$ROOT/scripts/pi/setup-tailscale-panel-ports.sh"

# C1: force-recreate fail must not finish_ok / cooldown
tail_force="$(tail -n 25 "$compose_up")"
grep -qE 'finish_fail|exit 1' <<<"$tail_force" || die "C1: force-recreate fail exit yok"
if grep -q '^finish_ok$' < <(echo "$tail_force" | grep -A2 'force-recreate'); then
  die "C1: force-recreate sonrasi kosulsuz finish_ok"
fi
grep -q 'finish_fail' "$compose_up" || die "C1: finish_fail yok"
ok "C1 recover-compose fail-closed"

# C2: backup failures must not invoke destructive repository recovery.
if grep -Eq 'run_restic (repair|unlock|prune)|RESTIC_ALLOW_REINIT' "$restic"; then
  die "C2: automatic repository repair in backup path"
fi
grep -Fq 'exit "$backup_rc"' "$restic" || die "C2: backup failure status lost"
grep -q 'stage_root\|atomic' "$pull" || die "C2: backup-pull staging yok"
grep -q 'snapshot\|refuse\|REINIT\|fewer\|az\|reinit/shrink' "$pull" || die "C2: pull shrink/reinit gate yok"
grep -q 'check_restic_repo' "$pull" || die "C2: backup-pull restic check yok"
grep -q 'RESTIC_IMAGE' "$pull" || die "C2: backup-pull RESTIC_IMAGE yok"
grep -q 'docker run' < <(grep -A8 '^check_restic_repo' "$pull") \
  || die "C2: backup-pull docker-first restic check yok"
grep -q 'check --no-lock' "$restore" || die "C2: read-only restore-check lock acmaya calisiyor"
grep -q 'command -v restic' "$restore" || die "C2: native restic fallback yok"
grep -q 'host restic ve Docker kullanılamıyor' "$restore" || die "C2: restore-check arac yok guard yok"
[[ "$(grep -c 'read_remote_dotenv' "$restore")" -ge 2 ]] || die "C2: both remote env yuklemiyor"
ok "C2 Restic failure and pull gates"

# C2b: generated bcrypt salts and trailing newlines must not create false drift
grep -q 'canonical_hash_remote' "$config_drift" || die "C2b: remote canonical hash yok"
grep -q '\$2\[aby\]' "$config_drift" || die "C2b: bcrypt salt normalization yok"
ok "C2b config drift canonical hash"

# C3: ensure_ssd_mounted no clear on mountpoint alone
ensure_fn="$(grep -A25 '^ensure_ssd_mounted()' "$recover")"
grep -q 'ssd_mount_healthy' <<<"$ensure_fn" || die "C3: ensure_ssd_mounted ssd_mount_healthy kullanmiyor"
if grep -q 'clear_storage_degraded' <<<"$ensure_fn"; then
  die "C3: ensure_ssd_mounted hala clear_storage_degraded cagiriyor"
fi
ok "C3 ensure_ssd_mounted no premature clear"

# C4: hotplug clear only after successful recover
hp="$(grep -n 'clear_storage_degraded\|recover_script_path\|recover-readonly' "$hotplug")"
clear_line="$(echo "$hp" | grep clear_storage_degraded | head -1 | cut -d: -f1)"
recover_line="$(echo "$hp" | grep -E 'recover_script_path|recover-readonly' | head -1 | cut -d: -f1)"
[[ -n "$clear_line" && -n "$recover_line" ]] || die "C4: clear/recover satir bulunamadi"
(( clear_line > recover_line )) || die "C4: clear_storage_degraded recover'dan once"
! grep -q 'notify_ssd_restored' "$hotplug" \
  || die "C4: SSD restore bildirimi iki yerde uretiliyor"
ok "C4 hotplug clear-after-recover"

# C5: CrowdSec/ACL not run_step_soft
if grep -E 'run_step_soft.*(CrowdSec|Tailscale ACL)|(CrowdSec|Tailscale ACL).*run_step_soft' "$post"; then
  die "C5: CrowdSec/ACL hala soft-fail"
fi
grep -qE 'run_step_optional|run_step_critical' < <(grep 'Tailscale ACL' "$post") \
  || die "C5: Tailscale ACL optional/critical degil"
grep -qE 'run_step_optional|run_step_critical' < <(grep 'CrowdSec"' "$post") \
  || die "C5: CrowdSec optional/critical degil"
ok "C5 security steps not soft"

# C6: symlink timer must not auto-enter degraded without --fallback-sd / existing flag
main_fb="$(grep -A25 'if ! ssd_ready_for_symlink' "$symlink")"
grep -q 'FALLBACK_SD' <<<"$main_fb" || die "C6: FALLBACK_SD gate yok"
grep -q 'STORAGE_DEGRADED_FLAG' <<<"$main_fb" || die "C6: existing-flag gate yok"
grep -qE 'STORAGE_DEGRADED_FLAG|clear_storage' < <(grep -A12 '^repair_symlink()' "$symlink") \
  && die "C6: repair_symlink hala degraded flag siliyor"
grep -q 'SYMLINK_LOCK_FILE\|flock.*SYMLINK_LOCK' "$symlink" \
  || die "C6: symlink writer lock yok"
ok "C6 symlink no dual-writer degrade"

# C6b: migration must reject partially populated destinations
grep -q 'ssd_data_has_payload' "$symlink" || die "C6b: SSD data destination gate yok"
grep -q 'docker_ssd_has_payload\|containerd_ssd_has_payload' "$docker_ssd" \
  || die "C6b: Docker destination gate yok"
ok "C6b migration destination gate"

# C7: degraded state must not be treated as full healthy before restore
grep -q '! storage_restore_pending && stack_fully_healthy' "$recover" \
  || die "C7: degraded early healthy exit"
ok "C7 degraded restore cannot early-exit"

# C8: recover path must not clobber SSD symlink with SD fallback
recover_data="$(grep -A35 '^ensure_data_symlink()' "$recover")"
grep -q 'storage_restore_pending' <<<"$recover_data" \
  || die "C8: recover data path lacks SSD health gate"
grep -q 'elif REMOTE_DIR' <<<"$recover_data" \
  && grep -q -- '--fallback-sd' <<<"$recover_data" \
  || die "C8: fallback must be conditional"
ok "C8 restore keeps SSD data symlink"

# C9: health/watchdog recovery entrypoint must exist in privileged tree
grep -q 'scripts/pi/recover-stack.sh' "$install_priv" || die "C9: recover-stack privileged install yok"
ok "C9 recover-stack privileged install"

# C10: SSD mount failure must fail closed (no || true swallow)
grep -q 'mount .*|| true' < <(grep -A6 '^mount_ssd()' "$ssd_setup") && \
  die "C10: mount_ssd mount hatasini yutuyor"
grep -q 'mountpoint -q "\$MOUNT"' "$ssd_setup" \
  || die "C10: mountpoint dogrulamasi yok"
ok "C10 SSD mount fail-closed"

# C11: Docker fallback must detect stale/hung SSD
grep -q 'ssd_mount_healthy' "$docker_fallback" || die "C11: Docker fallback stale mount probe yok"
ok "C11 Docker fallback stale-mount safe"

# C12: corrupt Restic repo must not init before repair/reinit decision
grep -Fq 'existing Restic repository unavailable; automatic repair refused' "$restic" \
  || die "C12: corrupt repo recovery gate yok"
if grep -q 'if ! run_restic snapshots' "$restic" && \
  grep -q 'run_restic init' < <(grep -A4 'if ! run_restic snapshots' "$restic"); then
  die "C12: corrupt snapshot failure still directly init"
fi
ok "C12 Restic corrupt-repo gate"
grep -q 'victoriametrics/flock.lock' "$restic" || die "C12: victoriametrics lock yedek disi degil"

# C13: atomic/offsite pull must not combine delete with ignore-errors
grep -q 'rsync.*--delete.*--ignore-errors' "$pull" && \
  die "C13: destructive rsync ignore-errors"
ok "C13 backup-pull destructive delete guarded"
grep -q "adguard/AdGuardHome.yaml" "$pull" \
  || die "C13b: backup-pull AGH runtime yaml exclude yok"
for script in "$pull" "$backup_snapshot"; do
  grep -Fq -- "--exclude 'caddy/*'" "$script" \
    || die "C13c: Caddy keys and rollback files must stay out of plaintext snapshots"
done

# C14: restore-check remote path must match STORAGE_TYPE/RESTIC_REPOSITORY
grep -q 'RESTIC_REMOTE' "$restore" || die "C14: restore remote path variable yok"
grep -q 'RESTIC_REPOSITORY=/mnt/ssd/pi-gateway-data/backups/restic' "$restore" && \
  die "C14: restore-check hardcoded SSD-data path"
ok "C14 restore path aligned"

# C15: config snapshot must fail instead of printing false success
grep -q 'cp .*|| true' "$backup_snapshot" && die "C15: backup snapshot cp error swallowed"
ok "C15 config snapshot fail-closed"

# C16: privileged/systemd scripts must not shell-evaluate .env
[[ -f "$env_loader" ]] || die "C16: safe env loader yok"
_priv_scripts=(
  scripts/pi/recover-readonly-root.sh
  scripts/pi/ssd-hotplug-handler.sh
  scripts/pi/setup-ssd-data.sh
  scripts/pi/recover-stack.sh
  scripts/pi/health-check.sh
  scripts/pi/bootstrap.sh
  scripts/pi/post-deploy.sh
  scripts/pi/smoke-test.sh
)
for root_script in "${_priv_scripts[@]}"; do
  f="$ROOT/$root_script"
  grep -qE 'source.*\.env|set -a && source' "$f" && die "C16: root script source ediyor: $root_script"
  grep -q 'read_remote_dotenv\|read_dotenv_strict\|load_env_file' "$f" \
    || die "C16: dotenv loader yok: $root_script"
done
ok "C16 root env command execution kapali"

# C17: health failure service is wired
grep -q 'OnFailure=.*pi-gateway-health-failure.service' "$health_unit" \
  || die "C17: health OnFailure wiring yok"
ok "C17 health failure alert wiring"

# C18: forgejo/syncthing removed from compose
grep -qE 'container_name: (forgejo|syncthing)' "$compose" \
  && die "C18: forgejo/syncthing hala compose'da"
ok "C18 forgejo/syncthing removed"

# C19: redis/autoheal/watchtower removed from compose
grep -qE 'container_name: (redis|autoheal|watchtower)' "$compose" \
  && die "C19: redis/autoheal/watchtower hala compose'da"
grep -qE 'ENABLE_(AUTOHEAL|REDIS|WATCHTOWER)' "$ROOT/scripts/lib/compose-profiles.sh" \
  && die "C19: compose-profiles hala redis/autoheal/watchtower"
ok "C19 redis/autoheal/watchtower removed"

# C19b: stack-watchdog + netalertx-names host paths removed
[[ -f "$ROOT/scripts/pi/stack-watchdog.sh" ]] && die "C19b: stack-watchdog.sh hala var"
[[ -f "$ROOT/host/systemd/pi-gateway-stack-watchdog.timer" ]] && die "C19b: stack-watchdog timer hala var"
[[ -f "$ROOT/host/systemd/pi-gateway-netalertx-names.timer" ]] && die "C19b: netalertx-names timer hala var"
[[ -f "$ROOT/scripts/pi/import-adguard-names-to-netalertx.sh" ]] && die "C19b: import-adguard-names hala var"
grep -q 'stack-watchdog.sh' "$ROOT/scripts/pi/install-privileged-scripts.sh" \
  && die "C19b: install-privileged hala stack-watchdog kopyaliyor"
ok "C19b stack-watchdog/netalertx-names removed"

# C20: every compose image is digest pinned
if grep -vq '@sha256:' < <(grep -E '^[[:space:]]+image: ' "$compose"); then
  die "C20: mutable compose image tag"
fi
awk '/^[[:space:]]+image: .*@sha256:/ {
  split($0, digest, "@sha256:")
  if (length(digest[2]) != 64) bad=1
}
END { exit bad }' "$compose" \
  || die "C20: invalid sha256 digest length"
ok "C20 compose digest pins"

# C21: Tailscale subnet route is least-privilege and SSH excludes root
if grep -q '192\.168\.0\.0/16\|"root"' "$tailscale_acl"; then
  die "C21: broad Tailscale ACL/root SSH access"
fi
grep -q 'YOUR_TAILSCALE_LAN_SUBNET:53,80,443' "$tailscale_acl" \
  || die "C21: Tailscale LAN port allowlist yok"
grep -q 'tag:pi-gateway:53' "$tailscale_acl" \
  || die "C21: Tailscale Pi :53 (global NS) yok"
if grep -Eq 'tag:pi-gateway:(3001|3030|3040|8080|9999|20211)"' "$tailscale_acl"; then
  die "C21: direct panel ports must not be in the base ACL"
fi
grep -q '"src": \["group:owners", "tag:owner-device"\]' "$tailscale_acl" \
  || die "C21: ACL src group:owners (tagsiz telefon) yok"
grep -qE '^[23]$' < <(grep -c '"src": \["group:owners", "tag:owner-device"\]' "$tailscale_acl") \
  || die "C21: ACL src group:owners en az 2 kuralda (pi ports + LAN/ssh)"
grep -q 'tailnet/-' "$ROOT/scripts/pi/setup-tailscale-dns.sh" \
  || die "C21: DNS API tailnet/- (email kesme 404) yok"
grep -q 'tag:pi-gateway' "$ROOT/scripts/pi/setup-tailscale-dns.sh" \
  || die "C21: DNS script Pi tag:pi-gateway yok"
if grep -q 'for port in 22 80 443 53' "$firewall"; then
  die "C21: DNS 53 TCP dongusunde — UDP ayri kural sart"
fi
grep -q 'in on tailscale0 to any port 53 proto udp' "$firewall" \
  || die "C21: UFW tailscale0 :53/udp yok"
grep -q 'in on tailscale0 to any port 53 proto tcp' "$firewall" \
  || die "C21: UFW tailscale0 :53/tcp yok"
grep -q 'DEFAULT_FORWARD_POLICY="DROP"' "$tailscale_remote" \
  || die "C21: Tailscale forward policy DROP yok"
grep -q 'ts-subnet-dns-udp\|ts-subnet-https' "$tailscale_remote" \
  || die "C21: Tailscale route allowlist yok"
grep -q 'LC_ALL=C' "$tailscale_acl_script" \
  || die "C21: Tailscale ACL regex locale sabit degil"
ok "C21 Tailscale least privilege"

# C21b: Serve requires evidence of published ACL by default
grep -q 'TS_SERVE_REQUIRE_ACL' "$tailscale_serve" \
  || die "C21b: Tailscale Serve ACL gate yok"
grep -q 'ACL_APPLIED_MARKER' "$tailscale_acl_script" \
  || die "C21b: ACL publish marker yok"
grep -q 'ACL_APPLIED_MARKER' "$tailscale_ports" \
  || die "C21b: direct port ACL gate yok"
grep -q 'eski :PORT DNAT kurallari temizlenecek' "$tailscale_ports" \
  || die "C21b: direct port kapatma temizligi yok"
ok "C21b Tailscale Serve ACL gate"

# C22: backup service must expose Restic failure to systemd
grep -q 'restic_failed=1\|exit "\$restic_failed"' "$backup_snapshot" \
  || die "C22: backup Restic failure swallowed"
grep -q 'fix-config-perms' "$backup_snapshot" \
  || die "C22a: backup fix-config-perms yok"
grep -q 'adguard/AdGuardHome.yaml' "$backup_snapshot" \
  || die "C22a: backup AdGuardHome exclude yok"
grep -q 'local-backup-failed' "$health" \
  || die "C22a: health local-backup-failed gate yok"
ok "C22 backup failure visible"

# C22b: failed restore drills must remain visible after the last success
grep -q 'bazi data blob atlandi' "$backup_drill" \
  || die "C22b: drill config kapisi blob hatasini ayirmiyor"
grep -q 'basari damgasi yazilmadi' "$backup_drill" \
  || die "C22b: kismi restore basari damgasi yaziyor"
grep -q 'DRILL_FAILURE_MARKER_PI\|record_failure' "$backup_drill" \
  || die "C22b: restore drill failure marker yok"
grep -q 'drill_failure_marker\|backup-restore-drill-failed' "$health" \
  || die "C22b: health restore drill failure gate yok"
grep -q 'backup_restore_drill_failed' "$ROOT/scripts/pi/export-gateway-state.sh" \
  || die "C22b: restore drill failure metric yok"
grep -q 'backup_restore_drill_failed' \
  "$ROOT/config/grafana/provisioning/dashboards/json/pi-gateway.json" \
  || die "C22b: Grafana restore drill failure panel yok"
ok "C22b restore drill failure evidence"

# C23: privileged copy checks source stability and final hash
grep -q 'source install sirasinda degisti\|group/world-writable' "$install_priv" \
  || die "C23: privileged source TOCTOU guard yok"
grep -q 'after=.*sha256sum\|install hash uyusmazligi' "$install_priv" \
  || die "C23: installed hash verification yok"
ok "C23 privileged install integrity"

# C23b: flashed images require sudo authentication; host must NOT re-add PASSWD gate
# (User=PI_USER timers rely on sudo -n; PI_USER is in docker group = root anyway)
! grep -q 'NOPASSWD:ALL' "$flash" || die "C23b: flash hâlâ NOPASSWD:ALL veriyor"
! grep -q 'PASSWD: ALL' "$harden" || die "C23b: harden PASSWD politikasi geri geldi (timer sudo -n kirilir)"
grep -q 'remove_sudo_password_gate' "$harden" || die "C23b: eski 99-pi-gateway-password temizligi yok"
ok "C23b sudo password gate removed"

# C24: Restic helper image is immutable by default
grep -Eq 'image: restic/restic:[0-9.]+@sha256:[0-9a-f]{64}$' "$ROOT/compose/docker-compose.yml" \
  || die "C24: Restic helper image mutable"
grep -q 'pg_compose_image restic' "$restic" "$pull" "$restore" \
  || die "C24: Restic helper image not resolved from compose"
ok "C24 Restic image digest pin"

# C25: deploy must not put Tailscale secret in SSH argv
if grep -q 'ssh .*TAILSCALE_AUTHKEY=' "$deploy"; then
  die "C25: Tailscale auth key SSH argv leak"
fi
if grep -qE -- '-u "\$\{API_KEY\}:' "$ROOT/scripts/pi/setup-tailscale-dns.sh" "$ROOT/scripts/pi/setup-tailscale-acl.sh"; then
  die "C25b: Tailscale API key curl argv leak"
fi
ok "C25 deploy secret argv safe"
ok "C25b Tailscale API key curl config"

# C26: management SSH address can differ from LAN service bind address
for deploy_script in "$deploy" "$predeploy" "$sync_cfg"; do
  grep -q 'PI_DEPLOY_HOST' "$deploy_script" \
    || die "C26: Tailscale deploy host override yok: $deploy_script"
done
grep -q 'PI_HOST ?=' "$makefile" || die "C26: Makefile PI_HOST yuklemiyor"
grep -q 'PI_SSH_HOST.*PI_DEPLOY_HOST.*PI_HOST' "$makefile" \
  || die "C26: Makefile host fallback sirasi bozuk"
ok "C26 deploy host override"

# C27: dotenv identifier regex must be locale-stable on the Pi
grep -q 'LC_ALL=C' "$env_loader" \
  || die "C27: dotenv parser locale sabitlemiyor"
ok "C27 dotenv locale stability"

# W1: offsite missing/stale journal+Telegram; DNS birimi exit 0 (ADR-004 optional)
grep -q 'offsite-backup-missing' < <(grep -A25 'last-offsite-backup' "$health") \
  || die "W1: offsite-backup-missing note_fail yok"
exit_case="$(awk '/exit_code=0/,/^exit /' "$health")"
grep -q 'optional-\*)' <<<"$exit_case" || die "W1: optional soft-exit yok"
grep -q 'offsite-\*' <<<"$exit_case" || die "W1: offsite SLA soft-exit yok"
ok "W1 offsite SLA notify, no systemd fail"

# W3: deploy remove-orphans
grep -E 'up -d.*--remove-orphans|--remove-orphans.*up -d|up -d --remove-orphans' "$deploy" \
  || grep -q 'up' < <(grep '\-\-remove-orphans' "$deploy") \
  || die "W3: deploy --remove-orphans yok"
ok "W3 deploy remove-orphans"

# W5: restore-check fail if no repo when restic enabled
grep -q 'die\|exit 1' "$restore" || die "W5: restore-check die yok"
grep -q 'exit 0' < <(grep -A3 'repo yok' "$restore") && die "W5: repo yok hala exit 0"
ok "W5 restore-check fail-closed"

# W5b: Kuma heartbeat HTTP failures remain observable
grep -q 'heartbeat push failed' "$health" || die "W5b: heartbeat failure log yok"
grep -q 'failures.append' "$heartbeat" || die "W5b: heartbeat HTTP failure yutuluyor"
ok "W5b heartbeat failure visibility"

# W7: env merge preserve Pi keys
grep -q 'merge\|preserve' "$deploy" "$sync_cfg" \
  || die "W7: .env Pi key preserve yok"
ok "W7 env merge"

# W8: SSD health restores when SSD healthy while degraded (former stack-watchdog duty)
ssd_health="$ROOT/scripts/pi/ssd-health.sh"
grep -q 'ssd_mount_healthy' < <(grep -A20 'storage_degraded' "$ssd_health") \
  || die "W8: degraded+SSD healthy restore yok"
ok "W8 ssd-health SSD restore"

# W9: ENABLE_RESTIC default aligned
grep -q 'ENABLE_RESTIC:-true' "$restic" || die "W9: restic default true degil"
ok "W9 RESTIC default"

# W10: smoke fails on CHANGE_ME auth skip for enabled caddy
grep -q 'CHANGE_ME' < <(grep -A15 'CADDY_AUTH_PASSWORD\|auth_pass' "$smoke") \
  || die "W10: CHANGE_ME check yok"
# Must fail-check when placeholder (run_check fail or die)
grep -q 'caddy-auth-configured\|CHANGE_ME\|placeholder' < <(grep -A20 'ENABLE_CADDY' "$smoke") \
  || die "W10: placeholder fail path yok"
ok "W10 smoke placeholder fail"

# W2: NetAlertX UI via the bridge; GraphQL 20214 stays closed
grep -q 'port 20214' "$firewall" && die "W2: GraphQL 20214 must stay closed"
grep -q 'ufw_reconcile sweep' "$firewall" || die "W2: stale UFW rules are not swept"
grep -q "ufw allow from \"\$compose_subnet\" to any port \"\$graphql_port\"" "$firewall" \
  && die "W2: graphql kopruye acik"
grep -q 'ufw_reconcile mark' "$firewall" || die "W2: owned rules are not reconciled (wide docker rules would survive)"
grep -q '172.16.0.0/12' "$firewall" && die "W2: yalniz /12 string silme geri geldi"
grep -q 'pi-gateway dhcp' "$firewall" || die "W2: adguard-dhcp UFW UDP/67 yok"
ok "W2 netalert graphql ufw"

# W4: privileged hash verify at runtime
grep -q 'installed-sha256\|scripts-sha256\|sha256sum -c' "$install_priv" "$smoke" "$health" \
  || die "W4: runtime hash verify yok"
ok "W4 lib hash verify"

# C28: recover-ro must restore Docker SSD (watchdog/health path, not only hotplug)
grep -q 'setup-docker-ssd.sh' "$recover" || die "C28: recover-ro setup-docker-ssd yok"
grep -q 'ENABLE_DOCKER_SSD' < <(grep -A20 'ensure_data_symlink' "$recover") \
  || die "C28: recover-ro docker SSD gate yok"
grep -q 'recover_mode.*full' < <(grep -A20 'ensure_data_symlink' "$recover") \
  || die "C28: recover-ro full-mode docker SSD gate yok"
ok "C28 recover-ro docker SSD restore"

# C29: hotplug must not restart docker after setup-docker-ssd (script restarts internally)
if grep -q 'systemctl restart docker' < <(grep -A3 'setup-docker-ssd.sh' "$hotplug"); then
  die "C29: hotplug kosulsuz docker restart"
fi
ok "C29 hotplug no redundant docker restart"

# C30: prune-sd skips docker prune when storage degraded
grep -q 'STORAGE_DEGRADED_FLAG' "$prune_sd_space" || die "C30: prune degraded flag yok"
grep -q 'degraded' < <(grep -A20 'prune_safe' "$prune_sd_space") \
  || die "C30: prune degraded docker guard yok"
grep -q 'docker image prune -a' "$prune_sd_space" \
  && die "C30: prune -a pinli restic imajini siler"
ok "C30 prune degraded docker guard"

# C28b: recover-ro uses SKIP_COMPOSE_UP (no double compose with setup-docker-ssd)
grep -q 'SKIP_COMPOSE_UP=true' < <(grep -A6 'setup-docker-ssd.sh' "$recover") \
  || die "C28b: recover-ro SKIP_COMPOSE_UP yok"
ok "C28b recover-ro SKIP_COMPOSE_UP"

# C31: USB overlay olumu — host DoT :53 + hung docker timeout
python3 "$ROOT/scripts/lib/dns-dot-proxy.py" --self-check \
  || die "C31: dns-dot-proxy self-check"
grep -q 'stop --force' "$compose_up" || die "C31: recover-compose fallback --force yok"
grep -q '_restore_dns_fallback' "$compose_up" || die "C31: recover-compose EXIT trap yok"
grep -q 'timeout 8 /usr/bin/docker info' "$compose_up" \
  || die "C31: recover-compose docker CLI gate yok"
grep -q 'COMPOSE_UP_TIMEOUT' "$compose_up" || die "C31: recover-compose compose timeout yok"
grep -q 'stop atlandi' "$ROOT/scripts/pi/dns-host-fallback.sh" \
  || die "C31: fallback rewrite-guard yok"
grep -q 'dns_fallback("ensure")' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  || die "C31: watchdog ensure yok"
grep -q 'rewrite_ok' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  || die "C31: watchdog AGH rewrite wait yok"
grep -q 'agh_force_stopped' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  || die "C31: watchdog force-stop finally yok"
grep -q 'finally:' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  || die "C31: watchdog finally yok"
grep -E '^notify_enabled \|\| exit 0$' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  && die "C31: watchdog Telegram gate (DNS self-heal bagli)"
grep -q 'dns_fallback("stop")' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  && die "C31: watchdog kosulsuz fallback stop (USB deligi)"
grep -q 'timeout 8 command docker' "$health" \
  && die "C31: timeout+command builtin (docker-unresponsive false-positive)"
grep -q 'timeout 8 /usr/bin/docker' "$health" \
  || die "C31: health docker timeout /usr/bin/docker yok"
grep -q 'dns-host-fallback.sh' "$health" || die "C31: health dns-host-fallback yok"
grep -q 'Restart=on-failure' "$ROOT/host/systemd/pi-gateway-dns-fallback.service" \
  || die "C31: fallback Restart=on-failure yok"
grep -q 'TimeoutStartSec=180' "$ROOT/host/systemd/pi-gateway-container-watchdog.service" \
  || die "C31: watchdog TimeoutStartSec 180 yok"
grep -q 'dns_fallback' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  || die "C31: watchdog dns_fallback yok"
grep -q 'TimeoutStartSec=180' "$health_unit" || die "C31: health TimeoutStartSec yok"
grep -q 'timeout 8 docker inspect' "$ROOT/scripts/lib/stack-health.sh" \
  || die "C31: inspect timeout yok"
grep -q '@latest' "$ROOT/config/adguard/filter-lists.json" \
  && die "C31: filter @latest pin yok"
ok "C31 host DNS fallback + pin + docker timeout"

# C32: USB overlay olumu — fallback ONCE recover; compose adguard son
grep -q 'SSD sagliksiz — host DNS fallback' "$hotplug" \
  || die "C32: hotplug SSD-unhealthy fallback yok"
grep -q '_dns_keep_alive' "$hotplug" || die "C32: hotplug _dns_keep_alive yok"
keep_alive_n="$(grep -c '_dns_keep_alive' "$hotplug" || true)"
[[ "${keep_alive_n:-0}" -ge 3 ]] || die "C32: hotplug fallback tek cagri (kopma yolu yok)"
grep -q 'start --wait-die' "$hotplug" \
  && die "C32: hotplug wait-die remount bloğu geri geldi"
grep -q -- '--wait-die' "$ROOT/scripts/pi/dns-host-fallback.sh" \
  || die "C32: dns-host-fallback --wait-die yok"
cmd_start_body="$(awk '/^cmd_start\(/,/^cmd_ensure\(/' "$ROOT/scripts/pi/dns-host-fallback.sh")"
grep -q 'cmd_stop' <<<"$cmd_start_body" \
  && die "C32: cmd_start rewrite-ok stop (USB arm yok)"
grep -q 'docker_overlay_at_risk' "$ROOT/scripts/pi/dns-host-fallback.sh" \
  || die "C32: overlay_at_risk yok (ensure waiter'i oldurur)"
grep -q 'DNS_FALLBACK_BIND_RETRY_SEC' "$ROOT/scripts/lib/dns-dot-proxy.py" \
  || die "C32: dns-dot-proxy bind-wait yok"
grep -q ':53 mesgul' "$ROOT/scripts/lib/dns-dot-proxy.py" \
  || die "C32: dns-dot-proxy EADDRINUSE wait yok"
grep -q 'if name == "adguard" and not rewrite_ok()' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  && die "C32: watchdog inspect-fail rewrite gate (USB arm yok)"
grep -q 'bind_ready' "$ROOT/scripts/lib/dns-dot-proxy.py" \
  || die "C32: dns-dot-proxy bind_ready yok (kismi :53)"
grep -q 'if bound > 0' "$ROOT/scripts/lib/dns-dot-proxy.py" \
  && die "C32: kismi bind (bound > 0) geri geldi"
grep -F '+tcp' "$ROOT/scripts/pi/dns-host-fallback.sh" >/dev/null \
  || die "C32: rewrite TCP yok (UDP fallback kilit)"
grep -q 'gateway-state kapali' "$health" \
  || die "C32: health gateway-state start yok"
grep -q 'rewrite yoksa recover' "$health" \
  || die "C32: health rewrite-fail fallback-before-recover yok"
grep -q 'agh_rewrite_ok()' "$health" || die "C32: health agh_rewrite_ok yok"
grep -q 'AGH API skip' "$health" || die "C32: health filter-0 skip yok"
grep -q '_compose_up_svcs adguard' "$compose_up" \
  || die "C32: recover-compose adguard son asama yok"
grep -q 'grep -vx adguard' "$compose_up" \
  || die "C32: recover-compose adguard-haric up yok"
grep -q 'adguard-haric servis yok' "$compose_up" \
  || die "C32: recover-compose bos pre :53 koruma yok"
grep -q 'docker_cli_ok' "$ROOT/scripts/pi/container-restart-watchdog.sh" \
  || die "C32: watchdog docker_cli_ok yok"
ok "C32 USB :53 keep-alive (hotplug/health/compose/watchdog)"

echo "[test-adversarial] Tum kontroller gecti"
