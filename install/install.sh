#!/usr/bin/env bash
#
# One-click bootstrap: turns a bare Ubuntu 22.04 server into a
# gost-proxy-manager managed node.
#
# Usage:
#   sudo ./install.sh --central-url https://control.example.com --token <register-token>
#
# Steps performed:
#   1. Verify running as root.
#   2. Install python3/curl/tar via apt only if missing (idempotent).
#   3. Download the pinned gost v3 linux-amd64 release binary and install
#      it to /usr/local/bin/gost.
#   4. Download the agent bundle from
#      ${CENTRAL_URL}/install/agent-bundle.tar.gz (served by the central
#      server -- see Task 15) and extract it to /opt/gost-agent. The
#      bundle is assumed to contain a top-level gost_agent/ package
#      directory, matching agent/gost_agent/ in this repo, so that
#      /opt/gost-agent/gost_agent/main.py exists after extraction.
#   5. Write /etc/gost-agent/env (mode 600) with the central URL and
#      register-token as GOST_AGENT_* environment variables.
#   6. Install the gost.service and gost-agent.service systemd units from
#      templates/ (shipped alongside this script), reload systemd, and
#      enable+start both services.
#
# NOTE: the gost v3 runtime API/metrics flag names used here
# (-api/-metrics) are a best-effort guess, not yet verified against the
# pinned gost release's real docs/binary -- see the caveat in
# agent/gost_agent/gost_client.py. This script does not try to "fix"
# that; it only needs to start gost with *some* loopback-bound API and
# metrics endpoint that plausibly matches what gost_client.py expects.
#
# This script has NOT been executed against a real Ubuntu 22.04
# host/container. The manual VM/container verification step described in
# the Task 14 brief is still outstanding.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE_DIR="${SCRIPT_DIR}/templates"

GOST_VERSION="${GOST_VERSION:-3.0.0}"
GOST_TARBALL_URL="https://github.com/go-gost/gost/releases/download/v${GOST_VERSION}/gost_${GOST_VERSION}_linux_amd64.tar.gz"

CENTRAL_URL=""
TOKEN=""

usage() {
  cat <<'USAGE'
Usage: install.sh --central-url <url> --token <token>

  --central-url <url>   Base URL of the central control server.
  --token <token>       Single-use registration token issued by the
                         central server for this node.
USAGE
}

parse_args() {
  if [[ $# -eq 0 ]]; then
    echo "error: --central-url and --token are required" >&2
    usage >&2
    exit 1
  fi

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --central-url)
        if [[ $# -lt 2 ]]; then
          echo "error: --central-url requires a value" >&2
          exit 1
        fi
        CENTRAL_URL="$2"
        shift 2
        ;;
      --token)
        if [[ $# -lt 2 ]]; then
          echo "error: --token requires a value" >&2
          exit 1
        fi
        TOKEN="$2"
        shift 2
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        echo "error: unknown argument: $1" >&2
        usage >&2
        exit 1
        ;;
    esac
  done

  if [[ -z "${CENTRAL_URL}" || -z "${TOKEN}" ]]; then
    echo "error: --central-url and --token are both required" >&2
    usage >&2
    exit 1
  fi

  # Strip any trailing slash so we can safely append paths below.
  CENTRAL_URL="${CENTRAL_URL%/}"
}

require_root() {
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "error: this script must be run as root (try: sudo $0 ...)" >&2
    exit 1
  fi
}

install_missing_packages() {
  local missing=()
  command -v python3 >/dev/null 2>&1 || missing+=("python3")
  command -v curl >/dev/null 2>&1 || missing+=("curl")
  command -v tar >/dev/null 2>&1 || missing+=("tar")

  if [[ "${#missing[@]}" -eq 0 ]]; then
    echo "all required packages (python3, curl, tar) already present"
    return
  fi

  echo "installing missing packages: ${missing[*]}"
  apt-get update -y
  apt-get install -y "${missing[@]}"
}

install_gost() {
  if [[ -x /usr/local/bin/gost ]]; then
    echo "/usr/local/bin/gost already present, skipping download"
    return
  fi

  local tmp_dir
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN

  echo "downloading gost v${GOST_VERSION} from ${GOST_TARBALL_URL}"
  curl -fsSL "${GOST_TARBALL_URL}" -o "${tmp_dir}/gost.tar.gz"
  tar -xzf "${tmp_dir}/gost.tar.gz" -C "${tmp_dir}"
  chmod +x "${tmp_dir}/gost"
  mv "${tmp_dir}/gost" /usr/local/bin/gost
  echo "installed /usr/local/bin/gost"
}

install_agent_bundle() {
  local tmp_file
  tmp_file="$(mktemp)"
  trap 'rm -f "${tmp_file}"' RETURN

  echo "downloading agent bundle from ${CENTRAL_URL}/install/agent-bundle.tar.gz"
  curl -fsSL "${CENTRAL_URL}/install/agent-bundle.tar.gz" -o "${tmp_file}"
  mkdir -p /opt/gost-agent
  tar -xzf "${tmp_file}" -C /opt/gost-agent
  echo "extracted agent bundle to /opt/gost-agent"
}

write_env_file() {
  mkdir -p /etc/gost-agent
  local env_file="/etc/gost-agent/env"
  (
    umask 077
    cat > "${env_file}" <<EOF
GOST_AGENT_CENTRAL_URL=${CENTRAL_URL}
GOST_AGENT_TOKEN=${TOKEN}
EOF
  )
  chmod 600 "${env_file}"
  echo "wrote ${env_file} (mode 600)"
}

install_systemd_units() {
  install -m 0644 "${TEMPLATE_DIR}/gost.service" /etc/systemd/system/gost.service
  install -m 0644 "${TEMPLATE_DIR}/gost-agent.service" /etc/systemd/system/gost-agent.service
  systemctl daemon-reload
  systemctl enable --now gost.service gost-agent.service
  echo "gost.service and gost-agent.service enabled and started"
}

main() {
  parse_args "$@"
  require_root
  install_missing_packages
  install_gost
  install_agent_bundle
  write_env_file
  install_systemd_units
  echo "gost-proxy-manager node install complete."
}

main "$@"
