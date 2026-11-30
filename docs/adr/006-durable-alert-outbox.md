# ADR 006: Durable alert outbox in front of OpenBot

- Date: 2026-11-25
- Status: Accepted

## Context
OpenBot's supported delivery paths execute an agent turn, and its state lives
on the SSD. A `202 Accepted` is not proof that a turn completed. Posting alerts
as messages also attributes them to the user in Jarvis's main chat.

## Options
1. Second, LLM-free push channel (ntfy, Pushover, Telegram).
2. Keep OpenBot as the only channel and make delivery durable.

## Decision
Option 2 (operator choice). Alerts are queued on the SD card (`/var/lib/pi-gateway/notify/outbox`), delivered at least once with delivery polling, coalescing and backoff by `pi-gateway-notify-outbox.timer`.

With `OPENBOT_ALERT_MODE=routine`, the outbox runs the paused **Heimdall
olayları** routine via the loopback Local Scripts API; the run uses its own
thread. A missing routine leaves alerts queued, not posted as user messages.
The API has no routine idempotency key, so retries reconcile a batch marker
against OpenBot's read-only run history before starting a new run. OpenBot has
no receipt for what an individual phone displayed.

## Consequences
Alerts are delayed while OpenBot or the SSD is down. When the Pi itself is
offline, real-time alerts require both a separate observer and an OpenBot host
that does not share the Pi's failure domain. The boot event reports when local
observations resumed, not an independently measured outage duration.
