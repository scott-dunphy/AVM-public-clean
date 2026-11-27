"""Admin web app (FastAPI + plain HTML/JS). Build it with ``create_app()``; run with ``python -m avm.web``."""

from __future__ import annotations

from avm.web.app import FOOTER_NOTE, create_app

__all__ = ["FOOTER_NOTE", "create_app"]
