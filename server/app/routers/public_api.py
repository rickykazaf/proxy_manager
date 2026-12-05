import itertools

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from server.app.credentials import render_template

router = APIRouter(prefix="/api")

# Module-level round-robin index. No weighting/fairness guarantees are
# required by the spec -- this just rotates through whatever
# `cache.get_active_entries()` returns on each call.
_round_robin_counter = itertools.count()


@router.get("/get_proxies", response_model=None)
def get_proxies(
    request: Request,
    key: str | None = None,
    type: str | None = None,  # noqa: A002 - "type" is the wire query param name
) -> dict | PlainTextResponse:
    cache = request.app.state.cache

    # The api key travels as a plain `?key=` query param -- not a header --
    # so the whole thing is one copy-pasteable URL, e.g. for tools/scripts
    # that just want a single string to plug into a proxy config. Always
    # check against the cache's valid-apikey set (refreshed periodically
    # from the DB), never `db.is_apikey_valid` directly: this route is the
    # high-QPS path, and hitting sqlite per-request here would defeat the
    # entire purpose of the cache.
    if not key or key not in cache.get_valid_apikeys():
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

    # ?type=txt returns the bare "user:pass@ip:port" string as plain text
    # instead of the default {"proxy": "..."} JSON -- some callers (e.g.
    # scripts/tools that just want the string to plug straight into a
    # proxy config) ask for this as their default format.
    if type == "txt":
        return PlainTextResponse(proxy)
    return {"proxy": proxy}
