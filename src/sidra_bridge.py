"""Sidra (Apple Music on Linux) playback access for DJ Ruby.

Sidra is an Electron Apple Music client exposing
``org.mpris.MediaPlayer2.sidra`` over MPRIS. Unlike Firefox, its MPRIS
metadata includes length, artwork, genre, and a full **track list**; its
PipeWire stream is named ``sidra``. This module reads currently playing
data, playback status, position, and the true up-next track.

Source integration only: nothing here controls or modifies Sidra.
"""
from __future__ import annotations

import asyncio
import json
import logging

LOGGER = logging.getLogger(__name__)

SIDRA_BUS = "org.mpris.MediaPlayer2.sidra"
SIDRA_PATH = "/org/mpris/MediaPlayer2"
MPRIS_PLAYER = "org.mpris.MediaPlayer2.Player"
MPRIS_TRACKLIST = "org.mpris.MediaPlayer2.TrackList"


async def _run(args: list[str], timeout: float = 3.0) -> str:
    try:
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except (FileNotFoundError, OSError):
        return ""
    try:
        stdout, _stderr = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        return ""
    if process.returncode != 0:
        return ""
    return stdout.decode("utf-8", errors="replace").strip()


async def _busctl_json(args: list[str], timeout: float = 3.0) -> object | None:
    output = await _run(["busctl", "--user", "-j", *args], timeout)
    if not output:
        return None
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return None
    return data


def _variant(data: object | None) -> object | None:
    if isinstance(data, dict) and "data" in data:
        return data.get("data")
    return None


async def sidra_running() -> bool:
    return bool(await _busctl_json(
        ["get-property", SIDRA_BUS, SIDRA_PATH, MPRIS_PLAYER, "PlaybackStatus"]
    ))


def _artist(value: object | None) -> str:
    if isinstance(value, list):
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    return str(value or "").strip()


def _title_artist(meta: dict) -> tuple[str, str]:
    title = str(meta.get("xesam:title") or "").strip()
    artist = _artist(meta.get("xesam:artist"))
    return title, artist


async def _metadata() -> dict:
    data = _variant(await _busctl_json(
        ["get-property", SIDRA_BUS, SIDRA_PATH, MPRIS_PLAYER, "Metadata"]
    ))
    if not isinstance(data, dict):
        return {}
    return {k: (v.get("data") if isinstance(v, dict) else v) for k, v in data.items()}


async def sidra_snapshot() -> tuple[str, str, str, str, float | None, float | None, str]:
    """(status, title, artist, album, position_us, length_us, source)."""
    status_data = _variant(await _busctl_json(
        ["get-property", SIDRA_BUS, SIDRA_PATH, MPRIS_PLAYER, "PlaybackStatus"]
    ))
    status = str(status_data or "Stopped")
    meta = await _metadata()
    title, artist = _title_artist(meta)
    album = str(meta.get("xesam:album") or "").strip()
    length = meta.get("mpris:length")
    length_us = float(length) if isinstance(length, (int, float)) and length > 0 else None
    pos_data = _variant(await _busctl_json(
        ["get-property", SIDRA_BUS, SIDRA_PATH, MPRIS_PLAYER, "Position"]
    ))
    position_us = float(pos_data) if isinstance(pos_data, (int, float)) and pos_data >= 0 else None
    return status, title, artist, album, position_us, length_us, "sidra"


async def _tracklist() -> list[str]:
    data = _variant(await _busctl_json(
        ["get-property", SIDRA_BUS, SIDRA_PATH, MPRIS_TRACKLIST, "Tracks"]
    ))
    if not isinstance(data, list):
        return []
    return [str(p) for p in data if str(p).strip()]


async def _tracks_metadata(paths: list[str]) -> list[dict]:
    if not paths:
        return []
    args = [
        "call", SIDRA_BUS, SIDRA_PATH, MPRIS_TRACKLIST, "GetTracksMetadata",
        "ao", str(len(paths)), *paths,
    ]
    data = _variant(await _busctl_json(args))
    if isinstance(data, list) and data and isinstance(data[0], list):
        data = data[0] if isinstance(data[0], list) else data
    # busctl returns aa{sv}; the outer array holds one result set per call.
    if not isinstance(data, list):
        return []
    metas: list[dict] = []
    for entry in data:
        if isinstance(entry, dict):
            metas.append({
                k: (v.get("data") if isinstance(v, dict) else v)
                for k, v in entry.items()
            })
        elif isinstance(entry, list):
            inner: list[dict] = []
            for sub in entry:
                if isinstance(sub, dict):
                    inner.append({
                        k: (v.get("data") if isinstance(v, dict) else v)
                        for k, v in sub.items()
                    })
            if inner:
                metas.extend(inner)
    return metas


async def sidra_up_next(
    current_title: str = "", current_artist: str = ""
) -> tuple[str, str] | None:
    """The real next track from Sidra's track list, if we can find one."""
    try:
        tracks = await _tracklist()
        if not tracks:
            return None
        meta = await _metadata()
        current_id = str(meta.get("mpris:trackid") or "").strip()
        current_key = (
            current_title.strip().casefold(), current_artist.strip().casefold()
        )

        index = -1
        if current_id and current_id in tracks:
            index = tracks.index(current_id)
        else:
            # Find current track by matching title/artist in track metadata.
            metas = await _tracks_metadata(tracks)
            for i, m in enumerate(metas):
                t, a = _title_artist(m)
                if (t.casefold(), a.casefold()) == current_key:
                    index = i
                    break
                if current_key[0] and t.casefold() == current_key[0]:
                    index = i
                    break
        if index < 0 or index + 1 >= len(tracks):
            return None

        next_path = tracks[index + 1]
        next_meta_list = await _tracks_metadata([next_path])
        if not next_meta_list:
            return None
        title, artist = _title_artist(next_meta_list[0])
        if not title:
            return None
        # Don't return the currently playing track.
        cur_title, _ = _title_artist(meta)
        if title.casefold() == cur_title.casefold():
            return None
        return title, artist
    except Exception:
        LOGGER.debug("Sidra up-next query failed", exc_info=True)
        return None
