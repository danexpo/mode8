"""mode8.studio: local, token-protected web studio (Starlette + WebSocket) over a Mode 8 project.

Install the optional dependencies with ``pip install "mode8[studio]"``. Importing this package is
always safe; :func:`create_app` / :func:`run_studio` raise a clear error when they are missing.
"""
from __future__ import annotations

from .app import DEFAULT_HOST, DEFAULT_PORT, LICENSE, SOURCE_URL, STATIC_DIR, create_app, run_studio
from .jobs import JobManager

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "LICENSE",
    "SOURCE_URL",
    "STATIC_DIR",
    "JobManager",
    "create_app",
    "run_studio",
]
