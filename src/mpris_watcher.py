"""Playback event source for DJ Ruby.

Fresh Apple Music telemetry from the browser bridge (MusicKit or DOM fallback)
is authoritative because Firefox's MPRIS implementation does not expose
``mpris:length``. When browser telemetry is stale or unavailable, the watcher
falls back to Firefox MPRIS through playerctl.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import AsyncIterator

from .browser_bridge import PlaybackTelemetry

LOGGER = logging.getLogger(__name__)

_SEPARATOR = "\x1f"
_FORMAT = _SEPARATOR.join(
    (
        "{{status}}",
        "{{title}}",
        "{{artist}}",
        "{{album}}",
        "{{position}}",
        "{{mpris:length}}",
    )
)

TelemetryProvider = Callable[[], Awaitable[PlaybackTelemetry | None]]


class EventType(str, Enum):
    TRACK_STARTED = "TRACK_STARTED"
    TRACK_OUTRO = "TRACK_OUTRO"
    PLAYBACK_PAUSED = "PLAYBACK_PAUSED"
    PLAYBACK_RESUMED = "PLAYBACK_RESUMED"


@dataclass(frozen=True, slots=True)
class MprisEvent:
    event_type: EventType
    player: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    position: float | None = None
    length: float | None = None
    remaining: float | None = None
    source: str = "mpris"

    @property
    def track_key(self) -> tuple[str, str]:
        return (self.title.casefold(), self.artist.casefold())


@dataclass(slots=True)
class _Snapshot:
    player: str
    status: str
    title: str
    artist: str
    album: str
    position_us: float | None
    length_us: float | None
    remaining_us: float | None = None
    source: str = "mpris"


class MprisWatcher:
    """Yield normalized playback events from browser telemetry or MPRIS."""

    def __init__(
        self,
        poll_interval: float = 0.75,
        rescan_interval: float = 3.0,
        outro_trigger_seconds: float = 12.0,
        command_timeout: float = 2.0,
        telemetry_provider: TelemetryProvider | None = None,
    ) -> None:
        self.poll_interval = poll_interval
        self.rescan_interval = rescan_interval
        self.outro_trigger_seconds = outro_trigger_seconds
        self.command_timeout = command_timeout
        self.telemetry_provider = telemetry_provider

    async def events(self) -> AsyncIterator[MprisEvent]:
        players: list[str] = []
        last_scan = 0.0
        last_started_key: tuple[str, str] | None = None
        last_started_at = 0.0
        last_playing: bool | None = None
        outro_fired_key: tuple[str, str] | None = None

        while True:
            telemetry = await self._read_telemetry()
            mpris_snapshot, players, last_scan = await self._read_mpris_snapshot(
                players, last_scan
            )
            if (
                telemetry is not None
                and telemetry.title
                and telemetry.is_playing is not None
            ):
                snapshot: _Snapshot | None = self._snapshot_from_telemetry(telemetry)
                snapshot = self._merge_mpris_timing(snapshot, mpris_snapshot)
            else:
                snapshot = mpris_snapshot
                if snapshot is None:
                    players = []
                    last_scan = 0.0

            if snapshot is None:
                await asyncio.sleep(self.poll_interval)
                continue

            status = snapshot.status.casefold()
            key = (snapshot.title.casefold(), snapshot.artist.casefold())

            if status == "playing" and snapshot.title:
                if key != last_started_key:
                    last_started_key = key
                    outro_fired_key = None
                    last_playing = True
                    last_started_at = time.monotonic()
                    yield self._event(EventType.TRACK_STARTED, snapshot)
                elif last_playing is False:
                    last_playing = True
                    yield self._event(EventType.PLAYBACK_RESUMED, snapshot)

                position = self._seconds(snapshot.position_us)
                length = self._seconds(snapshot.length_us)
                remaining = self._seconds(snapshot.remaining_us)
                if remaining is None and position is not None and length is not None:
                    remaining = max(0.0, length - position)
                if (
                    remaining is not None
                    and 0 < remaining <= self.outro_trigger_seconds
                    and outro_fired_key != key
                    and time.monotonic() - last_started_at >= 3.0
                ):
                    outro_fired_key = key
                    yield self._event(
                        EventType.TRACK_OUTRO,
                        snapshot,
                        position=position,
                        length=length,
                        remaining=remaining,
                    )
            elif status == "paused":
                if (
                    last_playing is True
                    and last_started_key is not None
                    and key == last_started_key
                ):
                    last_playing = False
                    yield self._event(EventType.PLAYBACK_PAUSED, snapshot)
                else:
                    last_playing = False
            else:
                # Stopped or an unknown state. Do not manufacture a pause event.
                last_playing = None

            await asyncio.sleep(self.poll_interval)

    async def _read_telemetry(self) -> PlaybackTelemetry | None:
        if self.telemetry_provider is None:
            return None
        try:
            return await self.telemetry_provider()
        except Exception:
            LOGGER.exception("Browser telemetry provider failed")
            return None

    @staticmethod
    def _snapshot_from_telemetry(telemetry: PlaybackTelemetry) -> _Snapshot:
        return _Snapshot(
            player=telemetry.source or "browser",
            status="Playing" if telemetry.is_playing else "Paused",
            title=telemetry.title,
            artist=telemetry.artist,
            album=telemetry.album,
            position_us=(
                telemetry.position * 1_000_000.0
                if telemetry.position is not None
                else None
            ),
            length_us=(
                telemetry.duration * 1_000_000.0
                if telemetry.duration is not None
                else None
            ),
            remaining_us=(
                telemetry.remaining * 1_000_000.0
                if telemetry.remaining is not None
                else None
            ),
            source=telemetry.source or "browser",
        )

    @staticmethod
    def _suspect_identity(title: str, artist: str) -> bool:
        """True when scraped identity is clearly malformed (not just different)."""
        title_key = title.strip().casefold()
        artist_key = artist.strip().casefold()
        if not title_key or title_key in {"playing next", "up next", "next", "queue"}:
            return True
        if artist_key and title_key == artist_key:
            return True
        if artist_key and title_key.endswith(" " + artist_key):
            return True
        if " \u2014 " in artist_key or " \u2013 " in artist_key:
            return True
        if artist_key.count(title_key) >= 2:
            return True
        return False

    @staticmethod
    def _merge_mpris_timing(
        telemetry_snapshot: _Snapshot, mpris_snapshot: _Snapshot | None
    ) -> _Snapshot:
        """Use Firefox's MPRIS identity and duration when they corroborate.

        The DOM scraper can pack "Title Artist" into the title and duplicate
        the secondary line; when that happens MPRIS is the cleaner identity.
        MusicKit's audio element can also report the length of a preloaded
        queue item, so MPRIS wins when the titles match.
        """
        if mpris_snapshot is None or not mpris_snapshot.title:
            return telemetry_snapshot

        telemetry_title = telemetry_snapshot.title.casefold()
        mpris_title = mpris_snapshot.title.casefold()
        if telemetry_title != mpris_title and MprisWatcher._suspect_identity(
            telemetry_snapshot.title, telemetry_snapshot.artist
        ):
            telemetry_snapshot.title = mpris_snapshot.title
            telemetry_snapshot.artist = mpris_snapshot.artist
            telemetry_snapshot.album = (
                mpris_snapshot.album or telemetry_snapshot.album
            )
            telemetry_title = mpris_title

        if telemetry_title != mpris_title:
            return telemetry_snapshot
        if not mpris_snapshot.length_us or mpris_snapshot.length_us <= 0:
            return telemetry_snapshot
        telemetry_snapshot.length_us = mpris_snapshot.length_us
        if telemetry_snapshot.position_us is None:
            telemetry_snapshot.position_us = mpris_snapshot.position_us
        telemetry_snapshot.remaining_us = None
        return telemetry_snapshot

    async def _read_mpris_snapshot(
        self, players: list[str], last_scan: float
    ) -> tuple[_Snapshot | None, list[str], float]:
        now = time.monotonic()
        if not players or now - last_scan >= self.rescan_interval:
            players = await self._list_firefox_players()
            last_scan = now

        if not players:
            return None, players, last_scan

        snapshots: list[_Snapshot] = []
        for player in players:
            snapshot = await self._read_player_snapshot(player)
            if snapshot is not None:
                snapshots.append(snapshot)
        if not snapshots:
            return None, players, last_scan

        playing = [s for s in snapshots if s.status.casefold() == "playing"]
        return (playing[0] if playing else snapshots[0]), players, last_scan

    @staticmethod
    def _event(
        event_type: EventType,
        snapshot: _Snapshot,
        *,
        position: float | None = None,
        length: float | None = None,
        remaining: float | None = None,
    ) -> MprisEvent:
        if position is None:
            position = MprisWatcher._seconds(snapshot.position_us)
        if length is None:
            length = MprisWatcher._seconds(snapshot.length_us)
        if remaining is None:
            remaining = MprisWatcher._seconds(snapshot.remaining_us)
        if remaining is None and position is not None and length and length > 0:
            remaining = max(0.0, length - position)
        return MprisEvent(
            event_type=event_type,
            player=snapshot.player,
            title=snapshot.title,
            artist=snapshot.artist,
            album=snapshot.album,
            position=position,
            length=length,
            remaining=remaining,
            source=snapshot.source,
        )

    @staticmethod
    def _seconds(microseconds: float | None) -> float | None:
        if microseconds is None:
            return None
        return microseconds / 1_000_000.0

    async def _list_firefox_players(self) -> list[str]:
        """Players to read: Firefox + Sidra + Spotify + VLC (+ any MPRIS player)."""
        output = await self._run_playerctl("--list-all")
        if not output:
            return []
        players = [line.strip() for line in output.splitlines() if line.strip()]
        supported = ("firefox", "spotify", "vlc", "sidra")
        selected = [p for p in players if p.casefold().startswith(supported)]
        return selected or players

    async def _read_player_snapshot(self, player: str) -> _Snapshot | None:
        if player.casefold() == "sidra":
            try:
                from .sidra_bridge import sidra_snapshot
                status, title, artist, album, pos, length, source = await sidra_snapshot()
                return _Snapshot(
                    player=player, status=status, title=title, artist=artist,
                    album=album, position_us=pos, length_us=length, source=source,
                )
            except Exception:
                LOGGER.exception("Sidra MPRIS read failed")
                return None
        output = await self._run_playerctl(
            f"--player={player}", f"--format={_FORMAT}", "metadata"
        )
        if not output:
            return None
        fields = output.rstrip("\r\n").split(_SEPARATOR)
        if len(fields) < 5:
            return None
        # playerctl omits trailing empty fields (mpris:length is often blank),
        # so pad instead of rejecting the snapshot.
        while len(fields) < 6:
            fields.append("")
        status, title, artist, album, position, length = (
            field.strip() for field in fields[:6]
        )
        # playerctl's `{{position}}` in `metadata` output is already microseconds
        # (unlike the separate `playerctl position` command, which prints seconds).
        position_micros = self._number(position)
        return _Snapshot(
            player=player,
            status=status or "Stopped",
            title=title,
            artist=artist,
            album=album,
            position_us=position_micros,
            length_us=self._number(length),
            source="mpris",
        )

    @staticmethod
    def _number(value: str) -> float | None:
        try:
            return float(value) if value else None
        except ValueError:
            return None

    async def _run_playerctl(self, *args: str) -> str | None:
        try:
            process = await asyncio.create_subprocess_exec(
                "playerctl",
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            LOGGER.error("playerctl is not installed")
            await asyncio.sleep(self.poll_interval)
            return None
        except OSError as exc:
            LOGGER.warning("Could not start playerctl: %s", exc)
            return None

        try:
            stdout, _stderr = await asyncio.wait_for(
                process.communicate(), timeout=self.command_timeout
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            LOGGER.debug("playerctl timed out: %s", " ".join(args))
            return None
        except asyncio.CancelledError:
            process.kill()
            await process.wait()
            raise

        if process.returncode != 0:
            return None
        return stdout.decode("utf-8", errors="replace").strip()
