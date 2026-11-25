# ADR 009: Images pinned as tag@digest and updated by Dependabot

- Date: 2026-11-25
- Status: Accepted

## Context
Images were pinned by digest only: versions were unreadable and Dependabot (configured for Dockerfiles) never proposed an update; Grafana was two years old.

## Decision
Every compose image uses `name:tag@sha256:…`; Dependabot uses the `docker-compose` ecosystem. Tool images (restic, htpasswd) live in compose under the `tools` profile and scripts resolve them via `scripts/lib/images.sh`. Debian security updates install automatically; the Docker engine stays manual and `live-restore` keeps containers up during engine restarts.

## Consequences
Updates arrive as reviewable PRs. Digests keep deploys reproducible.
