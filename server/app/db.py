import sqlite3
from datetime import datetime


def get_connection(db_path: str, check_same_thread: bool = True) -> sqlite3.Connection:
    """Get a connection with dict-like row factory.

    `check_same_thread=False` allows the returned connection to be used
    from threads other than the one that created it (e.g. a connection
    shared between an asyncio event loop and FastAPI's sync-route thread
    pool). Callers that pass `check_same_thread=False` are responsible for
    serializing concurrent access to the connection themselves.
    """
    conn = sqlite3.connect(
        db_path,
        check_same_thread=check_same_thread,
        timeout=30,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Initialize the database schema."""
    cursor = conn.cursor()

    # Create nodes table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS nodes (
            id INTEGER PRIMARY KEY,
            name TEXT,
            ip_address TEXT,
            node_secret TEXT,
            created_at TEXT,
            last_seen_at TEXT
        )
    """)

    # Create register_tokens table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS register_tokens (
            token TEXT PRIMARY KEY,
            created_at TEXT,
            expires_at TEXT,
            used_at TEXT
        )
    """)

    # Create rules table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rules (
            id INTEGER PRIMARY KEY,
            node_id INTEGER,
            listen_port INTEGER,
            target_host TEXT,
            target_port INTEGER,
            username_template TEXT,
            password_template TEXT,
            enabled INTEGER DEFAULT 1,
            created_at TEXT,
            confirmed_at TEXT
        )
    """)

    # `confirmed_at`: when this rule's node agent last reported that the
    # rule's gost service is actually running with the rule's CURRENT
    # config (see `confirm_rule_applied`). `ProxyCache` only serves rules
    # with a recent confirmation, so a rule whose gost `add_service`
    # failed (or that was never applied at all) is never handed out by
    # `get_proxies`. Added after the initial schema shipped, so migrate
    # older databases in place.
    node_columns = {row[1] for row in cursor.execute("PRAGMA table_info(nodes)")}
    if "paused" not in node_columns:
        cursor.execute("ALTER TABLE nodes ADD COLUMN paused INTEGER DEFAULT 0")

    rule_columns = {row[1] for row in cursor.execute("PRAGMA table_info(rules)")}
    if "confirmed_at" not in rule_columns:
        cursor.execute("ALTER TABLE rules ADD COLUMN confirmed_at TEXT")
    if "source_template_id" not in rule_columns:
        cursor.execute("ALTER TABLE rules ADD COLUMN source_template_id INTEGER")

    # Create apikeys table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS apikeys (
            id INTEGER PRIMARY KEY,
            key TEXT UNIQUE,
            name TEXT,
            created_at TEXT,
            revoked INTEGER DEFAULT 0
        )
    """)

    # Create rule_stats table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rule_stats (
            rule_id INTEGER PRIMARY KEY,
            bytes_in INTEGER DEFAULT 0,
            bytes_out INTEGER DEFAULT 0,
            conn_count INTEGER DEFAULT 0,
            rate_bps REAL DEFAULT 0,
            updated_at TEXT
        )
    """)

    # Per-rule, per-UTC-hour traffic deltas. `rule_stats.bytes_in/out` above
    # are cumulative counters (as gost reports them); this table instead
    # accumulates the *delta* reported on each /report call into whichever
    # hour it arrived in ("YYYY-MM-DDTHH"), so both "today's traffic" and
    # an hour-by-hour chart for any day are answerable without ever
    # resetting the lifetime counters. A day's total is just the sum of
    # its 24 hour rows -- there is no separate daily table.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rule_hourly_traffic (
            rule_id INTEGER NOT NULL,
            hour TEXT NOT NULL,
            bytes_in INTEGER DEFAULT 0,
            bytes_out INTEGER DEFAULT 0,
            PRIMARY KEY (rule_id, hour)
        )
    """)

    # A named, reusable bundle of 3-10 rule specs. Applying a template to a
    # node creates one rule per item on that node (see `apply_rule_template`
    # usage in admin_api.py) -- the point is setting up several rules on
    # many nodes at once instead of repeating the same "Add rule" form
    # per-node, per-rule.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rule_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            is_default INTEGER DEFAULT 0,
            created_at TEXT
        )
    """)
    # Migration for existing databases that lack is_default.
    cols = {row[1] for row in cursor.execute("PRAGMA table_info(rule_templates)")}
    if "is_default" not in cols:
        cursor.execute("ALTER TABLE rule_templates ADD COLUMN is_default INTEGER DEFAULT 0")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rule_template_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            template_id INTEGER NOT NULL,
            listen_port INTEGER NOT NULL,
            target_host TEXT NOT NULL,
            target_port INTEGER NOT NULL,
            username_template TEXT NOT NULL,
            password_template TEXT NOT NULL
        )
    """)

    conn.commit()


def create_node(conn: sqlite3.Connection, name: str, ip_address: str, node_secret: str) -> int:
    """Create a new node and return its id."""
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat()
    cursor.execute(
        "INSERT INTO nodes (name, ip_address, node_secret, created_at) VALUES (?, ?, ?, ?)",
        (name, ip_address, node_secret, now)
    )
    conn.commit()
    return cursor.lastrowid


def get_node(conn: sqlite3.Connection, node_id: int) -> dict | None:
    """Get a node by id, or None if not found."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM nodes WHERE id = ?", (node_id,))
    row = cursor.fetchone()
    return dict(row) if row else None


def list_nodes(conn: sqlite3.Connection) -> list[dict]:
    """List all nodes."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM nodes")
    return [dict(row) for row in cursor.fetchall()]


def delete_node(conn: sqlite3.Connection, node_id: int) -> bool:
    """Delete a node together with its rules and their stats.

    The schema has no FOREIGN KEY/ON DELETE CASCADE (and SQLite would need
    `PRAGMA foreign_keys=ON` for one to work), so the cascade is done
    explicitly here, in one transaction. Deleting the row also revokes the
    node's secret: `auth.verify_node_secret` fails for a missing node, so
    the agent's every subsequent request gets a 401.

    Returns False if the node did not exist.
    """
    cursor = conn.cursor()
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor.execute(
            "DELETE FROM rule_stats WHERE rule_id IN (SELECT id FROM rules WHERE node_id = ?)",
            (node_id,),
        )
        cursor.execute(
            "DELETE FROM rule_hourly_traffic WHERE rule_id IN (SELECT id FROM rules WHERE node_id = ?)",
            (node_id,),
        )
        cursor.execute("DELETE FROM rules WHERE node_id = ?", (node_id,))
        cursor.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
        result = cursor.rowcount == 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return result


def enabled_rule_with_port(
    conn: sqlite3.Connection, node_id: int, listen_port: int, exclude_rule_id: int | None = None
) -> dict | None:
    """Return an enabled rule on `node_id` listening on `listen_port`, if any.

    Two enabled rules on one node with the same listen port can't both run
    in gost (the second add fails with "address in use"), so the admin API
    rejects creating/updating into that state.
    """
    cursor = conn.cursor()
    cursor.execute(
        """SELECT * FROM rules
           WHERE node_id = ? AND listen_port = ? AND enabled = 1 AND id != ?""",
        (node_id, listen_port, exclude_rule_id if exclude_rule_id is not None else -1),
    )
    row = cursor.fetchone()
    return dict(row) if row else None


def create_rule_template(conn: sqlite3.Connection, name: str, items: list[dict]) -> int:
    """Create a rule template with its items in one transaction. Returns the template id."""
    now = datetime.utcnow().isoformat()
    cursor = conn.cursor()
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor.execute(
            "INSERT INTO rule_templates (name, created_at) VALUES (?, ?)", (name, now)
        )
        template_id = cursor.lastrowid
        cursor.executemany(
            """INSERT INTO rule_template_items
               (template_id, listen_port, target_host, target_port, username_template, password_template)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [
                (template_id, item["listen_port"], item["target_host"], item["target_port"],
                 item["username_template"], item["password_template"])
                for item in items
            ],
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return template_id


def list_rule_templates(conn: sqlite3.Connection) -> list[dict]:
    """List all rule templates, each with its `items` list."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM rule_templates ORDER BY id")
    templates = [dict(row) for row in cursor.fetchall()]
    for template in templates:
        cursor.execute(
            "SELECT * FROM rule_template_items WHERE template_id = ? ORDER BY id",
            (template["id"],),
        )
        template["items"] = [dict(row) for row in cursor.fetchall()]
    return templates


def get_rule_template(conn: sqlite3.Connection, template_id: int) -> dict | None:
    """Get one rule template with its `items` list, or None if not found."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM rule_templates WHERE id = ?", (template_id,))
    row = cursor.fetchone()
    if row is None:
        return None
    template = dict(row)
    cursor.execute(
        "SELECT * FROM rule_template_items WHERE template_id = ? ORDER BY id", (template_id,)
    )
    template["items"] = [dict(r) for r in cursor.fetchall()]
    return template


def update_rule_template(conn: sqlite3.Connection, template_id: int,
                         name: str, items: list[dict]) -> bool:
    """Replace a template's name and items atomically. Returns False if not found."""
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM rule_templates WHERE id = ?", (template_id,))
    if cursor.fetchone() is None:
        return False
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor.execute("UPDATE rule_templates SET name = ? WHERE id = ?", (name, template_id))
        cursor.execute("DELETE FROM rule_template_items WHERE template_id = ?", (template_id,))
        cursor.executemany(
            """INSERT INTO rule_template_items
               (template_id, listen_port, target_host, target_port, username_template, password_template)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [(template_id, i["listen_port"], i["target_host"], i["target_port"],
              i["username_template"], i["password_template"]) for i in items],
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return True


def set_default_template(conn: sqlite3.Connection, template_id: int | None) -> None:
    """Mark `template_id` as the sole default (or clear all defaults if None)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("UPDATE rule_templates SET is_default = 0 WHERE is_default = 1")
        if template_id is not None:
            conn.execute("UPDATE rule_templates SET is_default = 1 WHERE id = ?", (template_id,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def get_default_template(conn: sqlite3.Connection) -> dict | None:
    """Return the default template (with items), or None."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM rule_templates WHERE is_default = 1")
    row = cursor.fetchone()
    if row is None:
        return None
    template = dict(row)
    cursor.execute(
        "SELECT * FROM rule_template_items WHERE template_id = ? ORDER BY id", (template["id"],)
    )
    template["items"] = [dict(r) for r in cursor.fetchall()]
    return template


def delete_rule_template(conn: sqlite3.Connection, template_id: int) -> bool:
    """Delete a rule template and its items. Returns True if it existed."""
    cursor = conn.cursor()
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor.execute("DELETE FROM rule_template_items WHERE template_id = ?", (template_id,))
        cursor.execute("DELETE FROM rule_templates WHERE id = ?", (template_id,))
        result = cursor.rowcount == 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return result


def touch_node_last_seen(conn: sqlite3.Connection, node_id: int, ts: str) -> None:
    """Update a node's last_seen_at timestamp."""
    cursor = conn.cursor()
    cursor.execute("UPDATE nodes SET last_seen_at = ? WHERE id = ?", (ts, node_id))
    conn.commit()


def set_node_paused(conn: sqlite3.Connection, node_id: int, paused: bool) -> bool:
    """Pause or resume a node. Returns False if node not found."""
    cursor = conn.cursor()
    cursor.execute("UPDATE nodes SET paused = ? WHERE id = ?", (int(paused), node_id))
    conn.commit()
    return cursor.rowcount == 1


def create_register_token(conn: sqlite3.Connection, token: str, expires_at: str) -> None:
    """Create a new register token."""
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat()
    cursor.execute(
        "INSERT INTO register_tokens (token, created_at, expires_at) VALUES (?, ?, ?)",
        (token, now, expires_at)
    )
    conn.commit()


def consume_register_token(conn: sqlite3.Connection, token: str, now: str) -> bool:
    """
    Atomically consume a token (mark it as used) if:
    - Token exists
    - Not yet used (used_at IS NULL)
    - Not expired (expires_at > now)

    Returns True if successfully consumed, False otherwise.
    """
    cursor = conn.cursor()
    # Atomic update: only update if all conditions are met
    cursor.execute(
        """UPDATE register_tokens
           SET used_at = ?
           WHERE token = ? AND used_at IS NULL AND expires_at > ?""",
        (now, token, now)
    )
    conn.commit()
    # Check if the update succeeded by checking rowcount
    return cursor.rowcount == 1


def create_rule(
    conn: sqlite3.Connection,
    node_id: int,
    listen_port: int,
    target_host: str,
    target_port: int,
    username_template: str,
    password_template: str,
    source_template_id: int | None = None,
) -> int:
    """Create a new rule and return its id."""
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat()
    cursor.execute(
        """INSERT INTO rules
           (node_id, listen_port, target_host, target_port, username_template,
            password_template, created_at, source_template_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (node_id, listen_port, target_host, target_port, username_template,
         password_template, now, source_template_id)
    )
    conn.commit()
    return cursor.lastrowid


def nodes_with_template_rules(conn: sqlite3.Connection, template_id: int) -> list[int]:
    """Return distinct node_ids that have rules sourced from `template_id`."""
    cursor = conn.cursor()
    cursor.execute(
        "SELECT DISTINCT node_id FROM rules WHERE source_template_id = ?", (template_id,)
    )
    return [row[0] for row in cursor.fetchall()]


def delete_template_rules_on_node(conn: sqlite3.Connection,
                                  node_id: int, template_id: int) -> int:
    """Delete all rules on `node_id` that were sourced from `template_id`. Returns count."""
    cursor = conn.cursor()
    cursor.execute(
        "DELETE FROM rules WHERE node_id = ? AND source_template_id = ?",
        (node_id, template_id),
    )
    conn.commit()
    return cursor.rowcount


def delete_rules_by_ports_on_node(conn: sqlite3.Connection,
                                  node_id: int, ports: list[int]) -> int:
    """Delete all rules on `node_id` whose listen_port is in `ports`."""
    if not ports:
        return 0
    placeholders = ",".join("?" for _ in ports)
    cursor = conn.cursor()
    cursor.execute(
        f"DELETE FROM rules WHERE node_id = ? AND listen_port IN ({placeholders})",
        [node_id, *ports],
    )
    conn.commit()
    return cursor.rowcount


# Changing any of these means whatever the agent previously confirmed as
# running no longer matches the rule, so the confirmation must be dropped
# until the agent re-applies and re-confirms the new config.
_CONFIRMATION_SENSITIVE_FIELDS = ("listen_port", "target_host", "target_port", "enabled")


def update_rule(conn: sqlite3.Connection, rule_id: int, **fields) -> None:
    """Update a rule with the given fields.

    If the update actually changes the rule's listen port, target, or
    enabled flag, its `confirmed_at` is cleared so `get_proxies` stops
    serving it until the node agent confirms the new config is live.
    """
    if not fields:
        return

    cursor = conn.cursor()
    existing = get_rule(conn, rule_id)
    if existing is not None and any(
        key in fields and fields[key] != existing[key]
        for key in _CONFIRMATION_SENSITIVE_FIELDS
    ):
        fields = {**fields, "confirmed_at": None}
    # Build the SET clause dynamically
    set_clause = ", ".join(f"{key} = ?" for key in fields.keys())
    values = list(fields.values()) + [rule_id]

    cursor.execute(f"UPDATE rules SET {set_clause} WHERE id = ?", values)
    conn.commit()


def confirm_rule_applied(
    conn: sqlite3.Connection,
    node_id: int,
    rule_id: int,
    listen_port: int,
    target_host: str,
    target_port: int,
    ts: str,
) -> bool:
    """Record that `node_id`'s agent confirmed `rule_id` is running in gost.

    Only takes effect if the rule belongs to `node_id`, is enabled, and the
    agent-reported config matches the rule's *current* config -- so a
    confirmation for a stale config (e.g. the agent applied the old port
    just before an admin PATCHed it) can't mark the new config as live.
    Returns True if the confirmation was recorded.
    """
    cursor = conn.cursor()
    cursor.execute(
        """UPDATE rules SET confirmed_at = ?
           WHERE id = ? AND node_id = ? AND enabled = 1
             AND listen_port = ? AND target_host = ? AND target_port = ?""",
        (ts, rule_id, node_id, listen_port, target_host, target_port),
    )
    conn.commit()
    return cursor.rowcount == 1


def delete_rule(conn: sqlite3.Connection, rule_id: int) -> bool:
    """Delete a rule and its associated stats/traffic data."""
    cursor = conn.cursor()
    cursor.execute("DELETE FROM rule_stats WHERE rule_id = ?", (rule_id,))
    cursor.execute("DELETE FROM rule_hourly_traffic WHERE rule_id = ?", (rule_id,))
    cursor.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    conn.commit()
    return cursor.rowcount == 1


def get_rule(conn: sqlite3.Connection, rule_id: int) -> dict | None:
    """Get a rule by id, or None if not found."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM rules WHERE id = ?", (rule_id,))
    row = cursor.fetchone()
    return dict(row) if row else None


def list_rules(conn: sqlite3.Connection, node_id: int | None = None) -> list[dict]:
    """List all rules, optionally filtered by node_id."""
    cursor = conn.cursor()
    if node_id is None:
        cursor.execute("SELECT * FROM rules")
    else:
        cursor.execute("SELECT * FROM rules WHERE node_id = ?", (node_id,))
    return [dict(row) for row in cursor.fetchall()]


def create_apikey(conn: sqlite3.Connection, key: str, name: str) -> int:
    """Create a new API key and return its id."""
    cursor = conn.cursor()
    now = datetime.utcnow().isoformat()
    cursor.execute(
        "INSERT INTO apikeys (key, name, created_at) VALUES (?, ?, ?)",
        (key, name, now)
    )
    conn.commit()
    return cursor.lastrowid


def list_apikeys(conn: sqlite3.Connection) -> list[dict]:
    """List all API keys."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM apikeys")
    return [dict(row) for row in cursor.fetchall()]


def revoke_apikey(conn: sqlite3.Connection, key: str) -> None:
    """Revoke an API key."""
    cursor = conn.cursor()
    cursor.execute("UPDATE apikeys SET revoked = 1 WHERE key = ?", (key,))
    conn.commit()


def is_apikey_valid(conn: sqlite3.Connection, key: str) -> bool:
    """Check if an API key is valid (exists and not revoked)."""
    cursor = conn.cursor()
    cursor.execute("SELECT revoked FROM apikeys WHERE key = ?", (key,))
    row = cursor.fetchone()
    if row is None:
        return False
    return row[0] == 0  # 0 means not revoked


def update_rule_stats(
    conn: sqlite3.Connection,
    rule_id: int,
    bytes_in: int,
    bytes_out: int,
    conn_count: int,
    rate_bps: float,
    ts: str
) -> None:
    """Update or insert rule stats."""
    cursor = conn.cursor()
    # Use INSERT OR REPLACE to handle both create and update
    cursor.execute(
        """INSERT OR REPLACE INTO rule_stats
           (rule_id, bytes_in, bytes_out, conn_count, rate_bps, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (rule_id, bytes_in, bytes_out, conn_count, rate_bps, ts)
    )
    conn.commit()


def get_rule_stats(conn: sqlite3.Connection, rule_id: int) -> dict | None:
    """Get stats for a rule, or None if not found."""
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM rule_stats WHERE rule_id = ?", (rule_id,))
    row = cursor.fetchone()
    return dict(row) if row else None


def accumulate_hourly_traffic(
    conn: sqlite3.Connection,
    rule_id: int,
    hour: str,
    delta_bytes_in: int,
    delta_bytes_out: int,
) -> None:
    """Add a traffic delta to `rule_id`'s running total for `hour` ("YYYY-MM-DDTHH").

    The caller decides what timezone `hour` is expressed in (this project
    buckets in display-local time, UTC+8, so a calendar day picked in the
    dashboard lines up with the stored buckets without a read-time shift).
    Deltas are expected to already be clamped to >= 0 by the caller (a
    negative delta means gost's own counters reset, e.g. a restart -- not
    that traffic went backwards).
    """
    cursor = conn.cursor()
    cursor.execute(
        """INSERT INTO rule_hourly_traffic (rule_id, hour, bytes_in, bytes_out)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(rule_id, hour) DO UPDATE SET
             bytes_in = bytes_in + excluded.bytes_in,
             bytes_out = bytes_out + excluded.bytes_out""",
        (rule_id, hour, delta_bytes_in, delta_bytes_out),
    )
    conn.commit()


def get_lifetime_traffic_totals(conn: sqlite3.Connection, node_id: int | None = None) -> dict:
    """Sum lifetime `bytes_in`/`bytes_out` across rules, optionally scoped to one node.

    Reads from `rule_hourly_traffic` (accumulated deltas), NOT `rule_stats`
    -- `rule_stats` is just gost's latest raw counter snapshot for
    whatever service instance happens to be running right now, which
    resets to 0 every time a rule is edited, toggled, or the node's gost
    process restarts. Summing that directly would make "lifetime" traffic
    visibly shrink on any of those, same bug `get_daily_traffic_totals`
    already avoids by reading this same table.
    """
    cursor = conn.cursor()
    if node_id is None:
        cursor.execute(
            """SELECT COALESCE(SUM(bytes_in), 0), COALESCE(SUM(bytes_out), 0)
               FROM rule_hourly_traffic"""
        )
    else:
        cursor.execute(
            """SELECT COALESCE(SUM(ht.bytes_in), 0), COALESCE(SUM(ht.bytes_out), 0)
               FROM rule_hourly_traffic ht JOIN rules r ON r.id = ht.rule_id
               WHERE r.node_id = ?""",
            (node_id,),
        )
    bytes_in, bytes_out = cursor.fetchone()
    return {"bytes_in": bytes_in, "bytes_out": bytes_out}


def get_daily_traffic_totals(
    conn: sqlite3.Connection, day: str, node_id: int | None = None
) -> dict:
    """Sum `day`'s ("YYYY-MM-DD") `bytes_in`/`bytes_out` across all 24 hour
    buckets, across rules, optionally scoped to one node."""
    cursor = conn.cursor()
    if node_id is None:
        cursor.execute(
            """SELECT COALESCE(SUM(bytes_in), 0), COALESCE(SUM(bytes_out), 0)
               FROM rule_hourly_traffic WHERE hour LIKE ?""",
            (f"{day}%",),
        )
    else:
        cursor.execute(
            """SELECT COALESCE(SUM(ht.bytes_in), 0), COALESCE(SUM(ht.bytes_out), 0)
               FROM rule_hourly_traffic ht JOIN rules r ON r.id = ht.rule_id
               WHERE ht.hour LIKE ? AND r.node_id = ?""",
            (f"{day}%", node_id),
        )
    bytes_in, bytes_out = cursor.fetchone()
    return {"bytes_in": bytes_in, "bytes_out": bytes_out}


def get_hourly_traffic_breakdown(
    conn: sqlite3.Connection, day: str, node_id: int | None = None
) -> list[dict]:
    """Per-hour (0-23) `bytes_in`/`bytes_out` totals for `day`, zero-filled.

    Always returns exactly 24 entries, one per hour, in order, even for
    hours with no traffic at all -- so a chart can render a fixed 24-column
    grid without special-casing missing data.
    """
    cursor = conn.cursor()
    if node_id is None:
        cursor.execute(
            """SELECT hour, SUM(bytes_in), SUM(bytes_out)
               FROM rule_hourly_traffic WHERE hour LIKE ? GROUP BY hour""",
            (f"{day}%",),
        )
    else:
        cursor.execute(
            """SELECT ht.hour, SUM(ht.bytes_in), SUM(ht.bytes_out)
               FROM rule_hourly_traffic ht JOIN rules r ON r.id = ht.rule_id
               WHERE ht.hour LIKE ? AND r.node_id = ? GROUP BY ht.hour""",
            (f"{day}%", node_id),
        )
    by_hour = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
    return [
        {
            "hour": h,
            "bytes_in": by_hour.get(f"{day}T{h:02d}", (0, 0))[0],
            "bytes_out": by_hour.get(f"{day}T{h:02d}", (0, 0))[1],
        }
        for h in range(24)
    ]
