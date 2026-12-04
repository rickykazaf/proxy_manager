# gost proxy manager

A central control server plus a small per-node agent for managing
[gost](https://gost.run) v3 TCP port-forwarding rules across a fleet of
Ubuntu 22.04 servers. An admin adds/removes/enables forwarding rules for
any node from a web dashboard; each node's agent polls the central server,
applies the changes to a single long-running gost process through gost's
runtime API (no gost restarts), and reports per-rule traffic back. A public
`GET /api/get_proxies` endpoint hands out `user:pass@ip:port` strings,
round-robin, from rules that the agent has confirmed are actually running.

Layout:

- `server/` -- central server (FastAPI + SQLite + Jinja2/htmx dashboard).
- `agent/gost_agent/` -- node agent. Python 3 **standard library only**, so
  it has no requirements file and needs no `pip install` on nodes.
- `install/install.sh` -- one-shot node bootstrap (installs gost + agent,
  registers the node, sets up systemd units).
- `docs/` -- design spec and implementation plan.

## Running the central server

Requires Python 3.10+.

```bash
# from the repo root
python3 -m venv .venv && . .venv/bin/activate
pip install -r server/requirements.txt          # add requirements-dev.txt to run tests

export GPM_ADMIN_USERNAME=admin
export GPM_ADMIN_PASSWORD='a-long-random-password'
export GPM_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
export GPM_CENTRAL_URL=http://203.0.113.10:8000  # how NODES reach this server
export GPM_DB_PATH=/var/lib/gpm/gpm.db

uvicorn server.app.main:app --host 0.0.0.0 --port 8000
```

The dashboard is at `${GPM_CENTRAL_URL}/admin/`.

### Configuration (environment variables)

Read once at startup by `server/app/config.py`:

| Variable | Default | Meaning |
|---|---|---|
| `GPM_DB_PATH` | `gpm.db` | SQLite database file (the only persistent state). |
| `GPM_ADMIN_USERNAME` | `admin` (warns) | Dashboard login username. |
| `GPM_ADMIN_PASSWORD` | `admin` (warns) | Dashboard login password. |
| `GPM_SECRET_KEY` | insecure default (warns) | HMAC key for admin session cookies. **Must** be set in production. |
| `GPM_CENTRAL_URL` | `http://localhost:8000` | Base URL nodes use to reach this server; baked into the generated install command. No trailing slash. |
| `GPM_CACHE_REFRESH_SECONDS` | `2` | How often each worker reloads its in-memory proxy cache from SQLite. |
| `GPM_ONLINE_THRESHOLD_SECONDS` | `15` | A node / rule counts as online/live only if heard from / confirmed within this window. Keep it a few multiples of the agent poll interval (5s). |
| `GPM_TOKEN_TTL_SECONDS` | `900` | Lifetime of a node registration token. |

### Multiple workers (1000 QPS target)

`get_proxies` is served entirely from an in-memory cache, so it scales with
worker processes:

```bash
uvicorn server.app.main:app --host 0.0.0.0 --port 8000 --workers 4
```

Each worker keeps its own cache and refreshes it from SQLite every
`GPM_CACHE_REFRESH_SECONDS`, so a change made through one worker is visible
to all workers within that interval (by design -- see the spec, section
6.5). All workers share the one SQLite file.

### Reverse proxy warning: node IP addresses

A node's public IP (the `ip` in every `get_proxies` result) is recorded
from `request.client.host` when the node registers. **If the central server
sits behind a reverse proxy / load balancer, that is the proxy's address,
and every node will be recorded with the same wrong IP.** This project does
**not** implement `X-Forwarded-For` / real-IP handling. Either expose the
`/api/register` endpoint to nodes directly, or configure your proxy and
uvicorn so the real client address reaches the app (e.g. uvicorn's
`--proxy-headers --forwarded-allow-ips=<proxy ip>`), and verify the recorded
IP on the Nodes page after registering a node.

## Adding a node

1. In the dashboard, go to **Nodes** and click **Add node**. This mints a
   single-use registration token (valid for `GPM_TOKEN_TTL_SECONDS`) and
   shows a ready-made command.
2. On the new Ubuntu 22.04 server, run that command as root:

   ```bash
   curl -fsSL http://<central>/install/install.sh | sudo bash -s -- \
     --central-url http://<central> --token <token>
   ```

   This installs `python3`/`curl`/`tar` if missing, the pinned gost release,
   the agent bundle (downloaded from the central server), writes
   `/etc/gost-agent/env`, and enables `gost.service` (runtime API on
   `127.0.0.1:18080`, Prometheus metrics on `127.0.0.1:9000`) and
   `gost-agent.service`.
3. The node appears on the Nodes page. Add rules from its detail page.
   A rule is only handed out by `get_proxies` once the agent has confirmed
   it is running in gost (the rule shows **live**).

Deleting a node in the dashboard removes its rules and revokes its secret;
the gost services on that host keep running until you uninstall it.

Agent settings (in `/etc/gost-agent/env`): `GOST_AGENT_CENTRAL_URL`,
`GOST_AGENT_TOKEN` (first registration only), `GOST_AGENT_GOST_API_URL`
(default `http://127.0.0.1:18080`), `GOST_AGENT_GOST_METRICS_URL` (default
`http://127.0.0.1:9000`), `GOST_AGENT_CONFIG_PATH` (default
`/etc/gost-agent/node.json`), `GOST_AGENT_POLL_INTERVAL_SECONDS` (default 5),
`GOST_AGENT_HTTP_TIMEOUT_SECONDS` (default 10).

## Security: what plain HTTP really costs

The design deliberately uses plain HTTP between nodes and the central
server, with node secrets sent as bearer tokens. The spec frames the
accepted risk as "a node secret might be intercepted". **The real blast
radius during installation is larger than that:**

The install flow is `curl http://... | sudo bash`, and `install.sh` then
downloads the agent bundle over the same plain-HTTP connection and installs
it as a root systemd service. Anyone on the network path between a new node
and the central server -- a compromised router, a hostile transit network or
cloud hop, someone on the same Wi-Fi/LAN -- can tamper with either download
and get **arbitrary code execution as root on that node**, both during the
first install and on any re-install. After installation, the same attacker
can also read node secrets and the agent's desired-state (all rules for that
node), and can impersonate the node to the central server.

If that is not acceptable for your environment, put the central server
behind HTTPS (e.g. a TLS-terminating reverse proxy -- mind the IP warning
above) and use an `https://` central URL in the install command, or only run
installs over a network path you trust. Nothing else in the system needs to
change for HTTPS to work.

## Tests

```bash
pip install -r server/requirements-dev.txt
python -m pytest server/tests agent/tests
```

`server/tests/test_integration_e2e.py` runs the real server under uvicorn
and drives it with the real agent code; only gost itself is stubbed. The
agent's gost client is written against gost's published API swagger spec and
metrics docs but has **not yet been run against a real gost binary** -- do
that (see the note at the top of `agent/gost_agent/gost_client.py`) before
relying on it in production.
