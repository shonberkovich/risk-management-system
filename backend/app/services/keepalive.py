"""Keep-alive heartbeat for the free Render deployment (see render.yaml).

Render spins a free web service down after 15 minutes without inbound traffic, and
the first request after that waits ~1 minute for a cold start. This loop GETs the
server's own public /api/health every `keepalive_interval_seconds` — through Render's
proxy, so it counts as inbound traffic — around the clock.

It used to stop at night and leave the morning wake-up to a GitHub Actions schedule,
because a sleeping server can't ping itself. GitHub ran that schedule only 1-5 times a
day at unpredictable hours, so the site was often still asleep in the morning. Never
sleeping needs no outside wake-up. It uses up to 744 of Render's 750 free instance
hours a month, so the same Render workspace has no room for a second free service.

/api/health never touches the database, so the heartbeat doesn't keep the Neon
database awake (its free tier counts active compute hours separately).
"""
from __future__ import annotations

import asyncio
import logging
import sys

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


def _base_url() -> str:
    return (settings.keepalive_url or settings.render_external_url).rstrip("/")


async def _heartbeat_loop(url: str) -> None:
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            await asyncio.sleep(settings.keepalive_interval_seconds)
            try:
                await client.get(url)
            except Exception:
                logger.warning("keep-alive: heartbeat to %s failed", url, exc_info=True)


def start_keepalive() -> asyncio.Task[None] | None:
    """Called from app/main.py's lifespan. None (nothing to cancel) when no public
    URL is configured — i.e. local dev — or under pytest."""
    base = _base_url()
    if not base or "pytest" in sys.modules:
        return None
    return asyncio.create_task(_heartbeat_loop(f"{base}/api/health"))
