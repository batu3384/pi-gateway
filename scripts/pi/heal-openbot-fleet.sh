#!/usr/bin/env bash
# Compatibility entry point: never rewrite agent preferences or restart the service.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$SCRIPT_DIR/verify-openbot-fleet.sh"
