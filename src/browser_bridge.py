"""Shared browser bridge for the Apple Music userscript.

One loopback HTTP server provides:
  * WebSocket upgrades on / and /ws
  * HTTP POST /state as a fallback for CSP-restricted WebSockets

The bridge holds the freshest playback telemetry and the next queued track.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
import logging
import math
import time
from dataclasses import dataclass
from typing import Any

from aiohttp import WSMsgType, web

LOGGER = logging.getLogger(__name__)

_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
}


@dataclass(frozen=True, slots=True)
class UpNext:
    title: str
    artist: str
    received_at: float


@dataclass(frozen=True, slots=True)
class PlaybackTelemetry:
    title: str
    artist: str
    album: str
    position: float | None
    duration: float | None
    remaining: float | None
    is_playing: bool | None
    source: str
    received_at: float
    next_title: str = ""
    next_artist: str = ""


class BrowserBridge:
    """Loopback-only bridge for MusicKit/DOM playback telemetry."""

    def __init__(
        self,
        host: str,
        port: int,
        stale_after: float = 5.0,
        next_stale_after: float = 120.0,
        explicit_next_stale_after: float = 900.0,
    ) -> None:
        self.host = host
        self.port = port
        self.stale_after = stale_after
        self.next_stale_after = next_stale_after
        self.explicit_next_stale_after = explicit_next_stale_after
        self._telemetry: PlaybackTelemetry | None = None
        self._up_next: UpNext | None = None
        self._consumed_next_key: tuple[str, str] | None = None
        self._lock = asyncio.Lock()
        self._ws_clients: set[web.WebSocketResponse] = set()
        self.enabled = True
        self.control_state: dict = {}
        self.last_line: str = ""
        self.last_trigger: str = ""
        self.current_track: tuple[str, str] = ("", "")
        self._control_handler: Any = None
        self._on_today_provider: Any = None
        self.level_source: Any = None      # src.levels.LevelSource
        self._speaking_fn: Any = None      # callable -> bool

    def set_control_handler(self, handler: Any) -> None:
        self._control_handler = handler

    def set_on_today_provider(self, provider: Any) -> None:
        self._on_today_provider = provider

    def set_level_source(self, source: Any, speaking_fn: Any) -> None:
        self.level_source = source
        self._speaking_fn = speaking_fn

    async def serve(self) -> None:
        app = web.Application(client_max_size=32 * 1024)
        app.router.add_get("/", self._handle_websocket)
        app.router.add_get("/ws", self._handle_websocket)
        app.router.add_post("/state", self._handle_http_state)
        app.router.add_route("OPTIONS", "/state", self._handle_options)
        app.router.add_get("/health", self._handle_health)
        app.router.add_get("/status", self._handle_status)
        app.router.add_get("/on_today", self._handle_on_today)
        app.router.add_get("/sinks", self._handle_sinks)
        app.router.add_get("/levels", self._handle_levels)
        app.router.add_get("/easyeffects", self._handle_easyeffects)
        app.router.add_post("/control", self._handle_control)
        app.router.add_route("OPTIONS", "/control", self._handle_options)

        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        LOGGER.info(
            "Browser bridge listening on http://%s:%d (ws /, /ws; POST /state)",
            self.host,
            self.port,
        )
        try:
            site = web.TCPSite(runner, self.host, self.port)
            await site.start()
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()

    async def _handle_health(self, _request: web.Request) -> web.Response:
        telemetry = await self.get_playback_state()
        up_next = await self.get_up_next(
            telemetry.title if telemetry else "",
            telemetry.artist if telemetry else "",
        )
        return web.json_response(
            {
                "ok": True,
                "enabled": self.enabled,
                "telemetry": telemetry is not None,
                "title": telemetry.title if telemetry else "",
                "artist": telemetry.artist if telemetry else "",
                "source": telemetry.source if telemetry else "",
                "position": telemetry.position if telemetry else None,
                "duration": telemetry.duration if telemetry else None,
                "remaining": telemetry.remaining if telemetry else None,
                "is_playing": telemetry.is_playing if telemetry else None,
                "bridge_source": telemetry.source if telemetry else "",
                "next_title": up_next.title if up_next else "",
                "next_artist": up_next.artist if up_next else "",
                **self.control_state,
            },
            headers=_CORS_HEADERS,
        )

    async def _handle_options(self, _request: web.Request) -> web.Response:
        return web.Response(status=204, headers=_CORS_HEADERS)

    async def send_to_browser(self, message: dict) -> int:
        sent = 0
        for client in list(self._ws_clients):
            try:
                await client.send_json(message)
                sent += 1
            except Exception:
                self._ws_clients.discard(client)
        return sent

    async def _handle_status(self, _request: web.Request) -> web.Response:
        telemetry = await self.get_playback_state()
        up_next = await self.get_up_next(
            telemetry.title if telemetry else "",
            telemetry.artist if telemetry else "",
        )
        effective_title = self.current_track[0] or (telemetry.title if telemetry else "")
        effective_artist = self.current_track[1] or (
            telemetry.artist if telemetry else ""
        )
        return web.json_response(
            {
                "ok": True,
                "service": "dj-ruby",
                "enabled": self.enabled,
                "telemetry": telemetry is not None,
                "title": effective_title,
                "artist": effective_artist,
                "album": telemetry.album if telemetry else "",
                "position": telemetry.position if telemetry else None,
                "duration": telemetry.duration if telemetry else None,
                "remaining": telemetry.remaining if telemetry else None,
                "is_playing": telemetry.is_playing if telemetry else None,
                "next_title": up_next.title if up_next else "",
                "next_artist": up_next.artist if up_next else "",
                **self.control_state,
            },
            headers=_CORS_HEADERS,
        )

    async def _handle_levels(self, _request: web.Request) -> web.Response:
        speaking = False
        if callable(self._speaking_fn):
            try:
                speaking = bool(self._speaking_fn())
            except Exception:  # noqa: BLE001
                speaking = False
        if self.level_source is None:
            zeros = [0] * 24
            payload = {"ok": True, "bands": zeros, "peak": 0, "speaking": speaking,
                       "available": False, "error": "levels not ready"}
        else:
            payload = self.level_source.snapshot(
                speaking=speaking, enabled=self.enabled,
            )
        return web.json_response(payload, headers=_CORS_HEADERS)

    async def _handle_sinks(self, _request: web.Request) -> web.Response:
        sinks = await self._list_sinks()
        return web.json_response({"ok": True, "sinks": sinks}, headers=_CORS_HEADERS)

    async def _list_sinks(self) -> list[dict]:
        pactl = shutil.which("pactl")
        if pactl is None:
            return []
        try:
            process = await asyncio.create_subprocess_exec(
                pactl, "--format=json", "list", "sinks",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=3)
        except (OSError, TimeoutError):
            return []
        try:
            data = json.loads(stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return []
        default_name = ""
        try:
            proc = await asyncio.create_subprocess_exec(
                pactl, "get-default-sink",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=2)
            default_name = out.decode("utf-8", errors="replace").strip()
        except (OSError, TimeoutError):
            default_name = ""
        sinks = []
        for sink in data if isinstance(data, list) else []:
            if not isinstance(sink, dict):
                continue
            name = str(sink.get("name", ""))
            sinks.append({
                "name": name,
                "description": sink.get("description", ""),
                "monitor_source": sink.get("monitor_source", ""),
                "is_default": name == default_name,
            })
        return sinks

    async def _handle_easyeffects(self, _request: web.Request) -> web.Response:
        presets = self._list_easyeffects_presets()
        return web.json_response({"ok": True, "presets": presets}, headers=_CORS_HEADERS)

    def _list_easyeffects_presets(self) -> list[str]:
        presets: list[str] = []
        output_dir = Path.home() / ".config" / "easyeffects" / "output"
        try:
            presets = sorted(p.stem for p in output_dir.glob("*.json") if p.is_file())
        except OSError:
            presets = []
        return presets

    async def _handle_on_today(self, request: web.Request) -> web.Response:
        mix: dict = {}
        if callable(self._on_today_provider):
            try:
                result = await self._on_today_provider()
                mix = result if isinstance(result, dict) else {}
            except Exception:
                LOGGER.exception("on_today provider failed")
        return web.json_response({"ok": True, "mix": mix}, headers=_CORS_HEADERS)

    async def _handle_control(self, request: web.Request) -> web.Response:
        try:
            raw = await request.text()
            payload = json.loads(raw) if raw else {}
        except (TypeError, json.JSONDecodeError):
            return web.json_response(
                {"ok": False, "error": "invalid JSON"},
                status=400,
                headers=_CORS_HEADERS,
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"ok": False, "error": "JSON object required"},
                status=400,
                headers=_CORS_HEADERS,
            )
        handler = self._control_handler
        if handler is None:
            return web.json_response(
                {"ok": False, "error": "control handler not ready"},
                status=503,
                headers=_CORS_HEADERS,
            )
        try:
            result = await handler(payload)
        except Exception as exc:
            LOGGER.exception("Bridge control request failed")
            return web.json_response(
                {"ok": False, "error": str(exc)},
                status=500,
                headers=_CORS_HEADERS,
            )
        if isinstance(result, dict):
            body = {"ok": True, **result}
            if isinstance(body.get("enabled"), bool):
                self.enabled = body["enabled"]
        else:
            body = {"ok": True, "enabled": bool(result)}
        return web.json_response(body, headers=_CORS_HEADERS)

    async def _handle_http_state(self, request: web.Request) -> web.Response:
        try:
            raw = await request.text()
        except Exception as exc:
            return web.json_response(
                {"ok": False, "error": f"could not read body: {exc}"},
                status=400,
                headers=_CORS_HEADERS,
            )
        if len(raw) > 32 * 1024:
            return web.json_response(
                {"ok": False, "error": "payload too large"},
                status=413,
                headers=_CORS_HEADERS,
            )
        try:
            message = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return web.json_response(
                {"ok": False, "error": "invalid JSON"},
                status=400,
                headers=_CORS_HEADERS,
            )
        if not isinstance(message, dict):
            return web.json_response(
                {"ok": False, "error": "JSON object required"},
                status=400,
                headers=_CORS_HEADERS,
            )
        await self._ingest_message(message)
        return web.json_response({"ok": True}, headers=_CORS_HEADERS)

    async def _handle_websocket(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Upgrade", "").lower() != "websocket":
            return web.json_response(
                {
                    "ok": True,
                    "service": "dj-cara-bridge",
                    "websocket": ["/", "/ws"],
                    "state": "/state",
                },
                headers=_CORS_HEADERS,
            )

        websocket = web.WebSocketResponse(
            heartbeat=20,
            max_msg_size=16 * 1024,
            compress=False,
        )
        await websocket.prepare(request)
        peer = request.remote
        LOGGER.info("Browser bridge WebSocket connected from %s", peer)
        self._ws_clients.add(websocket)
        try:
            async for message in websocket:
                if message.type == WSMsgType.TEXT:
                    if len(message.data) > 16 * 1024:
                        LOGGER.warning("Ignoring oversized browser bridge message")
                        continue
                    try:
                        payload = json.loads(message.data)
                    except (TypeError, json.JSONDecodeError):
                        LOGGER.debug("Ignoring non-JSON browser bridge message")
                        continue
                    if isinstance(payload, dict):
                        await self._ingest_message(payload)
                elif message.type == WSMsgType.ERROR:
                    LOGGER.debug("Browser bridge WebSocket error: %s", websocket.exception())
                    break
        except Exception as exc:
            LOGGER.debug("Browser bridge WebSocket client disconnected: %s", exc)
        finally:
            self._ws_clients.discard(websocket)
            LOGGER.info("Browser bridge WebSocket disconnected: %s", peer)
        return websocket

    async def _ingest_message(self, message: dict[str, Any]) -> None:
        message_type = message.get("type")
        if message_type == "playback_state":
            await self._store_playback_state(message)
        elif message_type == "queue_update":
            await self._store_queue_update(message)
        elif message_type in {"search_play", "queue_mix"}:
            # Ruby voice -> Firefox MusicKit bridge. Never invent telemetry.
            await self.send_to_browser(message)
        elif message_type == "trigger_intro":
            if callable(self._control_handler):
                await self._control_handler({"action": "speak", "source": "ruby_voice"})

    async def _store_playback_state(self, message: dict[str, Any]) -> None:
        title = self._clean_field(message.get("title"), 300)
        if not title:
            return
        artist = self._clean_field(message.get("artist"), 300)
        album = self._clean_field(message.get("album"), 300)
        position = self._seconds(message.get("position"))
        duration = self._seconds(message.get("duration"))
        remaining = self._seconds(message.get("remaining"))
        is_playing = self._bool_or_none(message.get("is_playing"))
        source = self._clean_field(message.get("source"), 40) or "browser"
        next_title = self._clean_field(message.get("next_title"), 300)
        next_artist = self._clean_field(message.get("next_artist"), 300)

        if duration is not None and duration <= 0:
            duration = None
        if position is not None and duration is not None:
            position = min(position, duration)
        if remaining is None and duration is not None and position is not None:
            remaining = max(0.0, duration - position)
        if duration is None and remaining is not None and position is not None:
            duration = position + remaining
        if remaining is not None:
            remaining = max(0.0, remaining)

        state = PlaybackTelemetry(
            title=title,
            artist=artist,
            album=album,
            position=position,
            duration=duration,
            remaining=remaining,
            is_playing=is_playing,
            source=source,
            received_at=time.monotonic(),
            next_title=next_title,
            next_artist=next_artist,
        )
        async with self._lock:
            previous = self._telemetry
            self._telemetry = state

        if (
            previous is None
            or previous.title != state.title
            or previous.artist != state.artist
            or previous.is_playing != state.is_playing
            or previous.next_title != state.next_title
            or previous.next_artist != state.next_artist
        ):
            timing = ""
            if state.position is not None and state.duration is not None:
                timing = f" ({state.position:.1f}/{state.duration:.1f}s)"
            LOGGER.info(
                "Browser playback [%s]: %s — %s%s playing=%s next=%s — %s",
                state.source,
                state.title,
                state.artist or "Unknown artist",
                timing,
                state.is_playing,
                state.next_title or "unknown",
                state.next_artist or "Unknown artist",
            )

    async def _store_queue_update(self, message: dict[str, Any]) -> None:
        title = self._clean_field(message.get("next_title"), 300)
        artist = self._clean_field(message.get("next_artist"), 300)
        if not title:
            return
        item = UpNext(title=title, artist=artist, received_at=time.monotonic())
        async with self._lock:
            previous = self._up_next
            self._up_next = item
        if previous is None or (previous.title, previous.artist) != (title, artist):
            LOGGER.info("Up next from Firefox: %s — %s", title, artist or "Unknown")

    async def get_playback_state(self) -> PlaybackTelemetry | None:
        async with self._lock:
            state = self._telemetry
        if state is None:
            return None
        if time.monotonic() - state.received_at > self.stale_after:
            return None
        return state

    async def get_up_next(
        self, current_title: str = "", current_artist: str = ""
    ) -> UpNext | None:
        now = time.monotonic()
        async with self._lock:
            candidates = self._next_candidates_locked(now)
            for item in candidates:
                key = (item.title.casefold(), item.artist.casefold())
                if key == self._consumed_next_key:
                    continue
                if (
                    item.title.casefold() == current_title.strip().casefold()
                    and item.artist.casefold() == current_artist.strip().casefold()
                ):
                    continue
                return item

        # Sidra (Apple Music) exposes its real track list; use it when no
        # Firefox/browser telemetry has supplied an up-next.
        try:
            from .sidra_bridge import sidra_up_next
            sidra_next = await sidra_up_next(current_title, current_artist)
        except Exception:
            sidra_next = None
        if sidra_next:
            title, artist = sidra_next
            key = (title.casefold(), artist.casefold())
            if key == self._consumed_next_key:
                return None
            if key == (
                current_title.strip().casefold(),
                current_artist.strip().casefold(),
            ):
                return None
            return UpNext(title=title, artist=artist, received_at=time.monotonic())
        return None

    async def clear(self) -> None:
        now = time.monotonic()
        async with self._lock:
            candidates = self._next_candidates_locked(now)
            if candidates:
                item = candidates[0]
                self._consumed_next_key = (
                    item.title.casefold(),
                    item.artist.casefold(),
                )
            self._up_next = None

    def _next_candidates_locked(self, now: float) -> list[UpNext]:
        candidates: list[UpNext] = []
        state = self._telemetry
        if (
            state is not None
            and state.next_title
            and now - state.received_at <= self.next_stale_after
        ):
            candidates.append(
                UpNext(
                    title=state.next_title,
                    artist=state.next_artist,
                    received_at=state.received_at,
                )
            )
        explicit = self._up_next
        if (
            explicit is not None
            and now - explicit.received_at <= self.explicit_next_stale_after
        ):
            if not candidates or (
                candidates[0].title.casefold(),
                candidates[0].artist.casefold(),
            ) != (explicit.title.casefold(), explicit.artist.casefold()):
                candidates.append(explicit)
        return candidates

    @staticmethod
    def _clean_field(value: Any, limit: int) -> str:
        if not isinstance(value, str):
            return ""
        return " ".join(value.split())[:limit]

    @staticmethod
    def _seconds(value: Any) -> float | None:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number) or number < 0:
            return None
        return min(number, 86_400.0)

    @staticmethod
    def _bool_or_none(value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in {0, 1}:
            return bool(value)
        if isinstance(value, str):
            lowered = value.strip().casefold()
            if lowered in {"true", "1", "playing", "yes"}:
                return True
            if lowered in {"false", "0", "paused", "no"}:
                return False
        return None
