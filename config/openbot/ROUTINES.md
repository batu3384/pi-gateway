# OpenBot fleet — native server and routines

Install:

```bash
bash ~/pi-gateway/scripts/pi/setup-openbot-native-server.sh
# if needed: sudo openbot login
```

Service: `openbot.service`, server name **Heimdall**, sandboxed
(`openbot.service.d/50-pi-gateway-sandbox.conf`; privileged work only through
`pi-gateway-ops`).

- **Jarvis:** `hermes` / `zai:glm-5.3` (`medium`, `computerUse=false`) + Tavily;
  automatic fallbacks `hermes/zai:glm-5-turbo` → `antigravity/gemini-4-hydrogen`.
- **Falcon, Spider, Ultron, Cipher, Iron:** `hermes` (`zai:glm-5.3` / `zai:glm-5.3-flash`) or `antigravity` (`gemini-4-hydrogen`);
  cross-provider automatic fallbacks (`hermes` ↔ `antigravity`).

Fleet (`setup-openbot-fleet.sh`, data in `/mnt/ssd/openbot-native/fleet`, ten routines
kept in sync by `sync-fleet-routines.py`). Agent prompts and routine texts are in
Turkish because they address the operator.

| Time | Agent | Task |
|------|-------|------|
| every 5 min | watchdog (no LLM) | Containers, DNS `:53`, 75 °C, 350 MB RAM, disk 85 %, OOM, failed systemd units, failed OpenBot routines in the last 20 min; daily `shared/` rotation |
| 07:30 | Falcon | Morning news (5–8 items → `shared/tech_radar.md`) |
| 07:45 | Spider | Career and training scan (`profile.md` + `user_profile.md` → `shared/career_pipeline.md`) |
| 08:00 | Jarvis | Morning system summary (`pi-gateway-ops brief`: snapshot + 7-day VictoriaMetrics trend + 24 h fleet → `shared/system_health.md`) |
| 08:15 | Iron | Morning strategic briefing (fresh `shared/` outputs → one big rock + at most two tasks → `shared/weekly_plan.md`) |
| on threshold | Jarvis | Host alerts from the outbox (chat message) |
| 13:00 | Cipher | English practice (A0 → B2, spaced repetition in `shared/english_log.md`) |
| 19:00 | Falcon | Evening news (no repeats from the morning → `shared/tech_radar.md`) |
| Tue 20:30 | Ultron | Culture monograph (Tuesday; `render-ultron-pdf.sh` A4 PDF → `shared/culture_library.md`) |
| Sat 18:00 | Ultron | Culture monograph (Saturday) |
| 21:45 | Iron | Evening close and debottlenecking (`[ ]/[x]` + root cause) |
| Sun 20:00 | Iron | Weekly strategic sprint plan (`shared/weekly_plan.md`) |

Shared profile: `shared/user_profile.md` (template
`config/openbot/fleet/user-profile.md.template`; personal details live only on the Pi).
Long `shared/*.md` files are moved to `shared/archive/YYYY-MM/` by
`fleet-shared-rotate.sh`. The operator's name comes from `OPENBOT_OWNER_NAME`.

Retired Jarvis bulletins and old routine names are deactivated by
`sync-fleet-routines.py` (`--check` verifies zero drift).

Alerts: `NOTIFY_BACKEND=openbot` → SD outbox → `jarvis-send.sh --wait` (mobile push when
the turn finishes). Live check:
`FLEET_VERIFY_LIVE_ALERT=true bash scripts/pi/verify-openbot-fleet.sh`.
