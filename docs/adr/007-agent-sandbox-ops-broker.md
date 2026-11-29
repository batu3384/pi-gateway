# ADR 007: Sandboxed agents and an allowlisted ops broker

- Date: 2026-11-25
- Status: Accepted

## Context
The OpenBot agents ran as a user with passwordless sudo and Docker access while reading untrusted input (DHCP device names, web pages). Prompt text was the only barrier between prompt injection and root.

## Options
1. Separate unprivileged user for OpenBot.
2. Same user, systemd sandbox plus a root broker with a fixed command list.
3. Input sanitizing only.

## Decision
Option 2. `openbot.service` runs with `NoNewPrivileges`, no Docker socket and no access to the repository or `.env`; state directories are read-only. Privileged work goes through `pi-gateway-ops` (socket-activated, per-request, allowlisted, no shell).

## Consequences
An injected prompt can no longer become root. Repairs are limited to the broker's command list; anything else is applied by the operator from the Mac.
