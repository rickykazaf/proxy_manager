import os
import warnings

DB_PATH = os.environ.get("GPM_DB_PATH", "gpm.db")
ONLINE_THRESHOLD_SECONDS = int(os.environ.get("GPM_ONLINE_THRESHOLD_SECONDS", "15"))
CACHE_REFRESH_SECONDS = int(os.environ.get("GPM_CACHE_REFRESH_SECONDS", "2"))
TOKEN_TTL_SECONDS = int(os.environ.get("GPM_TOKEN_TTL_SECONDS", "900"))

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
