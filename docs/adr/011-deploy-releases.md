# ADR 011: Traceable deploys with release snapshots

- Date: 2026-11-25
- Status: Accepted

## Context
Deploys rsynced into the live directory from any working tree; there was no record of the running version and no rollback. Some make targets synced hand-picked files.

## Decision
Deploys refuse a dirty tree (`ALLOW_DIRTY_DEPLOY=1` overrides) and stage only
Git-tracked inputs. `deploy-attempted` is written before rsync; `deployed-version`
is replaced only after post-deploy and smoke checks pass. An existing installation
must have a successful pre-deploy snapshot. Snapshots reuse unchanged files with
hardlinks; old snapshots are retired separately, not deleted by deploy.

## Consequences
The current release tool and deploy filter are retained when rolling back an
older snapshot, so a rollback cannot remove the current secret boundary.
Pi-local data, rendered configuration, and credentials are not code rollback
inputs. Use the recovery procedure for application data and the certificate
installation procedure for TLS files.
