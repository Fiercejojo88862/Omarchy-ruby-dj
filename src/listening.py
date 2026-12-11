"""Listening history telemetry for DJ Ruby.

Local SQLite `listening_history`. Logs full plays, replays, skips, partial
plays + time-of-day habits from Firefox Apple Music (MusicKit bridge) and
YouTube (MPRIS / playerctl, `mpv`, or Firefox youtube URLs). Nothing leaves
the machine.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS listening_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  source TEXT NOT NULL,          -- apple_music | youtube | other
  title TEXT NOT NULL,
  artist TEXT DEFAULT '',
  track_key TEXT NOT NULL,
  kind TEXT NOT NULL,            -- full | replay | skip | partial
  position REAL,
  duration REAL,
  ratio REAL,
  hour INTEGER,
  weekday INTEGER,
  played_at REAL,
  context TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_listening_ts ON listening_history(ts DESC);
CREATE INDEX IF NOT EXISTS idx_listening_key ON listening_history(track_key);
CREATE INDEX IF NOT EXISTS idx_listening_kind ON listening_history(kind);
"""


def track_key(artist: str, title: str) -> str:
    a = re.sub(r"\s+", " ", (artist or "").strip().lower())
    t = re.sub(r"\s+", " ", (title or "").strip().lower())
    t = re.sub(r"\s*\(.*?\)\s*$", "", t)
    return f"{a} — {t}" if a else t


def _is_youtube(url: str, player: str, source_hint: str = "") -> bool:
    u = (url or "").lower()
    p = (player or "").lower()
    s = (source_hint or "").lower()
    if "youtube" in s or s == "youtube":
        return True
    if "youtu.be" in u or "youtube.com" in u or "youtube" in u:
        return True
    if p in ("mpv", "youtube", "yt", "vlc-youtube"):
        return True
    return False


@dataclass
class _Session:
    key: str
    source: str
    title: str
    artist: str
    duration: float | None = None
    started_wall: float = field(default_factory=time.time)
    started_mono: float = field(default_factory=time.monotonic)
    last_pos: float = 0.0
    max_pos: float = 0.0
    last_update_mono: float = field(default_factory=time.monotonic)
    replays: int = 0
    saw_end: bool = False
    saw_start: bool = True


class ListeningTracker:
    """Accumulates per-track sessions; emits rows on track change/finalize."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self.sessions: dict[str, _Session] = {}      # per source key

    # ------------------------------------------------------------ db
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _insert(self, row: dict) -> None:
        cols = ("ts", "source", "title", "artist", "track_key", "kind",
                "position", "duration", "ratio", "hour", "weekday",
                "played_at", "context")
        values = [row.get(c) for c in cols]
        with self._connect() as conn:
            conn.execute(
                f"INSERT INTO listening_history({','.join(cols)}) "
                f"VALUES ({','.join('?' * len(cols))})", values)

    def _log_event(self, source: str, title: str, artist: str, kind: str,
                   position: float | None, duration: float | None,
                   key: str, ts: float | None = None, context: str = "") -> None:
        now = ts if ts is not None else time.time()
        local = time.localtime(now)
        ratio = None
        if position is not None and duration and duration > 0:
            ratio = max(0.0, min(1.5, position / duration))
        self._insert({
            "ts": now, "source": source, "title": title.strip(),
            "artist": (artist or "").strip(), "track_key": key, "kind": kind,
            "position": position, "duration": duration, "ratio": ratio,
            "hour": local.tm_hour, "weekday": local.tm_wday,
            "played_at": now, "context": context,
        })

    # ------------------------------------------------------------ observation
    def observe(self, *, source_key: str, source: str, title: str,
                artist: str = "", position: float | None = None,
                duration: float | None = None, is_playing: bool = True,
                url: str = "", player: str = "") -> None:
        title = (title or "").strip()
        if not title:
            return
        artist = (artist or "").strip()
        key = track_key(artist, title)
        session_id = source_key
        now_mono = time.monotonic()
        now_wall = time.time()

        prev = self.sessions.get(session_id)
        if prev is not None and prev.key == key and prev.source == source:
            # Replay: position jumped backwards near start after being partway.
            if (position is not None and prev.max_pos > 30
                    and position < 5 and prev.last_pos > prev.max_pos - 10):
                prev.replays += 1
                self._log_event(source, title, artist, "replay",
                                position, duration, key, now_wall)
                prev.max_pos = 0.0
                prev.started_wall = now_wall
                prev.started_mono = now_mono
            prev.last_update_mono = now_mono
            if position is not None:
                if position < prev.last_pos - 15:
                    # seek backwards; don't count as replay unless near start handled above
                    pass
                prev.last_pos = position
                prev.max_pos = max(prev.max_pos, position)
            if duration and duration > 0:
                prev.duration = duration
            if (duration and duration > 0 and position is not None
                    and position >= max(0.0, duration - 3)):
                prev.saw_end = True
            return

        # Track changed on this source: finalize previous session on this source.
        if prev is not None:
            self._finalize(prev)
        session = _Session(key=key, source=source, title=title, artist=artist,
                           duration=duration or None, started_wall=now_wall,
                           started_mono=now_mono, last_pos=position or 0.0,
                           max_pos=position or 0.0, last_update_mono=now_mono)
        self.sessions[session_id] = session

    def _finalize(self, s: _Session) -> None:
        duration = s.duration if s.duration and s.duration > 0 else None
        max_pos = s.max_pos
        elapsed = max(0.0, time.monotonic() - s.started_mono)
        if duration:
            full = s.saw_end or max_pos >= duration * 0.85
            skipped = (not full and (max_pos < duration * 0.33
                                     and elapsed < duration * 0.33))
            kind = "full" if full else ("skip" if skipped else "partial")
        else:
            full = max_pos > 60 and max_pos >= elapsed * 0.8 if elapsed > 0 else False
            skipped = max_pos < 30 and elapsed < 30
            kind = "full" if full else ("skip" if skipped else "partial")
        # replays already logged individually; don't double count.
        self._log_event(s.source, s.title, s.artist, kind, max_pos, duration,
                        s.key, s.started_wall + min(elapsed, 0.001),
                        context=f"replays={s.replays}")
        for _ in range(0):
            pass

    def flush(self) -> None:
        for s in list(self.sessions.values()):
            self._finalize(s)
        self.sessions.clear()

    def finalize_idle(self, idle_seconds: float = 300.0) -> None:
        """Finalize sessions whose source stopped reporting."""
        now = time.monotonic()
        for sid, s in list(self.sessions.items()):
            if now - s.last_update_mono > idle_seconds:
                self._finalize(s)
                self.sessions.pop(sid, None)
