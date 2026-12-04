"""gost_agent: the node agent half of the gost proxy manager.

This package is deployed standalone to each proxied server (e.g. copied
to ``/opt/gost-agent/gost_agent``) and run directly with the stdlib-only
Python interpreter already present on the box -- no ``pip install`` step.
It has no dependency on, and no import relationship with, the central
control server's ``server`` package.
"""
