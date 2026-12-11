"""Continuous listening telemetry scanner (apple + youtube + mpv)."""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from typing import Any

from .listening import ListeningTracker, _is_youtube

LOGGER = logging.getLogger(__name__)

SEPARATOR = "\x1f"


async def _run(cmd: list[str], timeout: float = 4.0) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (OSError, asyncio.TimeoutError):
        return ""
    if proc.returncode != 0:
        return ""
    return out.decode("utf-8", errors="replace").strip()


async def _scan_apple(bridge: Any, tracker: ListeningTracker) -> None:
    try:
        state = await bridge.get_playback_state()
    except Exception:
        return
    if state is None or not (state.title or "").strip():
        return
    # Only apple music bridge, not Firefox youtube MPRIS (that's playerctl side)
    source_hint = (getattr(state, "source", "") or "").lower()
    if "youtube" in source_hint or "yt" in source_hint:
        return
    tracker.observe(
        source_key="apple_music:firefox",
        source="apple_music",
        title=state.title,
        artist=getattr(state, "artist", "") or "",
        position=getattr(state, "position", None),
        duration=getattr(state, "duration", None),
        is_playing=bool(getattr(state, "is_playing", True)),
        url="https://music.apple.com/",
        player="firefox",
    )


async def _scan_playerctl(tracker: ListeningTracker) -> None:
    if shutil.which("playerctl") is None:
        return
    players_raw = await _run(["playerctl", "-l"], timeout=3)
    players = [p.strip() for p in players_raw.splitlines() if p.strip()
               and "No players" not in p]
    for player in players:
        status = (await _run(["playerctl", "-p", player, "status"], timeout=3)).lower()
        if status != "playing":
            continue
        fmt = SEPARATOR.join((
            "{{title}}", "{{artist}}", "{{album}}", "{{mpris:length}}",
            "{{xesam:url}}",
        ))
        meta_raw = await _run(["playerctl", "-p", player, "metadata", "--format", fmt], timeout=3)
        if not meta_raw:
            continue
        parts = meta_raw.split(SEPARATOR)
        title = parts[0].strip() if len(parts) > 0 else ""
        artist = parts[1].strip() if len(parts) > 1 else ""
        album = parts[2].strip() if len(parts) > 2 else ""
        length_us = parts[3].strip() if len(parts) > 3 else ""
        url = parts[4].strip() if len(parts) > 4 else ""
        if not title:
            continue
        try:
            duration = float(length_us) / 1_000_000 if length_us else None
        except ValueError:
            duration = None
        position_raw = await _run(["playerctl", "-p", player, "position"], timeout=3)
        try:
            position = float(position_raw) if position_raw else None
        except ValueError:
            position = None
        source_guess = "youtube" if _is_youtube(url, player) else ""
        if source_guess != "youtube":
            # Apple Music in Firefox comes from the browser bridge; don't
            # double count. Other players aren't part of this telemetry.
            if player.lower() == "firefox":
                continue
            if not _is_youtube(url, player, source_guess):
                continue
        tracker.observe(
            source_key=f"playerctl:{player}",
            source="youtube",
            title=title, artist=artist, position=position,
            duration=duration, is_playing=True, url=url, player=player,
        )


async def scan_loop(bridge: Any, tracker: ListeningTracker,
                    stop_event: asyncio.Event, interval: float = 5.0) -> None:
    while not stop_event.is_set():
        try:
            await _scan_apple(bridge, tracker)
        except Exception:
            LOGGER.debug("apple listening scan failed", exc_info=True)
        try:
            await _scan_playerctl(tracker)
        except Exception:
            LOGGER.debug("playerctl listening scan failed", exc_info=True)
        try:
            tracker.finalize_idle(idle_seconds=240)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    tracker.flush()
