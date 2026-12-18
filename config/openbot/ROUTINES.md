# OpenBot fleet — native server and routines

Install:

```bash
bash ~/pi-gateway/scripts/pi/setup-openbot-native-server.sh
# if needed: sudo openbot login
```

Service: `openbot.service`, server name **Heimdall**, sandboxed
(`openbot.service.d/50-pi-gateway-sandbox.conf`; privileged work only through
`pi-gateway-ops`).

Central personal operations store: `/mnt/ssd/openbot-native/OpenBot/Shared/Data/personal-ops.db`
managed via `/usr/local/lib/pi-gateway/scripts/lib/personal-ops.py` (stdlib SQLite, WAL,
backed up online by `recovery-sqlite.py` / Restic).

| Time | Agent / Service | Task |
|------|-----------------|------|
| every minute | `pi-personal-reminders.timer` | Queue due reminders to Iron and urgent career handoffs to Spider with receipt checks; zero agent calls when idle |
| every 2 min | `pi-fleet-watchdog.timer` (no LLM) | Lightweight containers, memory/swap, temp, throttling, Devin DB schema read, Vaultwarden cert (6h cached), OpenBot metrics and routine errors |
| 04:15 daily | `pi-fleet-maintenance.timer` (no LLM) | Deep `PRAGMA quick_check(1)` on Devin `sessions.db`, shared `.md` rolling archive and stale SSD `tmp` pruning (serialized with backup lock) |
| 07:00 | Falcon | Selective opportunity & tech radar (certs, scholarships, Pi/OpenBot/AI → `shared/tech_radar.md`, silent if none) |
| 07:30 | Spider | Career, conversion & training scan (`profile.md` + `tech_radar.md` + `personal-ops.py` → `shared/career_pipeline.md`) |
| 08:00 | Jarvis | Quiet morning system & Gmail-sync health check (`pi-gateway-ops brief` → `shared/system_health.md`, silent when healthy) |
| 08:30 | Iron | Unified personal executive briefing (Gmail read-only MCP triage + `personal-ops.py brief` + `shared/` → `shared/weekly_plan.md`) |
| 12:30 | Iron | Midday critical check (urgent Gmail, due reminders, calendar conflicts only; silent if none) |
| class hours | DijitalÜni | Academic live classes, quizzes, announcements and protected university Gmail flow |
| 18:30 | Cipher | Career-focused English practice (A0 → B2, spaced repetition, adaptive silence when unanswered → `shared/english_log.md`) |
| 20:30 | Iron | Evening close & Gmail follow-up (`[ ]/[x]`, reminder cancellation, unresolved replies) |
| 21:30 | Spider | Verified job-address enrichment (silent) |
| Sun 20:00 | Iron | Weekly strategic sprint, conversion & email-verified subscription summary (`shared/weekly_plan.md`) |
| on threshold | Jarvis | Outbox to the separate paused Heimdall routine |
| on demand (paused) | Ultron | Culture & science monograph research and verified A4 PDF publication |
| paused | Falcon evening | Generic evening news retired in favor of selective 07:00 radar |

Shared profile: `shared/user_profile.md` (template
`config/openbot/fleet/user-profile.md.template`; personal details live only on the Pi).
The watchdog never rotates personal documents. `--check` compares optional examples;
`--check-alert` checks the isolated host alert routine; only `--apply-alert` writes and
requires explicit opt-in. See [operations](../../docs/how-to/operations.md#notifications).

## Personal operations rollout

Before upgrading, verify a Restic snapshot containing `personal-ops.db`. Stop if the
database is unexpectedly absent; do not replace missing production data with `init`.
With the user's approval, run `init` on the existing database as its owner before
enabling dispatch. It adds task history, pending Gmail IDs and reminder receipts.
The installer enables the minute timer only when the database already exists.
An enabled timer makes this database mandatory for backups. For a new installation,
enable the timer after initialization. Check that Iron is uniquely named and available.

`due-reminders` is read-only. Replace old noon instructions that use `--mark-reminded`
via OpenBot before rollout. Only the service runs `dispatch-reminders`. A completed
OpenBot delivery with a nonempty answer is not proof of phone delivery or reading.
The worker handles one eligible slot per tick; inspect `sync-health` for backlog.
Never start a real delivery as a smoke test without user confirmation.

`sync-health` exits 2 for an uninitialized Gmail MCP scan, stale (>16h) or failed channels.
Prometheus `pi_personal_ops_gmail_ok` uses the same freshness window so stale scans are never reported healthy.

`sync-fleet-routines.py --check-runtime` reports duplicate active names, missing
routine events and missing/overdue triggers (exit 10). Resolve discrepancies in
OpenBot, not by editing projection tables. Exporting templates does not update
live workspaces, routines or skills.
