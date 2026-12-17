#!/usr/bin/env bash
# Render examples in a new directory; never migrate live OpenBot data.
set -euo pipefail
if [[ "$#" != 2 || "$1" != --export ]]; then
  echo "Usage: $0 --export NEW_DIRECTORY (templates only)" >&2
  exit 2
fi
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "${SCRIPT_DIR}/../lib/env-file.sh" ]]; then
  # shellcheck source=../lib/env-file.sh
  source "${SCRIPT_DIR}/../lib/env-file.sh"
  read_remote_dotenv || true
fi
FLEET="$2"
: "${OPENBOT_OWNER_NAME:?OPENBOT_OWNER_NAME missing in .env}"
umask 077
mkdir -- "$FLEET"

mkdir -p \
  "$FLEET/shared" "$FLEET/shared/archive" \
  "$FLEET/jarvis" "$FLEET/falcon" "$FLEET/spider" "$FLEET/spider/reports" \
  "$FLEET/ultron" "$FLEET/ultron/output" "$FLEET/cipher" "$FLEET/iron"

if [[ ! -f "$FLEET/shared/user_profile.md" && -f "${REMOTE_DIR}/config/openbot/fleet/user-profile.md.template" ]]; then
  install -m 0644 "${REMOTE_DIR}/config/openbot/fleet/user-profile.md.template" "$FLEET/shared/user_profile.md"
fi

write_shared() {
  local name="$1" owner="$2" readers="$3"
  local path="$FLEET/shared/$name"
  [[ -f "$path" ]] && return 0
  cat >"$path" <<EOF
# ${name}

Yazıcı: ${owner}
Okur: ${readers}

Henüz kayıt yok.
EOF
}

write_shared system_health.md Jarvis "kullanıcı"
write_shared tech_radar.md Falcon "Spider, Ultron"
write_shared career_pipeline.md Spider "Cipher, Iron"
write_shared culture_library.md Ultron "Cipher, Iron"
write_shared english_log.md Cipher Iron
write_shared weekly_plan.md Iron "Spider, Ultron, Cipher"

for name in jarvis falcon spider ultron cipher iron; do
  ln -sfn ../shared "$FLEET/$name/shared"
done

render_prompt() {
  sed -e "s|__REMOTE_DIR__|${REMOTE_DIR}|g" -e "s|__OWNER_NAME__|${OPENBOT_OWNER_NAME}|g" "$1"
}

install_agents() {
  local name="$1" src="$2" rendered
  rendered="$(mktemp)"
  render_prompt "$src" >"$rendered"
  install -m 0644 "$rendered" "$FLEET/$name/AGENTS.md"
  rm -f "$rendered"
  ln -sfn AGENTS.md "$FLEET/$name/SOUL.md"
}
install_agents jarvis "${REMOTE_DIR}/config/openbot/fleet/jarvis.md"
for name in falcon spider ultron cipher iron; do
  install_agents "$name" "${REMOTE_DIR}/config/openbot/fleet/${name}.md"
done

install_skill() {
  local agent="$1" skill="$2" src="$3"
  [[ -f "$src" ]] || return 0
  local rendered
  rendered="$(mktemp)"
  render_prompt "$src" >"$rendered"
  mkdir -p "$FLEET/$agent/.agents/skills/$skill" "$FLEET/$agent/.claude/skills/$skill"
  install -m 0644 "$rendered" "$FLEET/$agent/.agents/skills/$skill/SKILL.md"
  install -m 0644 "$rendered" "$FLEET/$agent/.claude/skills/$skill/SKILL.md"
  rm -f "$rendered"
}
install_skill jarvis heimdall-alert "${REMOTE_DIR}/config/openbot/fleet/skills/heimdall-alert/SKILL.md"
install_skill jarvis tavily-research "${REMOTE_DIR}/config/openbot/fleet/skills/tavily-research/SKILL.md"
install_skill falcon news-radar "${REMOTE_DIR}/config/openbot/fleet/skills/news-radar/SKILL.md"
install_skill spider career-scan "${REMOTE_DIR}/config/openbot/fleet/skills/career-scan/SKILL.md"
install_skill ultron culture-file "${REMOTE_DIR}/config/openbot/fleet/skills/culture-file/SKILL.md"
install_skill cipher english-coach "${REMOTE_DIR}/config/openbot/fleet/skills/english-coach/SKILL.md"
install_skill iron day-plan "${REMOTE_DIR}/config/openbot/fleet/skills/day-plan/SKILL.md"
install_skill iron gmail-triage "${REMOTE_DIR}/config/openbot/fleet/skills/gmail-triage/SKILL.md"
for skill in dns backup ssd recover menu pi-gateway-ops; do
  install_skill jarvis "$skill" "${REMOTE_DIR}/config/openbot/fleet/skills/${skill}/SKILL.md"
done
if [[ ! -f "$FLEET/spider/profile.md" ]]; then
  install -m 0644 "${REMOTE_DIR}/config/openbot/fleet/spider-profile.md" "$FLEET/spider/profile.md"
fi
cat >"$FLEET/shared/READERS.md" <<'EOF'
# Paylaşılan dosyalar (Filo SSOT & Rolling Şema)

Tek yazıcı. Başkası yalnız okur. Açık işleri ve kullanıcı belgelerini otomatik arşivleme.

- `user_profile.md` — Ortak kullanıcı profili (tüm ajanlar salt okunur)
- `system_health.md` — Yazıcı: Jarvis · Okur: Iron, kullanıcı (tarihli sağlık + 7g trend kartları)
- `tech_radar.md` — Yazıcı: Falcon · Okur: Spider, Ultron, Iron (tarihli 1–3 madde özet + link)
- `career_pipeline.md` — Yazıcı: Spider · Okur: Iron, Cipher (`[open|applied|closed]` tablo)
- `culture_library.md` — Yazıcı: Ultron · Okur: Iron, Cipher (tarih, konu, 2 cümle tez + PDF yolu)
- `english_log.md` — Yazıcı: Cipher · Okur: Iron (Spaced Repetition tablosu: Tarih, Seviye, Kalıp, Takılınan, Tekrar, Durum)
- `weekly_plan.md` — Yazıcı: Iron · Okur: Spider, Ultron, Cipher, Jarvis (haftalık sprint + `[ ]/[x]` odak bloğu)
EOF
