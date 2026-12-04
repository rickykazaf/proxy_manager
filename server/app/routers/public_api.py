import itertools

from fastapi import APIRouter, Header, HTTPException, Request

from server.app.credentials import render_template

router = APIRouter(prefix="/api")

# Module-level round-robin index. No weighting/fairness guarantees are
# required by the spec -- this just rotates through whatever
# `cache.get_active_entries()` returns on each call.
_round_robin_counter = itertools.count()


@router.get("/get_proxies")
def get_proxies(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
) -> dict:
    cache = request.app.state.cache

    # Always check against the cache's valid-apikey set (refreshed
    # periodically from the DB), never `db.is_apikey_valid` directly: this
    # route is the high-QPS path, and hitting sqlite per-request here would
    # defeat the entire purpose of the cache.
    if not x_api_key or x_api_key not in cache.get_valid_apikeys():
        raise HTTPException(status_code=401, detail="missing or invalid api key")

    # Read fresh from the cache on every call -- never memoize/reuse this
    # list across requests, so a node going offline or a rule being
    # disabled is reflected as soon as the cache's next refresh() runs.
    entries = cache.get_active_entries()
    if not entries:
        raise HTTPException(status_code=503, detail="no active proxies available")

    index = next(_round_robin_counter) % len(entries)
    entry = entries[index]

    # Render the templates fresh, inside this handler, on every single
    # call -- never in ProxyCache.refresh() and never cached on the
    # CacheEntry -- so two calls picking the same rule get two distinct
    # rendered credentials.
    username = render_template(entry.username_template)
    password = render_template(entry.password_template)

    proxy = f"{username}:{password}@{entry.ip_address}:{entry.listen_port}"
    return {"proxy": proxy}
