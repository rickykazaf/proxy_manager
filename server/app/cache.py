import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from server.app import config, db


def online_threshold_iso(now: datetime) -> str:
    """ISO timestamp before which a heartbeat/confirmation counts as stale.

    Shared by `ProxyCache` (what `get_proxies` serves) and the dashboard's
    online/offline label so the two can never disagree about what
    "online" means.
    """
    return (now - timedelta(seconds=config.ONLINE_THRESHOLD_SECONDS)).isoformat()


def is_recent(ts: str | None, now: datetime) -> bool:
    """True if ISO timestamp `ts` is within `ONLINE_THRESHOLD_SECONDS` of `now`."""
    return ts is not None and ts >= online_threshold_iso(now)


@dataclass
class CacheEntry:
    rule_id: int
    node_id: int
    ip_address: str
    listen_port: int
    username_template: str
    password_template: str


class ProxyCache:
    """In-memory cache of active proxy entries and valid API keys.

    Periodically refreshed from SQLite so the high-QPS read path never
    touches the database directly.
    """

    def __init__(self, db_path: str, now_fn: Callable[[], datetime] = datetime.utcnow):
        self._db_path = db_path
        self._now_fn = now_fn
        self._conn = db.get_connection(db_path, check_same_thread=False)
        self._lock = threading.Lock()
        self._entries: list[CacheEntry] = []
        self._apikeys: set[str] = set()

    def refresh(self) -> None:
        threshold_iso = online_threshold_iso(self._now_fn())
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                SELECT rules.id AS rule_id,
                       rules.node_id AS node_id,
                       nodes.ip_address AS ip_address,
                       rules.listen_port AS listen_port,
                       rules.username_template AS username_template,
                       rules.password_template AS password_template
                FROM rules
                JOIN nodes ON rules.node_id = nodes.id
                WHERE rules.enabled = 1
                  AND COALESCE(nodes.paused, 0) = 0
                  AND nodes.last_seen_at IS NOT NULL
                  AND nodes.last_seen_at >= ?
                  -- Per-rule evidence the agent actually has this rule
                  -- running in gost with its current config (set only by
                  -- /report, cleared on config change) -- a node merely
                  -- being alive is not enough to serve its rules.
                  AND rules.confirmed_at IS NOT NULL
                  AND rules.confirmed_at >= ?
                """,
                (threshold_iso, threshold_iso),
            )
            entries = [
                CacheEntry(
                    rule_id=row["rule_id"],
                    node_id=row["node_id"],
                    ip_address=row["ip_address"],
                    listen_port=row["listen_port"],
                    username_template=row["username_template"],
                    password_template=row["password_template"],
                )
                for row in cursor.fetchall()
            ]

            cursor.execute("SELECT key FROM apikeys WHERE revoked = 0")
            apikeys = {row["key"] for row in cursor.fetchall()}

            self._entries = entries
            self._apikeys = apikeys

    def get_active_entries(self) -> list[CacheEntry]:
        with self._lock:
            return self._entries

    def get_valid_apikeys(self) -> set[str]:
        with self._lock:
            return self._apikeys
