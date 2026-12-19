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
| 12:30 / 19:30 | Spider | 6 platform & Gmail return signal sync (`platform_senkron` checkpoint + `personal-ops.py task-list --owner spider`) |
| 18:30 | Cipher | Career-focused English practice (A0 → B2, spaced repetition, adaptive silence when unanswered → `shared/english_log.md`) |
| 19:00 | Falcon | Incremental evening opportunity & tech radar (delta since 07:00 only; silent via `routine_no_update` if none) |
| 20:30 | Iron | Evening close & Gmail follow-up (`[ ]/[x]`, reminder cancellation, unresolved replies) |
| 21:30 | Spider | Verified job-address enrichment (`routine-check.py spider-addresses`, silent) |
| Sun 20:00 | Iron | Weekly strategic sprint, conversion & email-verified subscription summary (`shared/weekly_plan.md`) |
| on threshold | Jarvis | Outbox to the separate paused Heimdall routine (outbox deterministically logs 1-line summary to `shared/system_health.md`) |
| on demand (paused) | Ultron | Culture & science monograph research and verified A4 PDF publication |

## Ownership & Producer → Consumer Contract

Each specialist owns its domain and private data; cross-agent flow is explicit, read-oriented, and idempotent:

| Producer | Consumer(s) | Channel / Artifact | Boundary |
|----------|-------------|--------------------|----------|
| Falcon | Spider, Iron | `shared/tech_radar.md` | Discovery only; Spider owns applications & eligibility |
| Iron | Spider | `personal-ops.db` (`task_handoffs`, versioned) | Urgent Gmail career/interview handoffs; Iron never writes `spider.db` |
| Spider | Iron, Cipher | `shared/career_pipeline.md`, `execution_runs` | Read-only context for briefing & interview English |
| DijitalÜni | Iron | `personal-ops.db` (`calendar_events`, cross-source deduped academic `tasks`, `obs_dijitaluni_*`) | DijitalÜni owns academic platform/classes/quizzes; single task ID across Gmail & platform |
| Jarvis | Iron | `shared/system_health.md` + `pi-gateway-ops report ...` | Full-system technical observer (`overview`, `fleet`, `routines`, `providers`, `automation`, `resources`, `services`, `incidents`, `deliveries`, `security`, `spider`, `dijitaluni`, `audit`); never takes over specialist work |
| Cipher | Iron | `shared/english_log.md` | Read-only progress summary |
| Ultron | Iron | `shared/culture_library.md` | On-demand research & verified A4 PDF |

### Priority Tiers (`routine-check.py priority-window`)

- **P0:** Live academic classes (Tuesday 13:35–17:15 `Europe/Istanbul`), time-critical quizzes, critical infrastructure alerts.
- **P1:** Interviews, imminent deadlines, urgent Gmail, due reminders.
- **P2:** Normal applications, career signal sync, daily briefings.
- **P3:** Address enrichment, deep analysis, background radar (deferrable during P0 windows or low host RAM).
- **P4:** Rolling archives, maintenance, on-demand monographs.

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
routine events and missing/overdue triggers (exit 10). `sync-fleet-routines.py --check-parity`
and `pi-gateway-ops report routines|audit` also report active routines whose
`projection_agent_routines.instruction` drifted from `orchestration_events`. Resolve
discrepancies in OpenBot, not by editing projection tables. Exporting templates does
not update live workspaces, routines or skills.

Structured execution proof for multi-step agent runs is stored in `personal-ops.db`
(`execution_runs`) via `personal-ops.py record-run --agent ... --workflow ... --status verified|partial|needs_user|uncertain|failed`.

## Optional planning observer

See the [observation runbook](../../docs/how-to/openbot-intel.md). The existing minute
timer evaluates the separate `personal-intel.db` after normal dispatch when enabled.
It does not dispatch decisions, suppress an existing reminder, or change routine
triggers. `shadow_mode` is not a global delivery gate. New specialist skills are
additive and installed separately; do not regenerate live workspaces from templates.
