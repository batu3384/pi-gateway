# ADR 008: C ctype for system services

- Date: 2026-11-25
- Status: Accepted

## Context
The host locale is `tr_TR.UTF-8`. Turkish case folding (I/ı) breaks case-insensitive parsing in system tools; procps `kill -s HUP` fails, so `systemctl reload docker` failed.

## Decision
Services get `LC_CTYPE=C.UTF-8` (systemd `DefaultEnvironment` and the runtime manager environment). Messages stay Turkish; interactive sessions are unchanged.

## Consequences
Reload-based operations work again. Scripts that parse tool output also see deterministic case handling.
