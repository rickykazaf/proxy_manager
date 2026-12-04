import os
import warnings
from datetime import timedelta

DB_PATH = os.environ.get("GPM_DB_PATH", "gpm.db")
ONLINE_THRESHOLD_SECONDS = int(os.environ.get("GPM_ONLINE_THRESHOLD_SECONDS", "15"))
CACHE_REFRESH_SECONDS = int(os.environ.get("GPM_CACHE_REFRESH_SECONDS", "2"))
TOKEN_TTL_SECONDS = int(os.environ.get("GPM_TOKEN_TTL_SECONDS", "900"))

# All timestamps are stored as naive UTC (`datetime.utcnow()`). The
# dashboard, and the hourly-traffic bucket keys both shift by this fixed
# offset so they read/group as the operator's local time (UTC+8) rather
# than requiring a mental +8 every time. Not configurable yet -- change
# this constant (or make it an env var) if that's ever needed.
DISPLAY_TZ_OFFSET = timedelta(hours=int(os.environ.get("GPM_DISPLAY_TZ_OFFSET_HOURS", "8")))

# Base URL at which this server itself is reachable, used to build the
# curl|bash install one-liner returned alongside register tokens (see
# `routers/admin_api.py`'s `create_register_token` and
# `routers/install_files.py`). Must not have a trailing slash; nothing here
# strips one since this is server-side config, not CLI input.
CENTRAL_URL = os.environ.get("GPM_CENTRAL_URL", "http://localhost:8000")

_DEFAULT_ADMIN_USERNAME = "admin"
_DEFAULT_ADMIN_PASSWORD = "admin"
_DEFAULT_SECRET_KEY = "change-me-in-production"

ADMIN_USERNAME = os.environ.get("GPM_ADMIN_USERNAME", _DEFAULT_ADMIN_USERNAME)
ADMIN_PASSWORD = os.environ.get("GPM_ADMIN_PASSWORD", _DEFAULT_ADMIN_PASSWORD)
SECRET_KEY = os.environ.get("GPM_SECRET_KEY", _DEFAULT_SECRET_KEY)

# These fall back to well-known, trivially-guessable defaults so that local
# dev/testing doesn't require setting env vars. That is NOT safe for a real
# deployment (this dashboard controls live forwarding rules across every
# node and manages apikeys for a public API) -- warn loudly rather than
# fail silently so an operator notices before going live.
if "GPM_ADMIN_USERNAME" not in os.environ:
    warnings.warn(
        "GPM_ADMIN_USERNAME is not set; using insecure default admin username. "
        "Set GPM_ADMIN_USERNAME before deploying.",
        stacklevel=2,
    )
if "GPM_ADMIN_PASSWORD" not in os.environ:
    warnings.warn(
        "GPM_ADMIN_PASSWORD is not set; using insecure default admin password. "
        "Set GPM_ADMIN_PASSWORD before deploying.",
        stacklevel=2,
    )
if "GPM_SECRET_KEY" not in os.environ:
    warnings.warn(
        "GPM_SECRET_KEY is not set; using insecure default secret key. Session "
        "tokens can be forged by anyone who knows this default. Set "
        "GPM_SECRET_KEY before deploying.",
        stacklevel=2,
    )
