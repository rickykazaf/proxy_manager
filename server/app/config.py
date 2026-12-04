import os

DB_PATH = os.environ.get("GPM_DB_PATH", "gpm.db")
ONLINE_THRESHOLD_SECONDS = int(os.environ.get("GPM_ONLINE_THRESHOLD_SECONDS", "15"))
CACHE_REFRESH_SECONDS = int(os.environ.get("GPM_CACHE_REFRESH_SECONDS", "2"))
TOKEN_TTL_SECONDS = int(os.environ.get("GPM_TOKEN_TTL_SECONDS", "900"))

ADMIN_USERNAME = os.environ.get("GPM_ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("GPM_ADMIN_PASSWORD", "admin")
SECRET_KEY = os.environ.get("GPM_SECRET_KEY", "change-me-in-production")
