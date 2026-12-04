"""Serves the install.sh one-liner and the agent bundle tarball.

`install/install.sh` (Task 14) tells a bare node to:
  curl -fsSL "${CENTRAL_URL}/install/install.sh" | sudo bash -s -- ...
which then itself does:
  curl -fsSL "${CENTRAL_URL}/install/agent-bundle.tar.gz" | ... (see below)
  tar -xzf <bundle> -C /opt/gost-agent
This module is the server-side half of that handshake.
"""

import os
import tarfile
import tempfile
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, PlainTextResponse

router = APIRouter(prefix="/install")

# server/app/routers/install_files.py -> parents[3] is the repo root (the
# directory containing both `install/` and `agent/`).
_REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALL_SH_PATH = _REPO_ROOT / "install" / "install.sh"

# The agent's own code imports as `from gost_agent.X import Y` and
# `gost-agent.service` (embedded in install.sh) sets
# `PYTHONPATH=/opt/gost-agent`, so after `tar -xzf ... -C /opt/gost-agent`
# there must be a `/opt/gost-agent/gost_agent/__init__.py`. That means the
# tarball's root must be `gost_agent/` itself, NOT `agent/gost_agent/` --
# archiving with `arcname="gost_agent"` below (rather than archiving the
# whole `agent/` tree as-is) is what guarantees that.
_AGENT_PACKAGE_DIR = _REPO_ROOT / "agent" / "gost_agent"


def build_agent_bundle() -> Path:
    """Build the agent bundle tarball into a fresh temp file and return its path.

    Called once at app startup (see `main.py`'s startup event), not per
    request -- the returned path is stashed on `app.state` and reused by
    every `GET /install/agent-bundle.tar.gz` request.
    """
    fd, tmp_path_str = tempfile.mkstemp(suffix=".tar.gz", prefix="gost-agent-bundle-")
    os.close(fd)
    tmp_path = Path(tmp_path_str)

    def _exclude_pycache(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if "__pycache__" in tarinfo.name or tarinfo.name.endswith(".pyc"):
            return None
        return tarinfo

    with tarfile.open(tmp_path, "w:gz") as tar:
        # arcname="gost_agent" (not the default, which would use
        # _AGENT_PACKAGE_DIR's absolute/relative path) is what puts
        # gost_agent/ at the tar root instead of nesting it under agent/.
        tar.add(_AGENT_PACKAGE_DIR, arcname="gost_agent", filter=_exclude_pycache)
    return tmp_path


@router.get("/install.sh")
def get_install_sh() -> PlainTextResponse:
    return PlainTextResponse(INSTALL_SH_PATH.read_text(), media_type="text/x-shellscript")


@router.get("/agent-bundle.tar.gz")
def get_agent_bundle(request: Request) -> FileResponse:
    return FileResponse(
        request.app.state.agent_bundle_path,
        media_type="application/gzip",
        filename="agent-bundle.tar.gz",
    )
