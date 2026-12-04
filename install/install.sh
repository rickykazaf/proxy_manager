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
#   6. Write the gost.service and gost-agent.service systemd units
#      (content embedded below, kept in sync with install/templates/ in
#      this repo -- see the comment on install_systemd_units), reload
#      systemd, and enable+start both services.
#
# This script is designed to be fetched and run as a curl|bash
# one-liner (see Task 15):
#   curl -fsSL "${CENTRAL_URL}/install/install.sh" \
#     | sudo bash -s -- --central-url "${CENTRAL_URL}" --token "${TOKEN}"
# When run this way, install.sh's content is piped into bash's stdin --
# there is no sibling templates/ directory on disk and no usable
# ${BASH_SOURCE[0]} path. That's why the systemd unit content is
# embedded directly in this script via heredocs rather than copied from
# install/templates/*.service at runtime.
#
# NOTE: the gost v3 `-api`/`-metrics` flags used below match gost.run's
# published docs, and the agent's API/metrics client was aligned with
# gost's published swagger spec + metrics names (see
# agent/gost_agent/gost_client.py), but none of it has been exercised
# against a real gost binary yet -- that is part of the outstanding
# manual VM test.
#
# SECURITY WARNING -- READ BEFORE USING OVER PLAIN HTTP:
# The recommended one-liner is `curl -fsSL http://<central>/install/install.sh
# | sudo bash ...`, and this script then downloads the agent bundle from the
# same central server and runs it as a root-level systemd service. If the
# central URL is plain http://, ANYONE on the network path between this node
# and the central server (a hostile ISP/cloud hop, a compromised router, a
# MITM on public Wi-Fi) can replace either download in flight and get
# ARBITRARY ROOT CODE EXECUTION on this node -- now and on every re-install.
# That is a much bigger blast radius than "the node secret might be sniffed".
# Use an https:// central URL (e.g. TLS-terminating reverse proxy) or run the
# install only over a network path you trust. See README.md.
#
# This script has NOT been executed against a real Ubuntu 22.04
# host/container. The manual VM/container verification step described in
# the Task 14 brief is still outstanding.

set -euo pipefail

# Must be >= 3.1.0: the agent relies on `GET /config/services`, which gost
# v3.0.0 (go-gost/x v0.3.1) does not register at all; it exists from
# v3.1.0 (go-gost/x v0.5.5). Verified 2026-12-04 from source and by
# downloading gost_3.1.0_linux_amd64.tar.gz: same asset naming as 3.0.0,
# `gost` binary at the archive root, `-api`/`-metrics` flags present.
GOST_VERSION="${GOST_VERSION:-3.1.0}"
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
  export DEBIAN_FRONTEND=noninteractive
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
  # Self-clearing: a `trap ... RETURN` set inside a function is NOT
  # automatically cleared when that function returns -- it stays the
  # shell's active RETURN trap and fires again on a later, unrelated
  # function's return (observed: main()'s own return), referencing
  # tmp_dir after it has gone out of scope, which is a fatal "unbound
  # variable" under `set -u`. Clearing the trap as part of its own body
  # prevents it from firing a second time.
  trap 'rm -rf "${tmp_dir}"; trap - RETURN' RETURN

  echo "downloading gost v${GOST_VERSION} from ${GOST_TARBALL_URL}"
  curl -fsSL "${GOST_TARBALL_URL}" -o "${tmp_dir}/gost.tar.gz"
  tar -xzf "${tmp_dir}/gost.tar.gz" -C "${tmp_dir}"
  chmod +x "${tmp_dir}/gost"
  mv "${tmp_dir}/gost" /usr/local/bin/gost
  echo "installed /usr/local/bin/gost"
}

install_agent_bundle() {
  # NOTE: intentionally not skip-if-present -- always re-fetches and
  # re-extracts, overwriting any existing /opt/gost-agent contents. This
  # is deliberate: there is no versioning signal yet to compare the
  # installed bundle against the one the central server would serve, so
  # "always take the latest" is the simplest correct behavior for both
  # first install and re-running this script to pick up agent code
  # updates. Revisit if/when the bundle gains a version marker.
  local tmp_file
  tmp_file="$(mktemp)"
  # Self-clearing, see the matching comment in install_gost() above.
  trap 'rm -f "${tmp_file}"; trap - RETURN' RETURN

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
GOST_AGENT_GOST_API_URL=http://127.0.0.1:18080
GOST_AGENT_GOST_METRICS_URL=http://127.0.0.1:9000
EOF
  )
  chmod 600 "${env_file}"
  echo "wrote ${env_file} (mode 600)"
}

# The heredoc bodies below are embedded copies of
# install/templates/gost.service and install/templates/gost-agent.service.
# They must be kept byte-for-byte identical to those files -- the
# templates are this repo's documented source of truth for what gets
# installed, but install.sh cannot read them from disk at runtime,
# since it is distributed as a curl|bash one-liner (see the header
# comment above) with no sibling files available on the target host.
# If you change one, change the other to match.
install_systemd_units() {
  cat > /etc/systemd/system/gost.service <<'EOF'
[Unit]
Description=gost port-forwarding engine (runtime API + metrics on loopback only)
After=network.target
Documentation=https://github.com/go-gost/gost

[Service]
Type=simple
# -api and -metrics are bound to 127.0.0.1 only: the runtime API has no
# authentication configured, so it must never be reachable from outside
# this host. The gost-agent process (running on the same host) is the
# only intended caller. Flag syntax matches gost.run's docs (`-api ADDR`,
# `-metrics ADDR`); metrics are a SEPARATE listener from the API, and the
# agent reads them from GOST_AGENT_GOST_METRICS_URL (default
# http://127.0.0.1:9000) -- keep the two in sync.
ExecStart=/usr/local/bin/gost -api 127.0.0.1:18080 -metrics 127.0.0.1:9000
Restart=always
RestartSec=2
# gost forwards to arbitrary target ports/hosts on behalf of rules created
# via the dashboard, and listen ports may be <1024, so this unit runs as
# root rather than a restricted service user. Revisit with
# AmbientCapabilities=CAP_NET_BIND_SERVICE + a dedicated user if rules are
# ever restricted to unprivileged ports only.
User=root

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 /etc/systemd/system/gost.service

  cat > /etc/systemd/system/gost-agent.service <<'EOF'
[Unit]
Description=gost-agent node reconciliation daemon
After=network.target gost.service
Requires=gost.service

[Service]
Type=simple
EnvironmentFile=/etc/gost-agent/env
WorkingDirectory=/opt/gost-agent
# main.py is invoked as a plain script (per the install task's spec), so
# the gost_agent package's parent directory (/opt/gost-agent) must be put
# on PYTHONPATH explicitly for `from gost_agent.X import Y` to resolve --
# otherwise only /opt/gost-agent/gost_agent itself would be on sys.path.
Environment=PYTHONPATH=/opt/gost-agent
ExecStart=/usr/bin/python3 /opt/gost-agent/gost_agent/main.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 /etc/systemd/system/gost-agent.service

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
