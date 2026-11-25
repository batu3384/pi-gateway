# Contributing

1. Work on a branch; keep commits small and focused (one concern per commit).
2. Before committing run `make test` (config validation, contract tests, unit tests) and
   `shellcheck -S warning scripts/pi/*.sh scripts/mac/*.sh scripts/lib/*.sh tests/*.sh`.
3. New logic needs a behavioural test in `tests/` (stdlib `unittest`, or a bash test with mocks).
4. Never commit secrets: `.env`, certificates and rendered configs are gitignored; CI runs gitleaks.
5. Deploy only committed code: `make deploy-code` (code) or `make deploy` (full). `make rollback` restores the previous release.
6. Record architectural decisions as ADRs in `docs/adr/`.
7. Documentation is written in English; agent prompts under `config/openbot/` stay in Turkish (they address the operator).
8. The GitHub Wiki is generated from `README.md` and `docs/` (`scripts/sync-wiki.sh`); never edit wiki pages directly.
