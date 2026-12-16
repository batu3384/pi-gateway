# OpenBot fleet — native server and routines

Install:

```bash
bash ~/pi-gateway/scripts/pi/setup-openbot-native-server.sh
# if needed: sudo openbot login
```

Service: `openbot.service`, server name **Heimdall**, sandboxed
(`openbot.service.d/50-pi-gateway-sandbox.conf`; privileged work only through
`pi-gateway-ops`).

OpenBot owns providers, fallback order, schedules, IDs, prompts, memories and workspaces.
The following are optional examples, not deployment requirements. Export templates
with `setup-openbot-fleet.sh --export NEW_DIRECTORY`; compare them manually before
adopting a change. The scripts never import this export into a live fleet.

| Time | Agent | Task |
|------|-------|------|
| every 2 min | watchdog (no LLM) | Containers, memory, temperature, throttling, OpenBot metrics and recent routine errors |
| 07:30 | Falcon | Morning news (up to three items → `shared/tech_radar.md`) |
| 07:45 | Spider | Career and training scan (`profile.md` + `user_profile.md` → `shared/career_pipeline.md`) |
| 08:00 | Jarvis | Morning system summary (`pi-gateway-ops brief`: snapshot + 7-day VictoriaMetrics trend + 24 h fleet → `shared/system_health.md`) |
| 08:15 | Iron | Morning strategic briefing (fresh `shared/` outputs → one big rock + at most two tasks → `shared/weekly_plan.md`) |
| on threshold | Jarvis | Outbox to the separate paused Heimdall routine |
| 13:00 | Cipher | English practice (A0 → B2, spaced repetition in `shared/english_log.md`) |
| 19:00 | Falcon | Evening news (no repeats from the morning → `shared/tech_radar.md`) |
| Tue 20:30 | Ultron | Select five independent stories and validate sources |
| Sat 18:00 | Ultron | Publish verified A4 issue once |
| 21:45 | Iron | Evening close and debottlenecking (`[ ]/[x]` + root cause) |
| Sun 20:00 | Iron | Weekly strategic sprint plan (`shared/weekly_plan.md`) |

Shared profile: `shared/user_profile.md` (template
`config/openbot/fleet/user-profile.md.template`; personal details live only on the Pi).
The watchdog never rotates personal documents. Compare the fleet and OpenBot
shared directories before choosing the canonical writer. `--check` compares
optional examples; `--check-alert` checks the isolated host alert routine.
Only `--apply-alert` writes and requires explicit opt-in. See
[operations](../../docs/how-to/operations.md#notifications).
