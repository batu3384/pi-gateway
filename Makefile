# Deploy targeting only — never `include`/export whole .env (secrets leak to recipe env).
env_val = $(shell awk -F= -v k='$(1)' '$$1 == k { sub(/^[^=]*=/, ""); print; exit }' .env 2>/dev/null)

ifneq (,$(wildcard .env))
  PI_USER ?= $(call env_val,PI_USER)
  PI_HOST ?= $(call env_val,PI_HOST)
  PI_STATIC_IP ?= $(call env_val,PI_STATIC_IP)
  PI_DEPLOY_HOST ?= $(call env_val,PI_DEPLOY_HOST)
  REMOTE_DIR ?= $(call env_val,REMOTE_DIR)
endif

override PI_USER := $(or $(strip $(PI_USER)),pi)
override REMOTE_DIR := $(or $(strip $(REMOTE_DIR)),/home/$(PI_USER)/pi-gateway)
PI_SSH_HOST ?= $(if $(strip $(PI_DEPLOY_HOST)),$(strip $(PI_DEPLOY_HOST)),$(if $(strip $(PI_HOST)),$(strip $(PI_HOST)),$(strip $(PI_STATIC_IP))))

.DEFAULT_GOAL := help

.PHONY: help setup validate test secrets render deploy deploy-code rollback releases install discover mac-dns mac-dns-clear dns-fallback harden status dns-test test-remote notify-test backup-pull backup-cron backup-restore-drill restore-check verify-data config-drift pi-access pi-open trust-ca tls-certs firewall sync-configs docker-ssd ssd-fsck ssd-fsck-run check-pi-env doctor diagnose-remote diagnose-dns audit-dns remediate-dns suggest-ad-sniper modem-inventory diagnose-video rollout-dns-wait adguard-tune recover-stack chaos-drill tailscale-acl tailscale-dns

help:  ## List the main targets
	@awk -F':.*## ' '/^[a-z][a-z0-9-]*:.*## / {printf "  %-22s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

check-pi-env:
	@test -n "$(PI_SSH_HOST)" || (echo "PI_STATIC_IP or PI_DEPLOY_HOST required — edit .env or run make discover" && exit 1)

test:  ## Validate config, render templates and run all contract tests
	@./scripts/mac/validate.sh

doctor:  ## Check local prerequisites and .env
	@chmod +x scripts/mac/doctor.sh 2>/dev/null || true
	@./scripts/mac/doctor.sh

setup:
	@cp -n .env.example .env 2>/dev/null || true
	@chmod +x scripts/**/*.sh scripts/*.sh 2>/dev/null || true
	@echo "Edit .env then: make doctor && make install"

validate:
	@./scripts/mac/validate.sh

secrets:  ## Generate missing machine secrets in .env
	@./scripts/mac/ensure-secrets.sh

render:  ## Render configs from templates
	@./scripts/mac/render-config.sh

discover:
	@./scripts/mac/discover-remote.sh

deploy:  ## Full deploy (bootstrap, compose, post-deploy, smoke)
	@./scripts/mac/deploy.sh

deploy-code:  ## Code-only deploy (privileged scripts, OpenBot, notify)
	@DEPLOY_MODE=code ./scripts/mac/deploy.sh

# Restore the code snapshot taken before the last deploy (RELEASE=<name> for an older one).
rollback: check-pi-env  ## Restore the code snapshot taken before the last deploy
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/deploy-release.sh" rollback $(RELEASE)'

releases: check-pi-env  ## List code snapshots on the Pi
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/deploy-release.sh" list'

sync-configs:
	@chmod +x scripts/mac/sync-rendered-configs.sh 2>/dev/null || true
	@$(MAKE) render && ./scripts/mac/sync-rendered-configs.sh

verify-data:
	@chmod +x scripts/mac/pre-deploy-check.sh scripts/lib/ensure-data-symlink.sh scripts/pi/ensure-data-symlink.sh 2>/dev/null || true
	@./scripts/mac/pre-deploy-check.sh

install:  ## First install from the Mac
	@./scripts/mac/install.sh

mac-dns:
	@./scripts/mac/setup-dns-fallback.sh
	@./scripts/mac/setup-local-dns.sh

mac-dns-clear:
	@./scripts/mac/setup-dns-fallback.sh clear

dns-fallback:
	@chmod +x scripts/mac/setup-dns-fallback.sh 2>/dev/null || true
	@./scripts/mac/setup-dns-fallback.sh

harden: check-pi-env
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" "REMOTE_DIR='$(REMOTE_DIR)' bash -s" < ./scripts/pi/harden-host.sh

status:
	@chmod +x scripts/mac/status.sh 2>/dev/null || true
	@./scripts/mac/status.sh

dns-test:
	@chmod +x scripts/mac/dns-test.sh 2>/dev/null || true
	@./scripts/mac/dns-test.sh

test-remote: check-pi-env  ## Run health check and smoke test on the Pi
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/health-check.sh" && REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/smoke-test.sh"'

notify-test: check-pi-env  ## Send a test alert through the outbox to OpenBot Jarvis
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/notify-test.sh"'

pi-access:
	@chmod +x scripts/mac/setup-pi-access.sh 2>/dev/null || true
	@./scripts/mac/setup-pi-access.sh

trust-ca:
	@chmod +x scripts/mac/trust-caddy-ca.sh 2>/dev/null || true
	@./scripts/mac/trust-caddy-ca.sh

tls-certs:
	@chmod +x scripts/mac/setup-tls-certs.sh 2>/dev/null || true
	@./scripts/mac/setup-tls-certs.sh

pi-open:
	@proto='$(or $(strip $(call env_val,PANEL_PROTOCOL)),http)'; [ '$(strip $(call env_val,ENABLE_TLS))' = 'true' ] && proto=https; open "$$proto://gateway.$(or $(strip $(call env_val,LAN_DOMAIN)),home)"

backup-pull:  ## Pull the Restic repository to the Mac
	@chmod +x scripts/mac/backup-pull.sh 2>/dev/null || true
	@./scripts/mac/backup-pull.sh

backup-cron:
	@chmod +x scripts/mac/install-backup-cron.sh 2>/dev/null || true
	@./scripts/mac/install-backup-cron.sh

restore-check:  ## Verify Pi and Mac Restic repositories
	@chmod +x scripts/mac/restore-check.sh 2>/dev/null || true
	@./scripts/mac/restore-check.sh both

backup-restore-drill:  ## Restore a snapshot into a temporary directory
	@chmod +x scripts/mac/backup-restore-drill.sh 2>/dev/null || true
	@./scripts/mac/backup-restore-drill.sh

config-drift: check-pi-env
	@chmod +x scripts/mac/config-drift-check.sh 2>/dev/null || true
	@./scripts/mac/config-drift-check.sh

diagnose-remote: check-pi-env
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/diagnose-remote-access.sh"'

diagnose-dns: check-pi-env
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/diagnose-dns-bypass.sh"'

audit-dns: check-pi-env  ## DNS coverage audit
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/audit-dns-coverage.sh"'

remediate-dns: check-pi-env
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/remediate-dns-coverage.sh"'

suggest-ad-sniper: check-pi-env
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/suggest-dns-sniper.sh"'

modem-inventory: check-pi-env
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'sudo systemctl start pi-gateway-modem-inventory.service; rc=$$?; sudo systemctl --no-pager --full status pi-gateway-modem-inventory.service || true; exit $$rc'

diagnose-video: check-pi-env
	@test -n "$(VIDEO_TEST_IP)" || (echo "VIDEO_TEST_IP gerekli (ornek: 192.168.1.x)" && exit 1)
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" VIDEO_TEST_IP="$(VIDEO_TEST_IP)" bash "$(REMOTE_DIR)/scripts/pi/diagnose-video-path.sh"'

rollout-dns-wait: deploy-code
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'chmod +x "$(REMOTE_DIR)/scripts/pi/wait-dns-rollout.sh" && REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/wait-dns-rollout.sh"'

adguard-tune: deploy-code
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'chmod +x "$(REMOTE_DIR)/scripts/lib/dhcp-dns-offer.sh" "$(REMOTE_DIR)/scripts/pi/"*.sh && REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/adguard-tune.sh"'

recover-stack: check-pi-env
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/recover-stack.sh"'

ssd-fsck: deploy-code
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'chmod +x "$(REMOTE_DIR)/scripts/pi/ssd-fsck.sh" "$(REMOTE_DIR)/scripts/pi/repair-adguard-bbolt.sh" && REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/ssd-fsck.sh" --check || true'

ssd-fsck-run: deploy-code
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'chmod +x "$(REMOTE_DIR)/scripts/pi/ssd-fsck.sh" && REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/ssd-fsck.sh" --run --force'

chaos-drill: check-pi-env
	@ssh "$(PI_USER)@$(PI_SSH_HOST)" 'CHAOS_DRY_RUN=true REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/chaos-storage-drill.sh"'

firewall: check-pi-env  ## Re-apply the UFW rules
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/setup-firewall.sh"'

docker-ssd: deploy-code
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/setup-docker-ssd.sh"'

tailscale-acl: check-pi-env
	@chmod +x scripts/pi/setup-tailscale-acl.sh 2>/dev/null || true
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/setup-tailscale-acl.sh"'

# Global NS=Pi 100.x + Override. Requires TAILSCALE_API_KEY=tskey-api-… in Pi .env
tailscale-dns: deploy-code
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'chmod +x "$(REMOTE_DIR)/scripts/pi/setup-tailscale-dns.sh" && REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/setup-tailscale-dns.sh"'
	@ssh -tt "$(PI_USER)@$(PI_SSH_HOST)" 'REMOTE_DIR="$(REMOTE_DIR)" bash "$(REMOTE_DIR)/scripts/pi/setup-tailscale-acl.sh"'
