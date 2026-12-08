import asyncio
import logging

from fastapi import FastAPI

from server.app import config, db

logger = logging.getLogger(__name__)
from server.app.cache import ProxyCache
from server.app.routers import admin_api, dashboard, install_files, node_api, public_api

app = FastAPI()

# A single shared sqlite3 connection, not a connection-per-request
# dependency: later tasks' test helpers reach the DB directly via
# `client.app.state.db_conn`.
db_conn = db.get_connection(config.DB_PATH, check_same_thread=False)
db.init_db(db_conn)
app.state.db_conn = db_conn

# Built once at startup and refreshed periodically in the background (see
# `_refresh_cache_forever` below) so `get_proxies` (Task 8) and the
# dashboard (Task 9) see admin-made changes without a process restart.
cache = ProxyCache(config.DB_PATH)
cache.refresh()
app.state.cache = cache

app.include_router(node_api.router)
app.include_router(admin_api.router)
app.include_router(dashboard.router)
app.include_router(public_api.router)
app.include_router(install_files.router)


async def _refresh_cache_forever() -> None:
    """Background loop: refresh `app.state.cache` every `CACHE_REFRESH_SECONDS`."""
    while True:
        await asyncio.sleep(config.CACHE_REFRESH_SECONDS)
        try:
            app.state.cache.refresh()
        except Exception:
            logger.exception("cache refresh failed, will retry next cycle")


@app.on_event("startup")
async def _start_background_refresh() -> None:
    # Built once here (not per request): `install_files.get_agent_bundle`
    # just serves whatever path is stashed on `app.state`.
    app.state.agent_bundle_path = install_files.build_agent_bundle()
    asyncio.create_task(_refresh_cache_forever())
