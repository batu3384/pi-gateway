#!/usr/bin/env bash
# z.ai Coding Plan (Hermes Agent ACP) + Jarvis model zai:glm-5.3 — native OpenBot.
set -euo pipefail
[[ "${1:-}" == "--configure-jarvis-zai" ]] || {
  echo "Explicit provider migration required: --configure-jarvis-zai" >&2
  exit 2
}
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "${SCRIPT_DIR}/../lib/env-file.sh"
# shellcheck source=../lib/openbot-paths.sh
source "${SCRIPT_DIR}/../lib/openbot-paths.sh"
read_remote_dotenv || { echo "HATA: .env" >&2; exit 1; }

STATE_DIR="$(openbot_state_dir)"
DATA_ROOT="$(openbot_data_root)"
DB="${STATE_DIR}/openbot.db"
ZAI_ENV="${OPENBOT_ZAI_ENV:-/mnt/ssd/openbot/zai.env}"
TAVILY_ENV="${OPENBOT_TAVILY_ENV:-/mnt/ssd/openbot/tavily.env}"
HERMES_HOME_DIR="${OPENBOT_HERMES_HOME:-${DATA_ROOT}/hermes}"
HERMES_BIN="${OPENBOT_HERMES_PATH:-${HOME}/.local/bin/hermes}"
JARVIS_MODEL="${JARVIS_HERMES_MODEL:-${JARVIS_OPENCODE_MODEL:-zai:glm-5.3}}"
# Eski opencode önekini (zai-coding-plan/...) hermes formatına (zai:...) çevir
JARVIS_MODEL="${JARVIS_MODEL/#zai-coding-plan\//zai:}"
JARVIS_AGENT_ID="${JARVIS_AGENT_ID:-}"
JARVIS_EFFORT="${JARVIS_REASONING_EFFORT:-medium}"
JARVIS_COMPUTER_USE="${JARVIS_COMPUTER_USE:-false}"
ANTIGRAVITY_MODEL="${OPENBOT_ANTIGRAVITY_MODEL:-gemini-4-hydrogen}"
SYSTEMD_DROP="/etc/systemd/system/openbot.service.d/zai-env.conf"
PROVIDER_DROP="/etc/systemd/system/openbot.service.d/provider-paths.conf"

log() { echo "[openbot-zai-jarvis] $*"; }

[[ -f "$ZAI_ENV" ]] || { log "HATA: $ZAI_ENV yok"; exit 1; }
[[ -x "$HERMES_BIN" ]] || { log "HATA: Hermes CLI yok ($HERMES_BIN)"; exit 1; }
[[ -f "$DB" ]] || { log "HATA: openbot.db yok"; exit 1; }

mkdir -p "$HERMES_HOME_DIR"
if [[ ! -e "${HOME}/.hermes" ]]; then
  ln -sfn "$HERMES_HOME_DIR" "${HOME}/.hermes"
fi

# z.ai + Tavily anahtarlarını Hermes .env dosyasına güvenli biçimde (0600, stdout yok) senkronla
ZAI_ENV="$ZAI_ENV" TAVILY_ENV="$TAVILY_ENV" HERMES_HOME_DIR="$HERMES_HOME_DIR" python3 - <<'PY'
import os
from pathlib import Path

def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out

zai = read_env(Path(os.environ["ZAI_ENV"]))
tav = read_env(Path(os.environ["TAVILY_ENV"]))
key = zai.get("ZHIPU_API_KEY") or zai.get("ZAI_API_KEY") or zai.get("GLM_API_KEY") or ""
if not key:
    raise SystemExit("HATA: zai.env içinde ZHIPU_API_KEY/ZAI_API_KEY/GLM_API_KEY yok")

env_path = Path(os.environ["HERMES_HOME_DIR"]) / ".env"
cur = read_env(env_path)
cur["GLM_API_KEY"] = key
cur["ZAI_API_KEY"] = key
cur["ZHIPU_API_KEY"] = key
cur["GLM_BASE_URL"] = "https://api.z.ai/api/coding/paas/v4"
tkey = tav.get("TAVILY_API_KEY") or ""
if tkey:
    cur["TAVILY_API_KEY"] = tkey

tmp = env_path.with_suffix(".env.tmp")
with open(tmp, "w", encoding="utf-8") as fh:
    for k, v in cur.items():
        fh.write(f"{k}={v}\n")
os.chmod(tmp, 0o600)
os.replace(tmp, env_path)
PY

default_short="${JARVIS_MODEL#zai:}"
HERMES_HOME="$HERMES_HOME_DIR" "$HERMES_BIN" config set model.provider "zai" >/dev/null
HERMES_HOME="$HERMES_HOME_DIR" "$HERMES_BIN" config set model.default "$default_short" >/dev/null
HERMES_HOME="$HERMES_HOME_DIR" "$HERMES_BIN" config set model.base_url "https://api.z.ai/api/coding/paas/v4" >/dev/null
log "Hermes config → provider=zai model=${default_short} (coding/paas/v4)"

if ! grep -q 'source.*zai.env' "${HOME}/.profile" 2>/dev/null; then
  echo "set -a; source ${ZAI_ENV}; set +a" >>"${HOME}/.profile"
fi

sudo mkdir -p /etc/systemd/system/openbot.service.d
sudo tee "$SYSTEMD_DROP" >/dev/null <<EOF
[Service]
EnvironmentFile=-${ZAI_ENV}
EOF
sudo chmod 0644 "$SYSTEMD_DROP"

agy_path="$(grep -E '^Environment=OPENBOT_ANTIGRAVITY_PATH=' "$PROVIDER_DROP" 2>/dev/null | cut -d= -f3- || true)"
if [[ -z "$agy_path" ]]; then
  agy_path="${STATE_DIR}/provider-runtimes/antigravity/linux-arm64/${OPENBOT_ANTIGRAVITY_VERSION:-1.5.12}/bin/antigravity"
fi
sudo tee "$PROVIDER_DROP" >/dev/null <<EOF
[Service]
Environment=OPENBOT_HERMES_PATH=${HERMES_BIN}
Environment=HERMES_HOME=${HERMES_HOME_DIR}
Environment=OPENBOT_ANTIGRAVITY_PATH=${agy_path}
EOF
sudo chmod 0644 "$PROVIDER_DROP"
sudo systemctl daemon-reload
log "systemd drop-ins → $SYSTEMD_DROP + $PROVIDER_DROP"

was_active=false
if systemctl is-active --quiet openbot.service 2>/dev/null; then
  was_active=true
  sudo systemctl stop openbot.service
fi

export DB JARVIS_MODEL JARVIS_AGENT_ID JARVIS_EFFORT JARVIS_COMPUTER_USE ANTIGRAVITY_MODEL
python3 - <<'PY'
import json, os, sqlite3, sys
from datetime import datetime, timezone

db = os.environ["DB"]
model = os.environ["JARVIS_MODEL"]
aid = os.environ.get("JARVIS_AGENT_ID", "").strip()
effort = os.environ.get("JARVIS_EFFORT", "medium")
computer_use = os.environ.get("JARVIS_COMPUTER_USE", "false").strip().lower() == "true"
agy_model = os.environ.get("ANTIGRAVITY_MODEL", "gemini-4-hydrogen")

con = sqlite3.connect(db)
rows = [(r[0], r[1], json.loads(r[2])) for r in con.execute(
    "select agent_id, model, agent_json from projection_agents"
)]
if not rows:
    sys.exit("projection_agents boş")

pick = None
for agent_id, _, aj in rows:
    if aj.get("name") == "Jarvis" or (aid and aj.get("id") == aid):
        pick = (agent_id, aj)
        break
if not pick:
    pick = (rows[0][0], rows[0][2])

agent_id, aj = pick
aj["model"] = model
aj["provider"] = "hermes"
aj["reasoningEffort"] = effort
aj["computerUse"] = computer_use
aj["backupModels"] = {
    "automatic": True,
    "order": [
        {"provider": "hermes", "model": "zai:glm-5-turbo"},
        {"provider": "antigravity", "model": agy_model},
    ],
}
now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
aj["updatedAt"] = now
blob = json.dumps(aj, ensure_ascii=False, separators=(",", ":"))
con.execute(
    "update projection_agents set model=?, agent_json=?, updated_at=? where agent_id=?",
    (model, blob, now, agent_id),
)
con.commit()
print(agent_id, "hermes", model, effort, aj["computerUse"])
PY

if [[ "$was_active" == true ]]; then
  sudo systemctl start openbot.service
  sleep 6
fi

log "Jarvis provider=hermes model=${JARVIS_MODEL} (z.ai key: ${ZAI_ENV})"
