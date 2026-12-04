#!/usr/bin/env bash
#
# One-command update for the central server: pulls the latest code,
# reinstalls dependencies if they changed, and restarts the gpm-central
# systemd service (if it's set up). Run this from anywhere -- it `cd`s to
# the directory this script itself lives in first.
#
# Usage:
#   ./update.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

VENV_DIR="${SCRIPT_DIR}/.venv"
SERVICE_NAME="gpm-central"

if [[ ! -d "${VENV_DIR}" ]]; then
  echo "error: no .venv/ found in ${SCRIPT_DIR} -- run the first-time setup in DEPLOYMENT.md first" >&2
  exit 1
fi

echo "pulling latest code..."
# --ff-only: refuse rather than silently merge/rebase if local history has
# diverged (e.g. someone edited a file directly on the server) -- that
# needs a human to look at it, not an automatic merge.
git pull --ff-only

echo "installing/updating dependencies..."
"${VENV_DIR}/bin/pip" install -q -r server/requirements.txt

if systemctl list-unit-files "${SERVICE_NAME}.service" &>/dev/null \
   && systemctl is-enabled --quiet "${SERVICE_NAME}.service" 2>/dev/null; then
  echo "restarting ${SERVICE_NAME}.service..."
  sudo systemctl restart "${SERVICE_NAME}.service"
  sudo systemctl --no-pager status "${SERVICE_NAME}.service"
else
  echo "note: ${SERVICE_NAME}.service is not set up (see DEPLOYMENT.md section 1.1)."
  echo "If you're running uvicorn in the foreground, stop it (Ctrl+C) and start it again to pick up the new code."
fi

echo "update complete."
