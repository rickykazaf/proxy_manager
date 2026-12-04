"""Pytest configuration for the ``agent/`` test tree.

``gost_agent`` is deployed on target servers as a standalone,
dependency-free package (it is copied to e.g. ``/opt/gost-agent/gost_agent``
and imported directly as ``gost_agent`` -- there is no enclosing ``agent``
package). To let test modules under ``agent/tests`` do
``from gost_agent.gost_client import GostClient`` without installing the
package, make sure this directory (the parent of ``gost_agent/``) is on
``sys.path`` before any test in this tree is collected.
"""

import sys
from pathlib import Path

_AGENT_DIR = str(Path(__file__).resolve().parent)
if _AGENT_DIR not in sys.path:
    sys.path.insert(0, _AGENT_DIR)
