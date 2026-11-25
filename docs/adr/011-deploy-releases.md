# ADR 011: Traceable deploys with release snapshots

- Date: 2026-11-25
- Status: Accepted

## Context
Deploys rsynced into the live directory from any working tree; there was no record of the running version and no rollback. Some make targets synced hand-picked files.

## Decision
Deploys refuse a dirty tree (`ALLOW_DIRTY_DEPLOY=1` overrides) and record the commit in `/var/lib/pi-gateway/deployed-version`. Before each rsync the Pi snapshots its code tree (hardlinked, last five kept); `make rollback` restores one. One rsync filter (`scripts/lib/deploy-rsync.filter`) protects Pi-local state for deploy, snapshot and rollback. Targets that need code changes run `deploy-code` first.

## Consequences
Rollback is one command. Pi-local state (`.env`, data, rendered configs) is never part of a release.
