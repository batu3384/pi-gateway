#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"
load_env

require_cmd envsubst python3

[[ -f "$PROJECT_DIR/.env" ]] || die "Missing .env - cp .env.example .env"
[[ -n "${AGH_ADMIN_PASSWORD:-}" ]] || die "Set AGH_ADMIN_PASSWORD in .env"
[[ "${#AGH_ADMIN_PASSWORD}" -ge 12 ]] || die "AGH_ADMIN_PASSWORD must be at least 12 chars"

# TLS fail-closed (LAN partial trust). Escape: WEAK_TLS_OK=yes
if [[ "${ENABLE_TLS:-true}" != "true" ]]; then
  if [[ "${WEAK_TLS_OK:-}" == "yes" ]]; then
    log "WARN: ENABLE_TLS=false (WEAK_TLS_OK=yes) — HTTP panel passwords"
  else
    die "ENABLE_TLS=true required (or WEAK_TLS_OK=yes). Run: make tls-certs"
  fi
fi

if [[ -z "${PI_STATIC_IP:-}" ]]; then
  log "WARN: PI_STATIC_IP not set. Run ./scripts/mac/discover-remote.sh when Pi is online"
fi

# TIF Full (aggressive) needs >2 GB free for AdGuard; opt in explicitly.
if [[ "${ADGUARD_FILTER_PROFILE:-balanced}" == "aggressive" && "${ADGUARD_ALLOW_AGGRESSIVE:-false}" != "true" ]]; then
  die "ADGUARD_FILTER_PROFILE=aggressive requires ADGUARD_ALLOW_AGGRESSIVE=true (RAM); use balanced"
fi

"$SCRIPT_DIR/render-config.sh"

chmod +x "$SCRIPT_DIR/validate-stack-health.sh" 2>/dev/null || true
"$SCRIPT_DIR/validate-stack-health.sh"
chmod +x "$SCRIPT_DIR/validate-public-repo.sh" 2>/dev/null || true
"$SCRIPT_DIR/validate-public-repo.sh"
chmod +x "$SCRIPT_DIR/validate-ssd-root-contract.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/validate-ssd-root-contract.sh" ]]; then
  "$SCRIPT_DIR/validate-ssd-root-contract.sh"
fi
chmod +x "$SCRIPT_DIR/validate-recovery-contract.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/validate-recovery-contract.sh" ]]; then
  "$SCRIPT_DIR/validate-recovery-contract.sh"
fi
chmod +x "$SCRIPT_DIR/validate-hybrid-contract.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/validate-hybrid-contract.sh" ]]; then
  "$SCRIPT_DIR/validate-hybrid-contract.sh"
fi
chmod +x "$SCRIPT_DIR/test-smoke-contract.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-smoke-contract.sh" ]]; then
  "$SCRIPT_DIR/test-smoke-contract.sh"
fi
chmod +x "$SCRIPT_DIR/test-dns-blocking-contract.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-dns-blocking-contract.sh" ]]; then
  "$SCRIPT_DIR/test-dns-blocking-contract.sh"
fi
chmod +x "$SCRIPT_DIR/test-adversarial-fixes.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-adversarial-fixes.sh" ]]; then
  "$SCRIPT_DIR/test-adversarial-fixes.sh"
fi
chmod +x "$SCRIPT_DIR/test-ops-report-contract.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-ops-report-contract.sh" ]]; then
  "$SCRIPT_DIR/test-ops-report-contract.sh"
fi
chmod +x "$SCRIPT_DIR/test-home-ops-phase1.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-home-ops-phase1.sh" ]]; then
  "$SCRIPT_DIR/test-home-ops-phase1.sh"
fi
chmod +x "$SCRIPT_DIR/test-ssd-fsm.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-ssd-fsm.sh" ]]; then
  "$SCRIPT_DIR/test-ssd-fsm.sh"
fi
chmod +x "$SCRIPT_DIR/test-roadmap-path-a.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-roadmap-path-a.sh" ]]; then
  "$SCRIPT_DIR/test-roadmap-path-a.sh"
fi
chmod +x "$SCRIPT_DIR/test-homepage-unified-login.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-homepage-unified-login.sh" ]]; then
  "$SCRIPT_DIR/test-homepage-unified-login.sh"
fi
chmod +x "$SCRIPT_DIR/test-path-b-visibility.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-path-b-visibility.sh" ]]; then
  "$SCRIPT_DIR/test-path-b-visibility.sh"
fi
chmod +x "$SCRIPT_DIR/test-ssd-chaos.sh" 2>/dev/null || true
if [[ -f "$SCRIPT_DIR/test-ssd-chaos.sh" ]]; then
  "$SCRIPT_DIR/test-ssd-chaos.sh"
fi

# Mac: docker compose plugin yoksa docker-compose; CI'da zorunlu, lokal Mac'te Docker yoksa uyar (Pi/CI dogrular)
compose_config() {
  local yml="$PROJECT_DIR/compose/docker-compose.yml"
  local envf="$PROJECT_DIR/.env"
  local -a prof=(--profile caddy --profile gatus --profile dozzle --profile netalert --profile crowdsec --profile monitoring --profile grafana)
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    docker compose -f "$yml" --env-file "$envf" "${prof[@]}" config -q
    log "docker-compose validation: OK"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose -f "$yml" --env-file "$envf" "${prof[@]}" config -q
    log "docker-compose validation: OK"
  elif [[ "${CI:-false}" == "true" ]]; then
    die "docker compose / docker-compose yok (CI zorunlu)"
  else
    python3 - "$yml" <<'PY'
import sys
from pathlib import Path
text = Path(sys.argv[1]).read_text(encoding="utf-8")
if "\t" in text:
    raise SystemExit("docker-compose.yml tab karakteri iceriyor")
try:
    import yaml  # type: ignore
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
        raise SystemExit("docker-compose.yml services blogu gecersiz")
except ImportError:
    if "services:" not in text:
        raise SystemExit("docker-compose.yml services blogu yok")
PY
    log "WARN: lokal docker yok — compose temel kontrol OK (tam config Pi/CI dogrular)"
  fi
}
compose_config

for f in \
  "$PROJECT_DIR/config/adguard/AdGuardHome.yaml" \
  "$PROJECT_DIR/config/adguard/user-rules.txt" \
  "$PROJECT_DIR/config/adguard/filter-lists.json" \
  "$PROJECT_DIR/config/glance/glance.yml" \
  "$PROJECT_DIR/config/unbound/unbound.conf"; do
  [[ -f "$f" ]] || die "Missing rendered file: $f"
done
if [[ "${ENABLE_GATUS:-true}" == "true" ]]; then
  [[ -s "$PROJECT_DIR/config/gatus/config.yaml" ]] || die "Missing rendered Gatus config"
fi
grep -q '__FILTER_LISTS_YAML__' "$PROJECT_DIR/config/adguard/AdGuardHome.yaml.template" \
  || die "AdGuard template __FILTER_LISTS_YAML__ marker yok"
grep -q '__FILTER_LISTS_YAML__' "$PROJECT_DIR/config/adguard/AdGuardHome.yaml" \
  && die "Rendered AdGuardHome.yaml filtre placeholder kaldi — make render"
grep -q '\-\-fix-light' "$PROJECT_DIR/scripts/pi/ensure-adguard-blocking.sh" \
  || die "ensure-adguard-blocking --fix-light yok"
grep -q '\-\-fix-light' "$PROJECT_DIR/scripts/pi/health-check.sh" \
  || die "health-check adguard light heal yok"

if grep -Eq '^[[:space:]]+site:' "$PROJECT_DIR/config/glance/glance.yml.template"; then
  die "Glance template invalid site: key (causes v0.8.8 SIGSEGV)"
fi

python3 - "$PROJECT_DIR" <<'PY' || die "Privileged script closure veya systemd unit dogrulama eksigi"
import re
import sys
from collections import deque
from pathlib import Path

root = Path(sys.argv[1])
priv_text = (root / "scripts/pi/install-privileged-scripts.sh").read_text(encoding="utf-8")
m = re.search(r"SCRIPTS=\((.*?)\n\)", priv_text, re.S)
if not m:
    print("install-privileged-scripts.sh SCRIPTS=() yok", file=sys.stderr)
    raise SystemExit(1)
installed = set(re.findall(r"(scripts/(?:pi|lib)/[A-Za-z0-9_.-]+)", m.group(1)))

# 1. Systemd unit static checks + collect all /usr/local/lib/pi-gateway entrypoints
systemd_errors = []
queue: deque[str] = deque()
seen_roots: set[str] = set()
for unit in sorted((root / "host/systemd").glob("*.service")):
    utext = unit.read_text(encoding="utf-8")
    is_oneshot = bool(re.search(r"^Type=oneshot\b", utext, re.M))
    restart_m = re.search(r"^Restart=(\S+)", utext, re.M)
    if is_oneshot and restart_m and restart_m.group(1) != "no":
        systemd_errors.append(f"{unit.name}: Type=oneshot + Restart={restart_m.group(1)} gecersiz")
    for rel in re.findall(r"/usr/local/lib/pi-gateway/(scripts/(?:pi|lib)/[A-Za-z0-9_.-]+)", utext):
        if rel not in seen_roots:
            seen_roots.add(rel)
            queue.append(rel)
            if rel not in installed:
                systemd_errors.append(f"{unit.name} -> {rel} install-privileged-scripts.sh icinde yok")

for rel in (
    "scripts/pi/health-check.sh",
    "scripts/pi/recover-readonly-root.sh",
    "scripts/pi/recover-stack.sh",
    "scripts/pi/recover-compose-up.sh",
    "scripts/pi/ssd-hotplug-handler.sh",
    "scripts/pi/sync-modem-inventory.sh",
    "scripts/pi/setup-ssd-data.sh",
):
    if rel not in seen_roots:
        seen_roots.add(rel)
        queue.append(rel)

# 2. Full transitive closure over SCRIPT_DIR / self_dir references
ref_re = re.compile(r"\$\{?(?:SCRIPT_DIR|self_dir)\}?/(\.\./(?:lib|pi)/)?([A-Za-z0-9_.-]+\.(?:sh|py))")
visited: set[str] = set()
missing: list[str] = []
while queue:
    rel = queue.popleft()
    if rel in visited or not (root / rel).is_file():
        continue
    visited.add(rel)
    parent_is_lib = rel.startswith("scripts/lib/")
    text = (root / rel).read_text(encoding="utf-8")
    for line in text.splitlines():
        s = line.lstrip()
        if s.startswith("#"):
            continue
        for prefix, name in ref_re.findall(line):
            if prefix == "../lib/":
                target = f"scripts/lib/{name}"
            elif prefix == "../pi/":
                target = f"scripts/pi/{name}"
            else:
                target = f"scripts/{'lib' if parent_is_lib else 'pi'}/{name}"
            if (root / target).is_file():
                if target not in installed:
                    missing.append(f"{rel} -> {target}")
                elif target not in visited:
                    queue.append(target)

if systemd_errors:
    print("Systemd unit hatalari:", *systemd_errors, sep="\n  ", file=sys.stderr)
if missing:
    print("install-privileged-scripts.sh transitive eksik:", *sorted(set(missing)), sep="\n  ", file=sys.stderr)
if systemd_errors or missing:
    raise SystemExit(1)
PY

python3 "$PROJECT_DIR/scripts/lib/sync-adguard-clients.py" --self-check
bash "$PROJECT_DIR/scripts/pi/isp-speedtest.sh" --self-check

# Behavioural unit tests (stdlib only) — run once and surface first failure immediately.
python3 -m unittest discover -s "$PROJECT_DIR/tests" -p 'test_*.py' \
  || die "python unit tests failed"
bash "$PROJECT_DIR/tests/test_systemd_units.sh" || die "systemd unit render test failed"

log "Validation passed"
