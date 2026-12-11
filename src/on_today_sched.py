"""Morning scheduler: auto-curate today's setlist."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from .config import Settings
from .on_today import MORNING_HOUR, cache_path, get_or_build

LOGGER = logging.getLogger(__name__)


async def on_today_scheduler(settings: Settings, orchestrator, stop_event: asyncio.Event,
                             check_seconds: float = 300.0) -> None:
    state_dir = settings.state_dir
    while not stop_event.is_set():
        try:
            now = datetime.now()
            if now.hour >= MORNING_HOUR:
                day_cache = cache_path(state_dir)
                if not day_cache.exists():
                    db = state_dir / "listening.db"
                    mood = getattr(orchestrator, "mood", "") or ""
                    mix = get_or_build(db_path=db, state_dir=state_dir,
                                       mood=mood, rebuild=True)
                    LOGGER.info(
                        "On Today ready for %s: %d tracks (mood=%s)",
                        mix.day, len(mix.tracks), mix.mood or "none",
                    )
        except Exception:
            LOGGER.exception("On Today scheduler check failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=check_seconds)
        except asyncio.TimeoutError:
            pass
