# ADR 006: Durable alert outbox in front of OpenBot

- Date: 2026-11-25
- Status: Accepted

## Context
OpenBot's automation API only accepts messages that start an LLM turn, and its state lives on the SSD. A "202 accepted" alert could still be lost (provider outage, SSD loss); this happened during the 2026-11-21 SSD incident.

## Options
1. Second, LLM-free push channel (ntfy, Pushover, Telegram).
2. Keep OpenBot as the only channel and make delivery durable.

## Decision
Option 2 (operator choice). Alerts are queued on the SD card (`/var/lib/pi-gateway/notify/outbox`), delivered at least once with delivery polling, coalescing and backoff by `pi-gateway-notify-outbox.timer`.

## Consequences
Alerts are no longer lost silently, but they are delayed while OpenBot or the SSD is down. A dead Pi still cannot alert anyone; an external heartbeat would be needed for that.
