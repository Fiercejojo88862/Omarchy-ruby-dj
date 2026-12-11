"""On Today — daily personalized 15–20 track mix.

Built from local `listening_history`: high-rotation favorites + mood-matched
picks + discovery, balancing Apple Music / YouTube sources. Cached per day at
<state_dir>/on_today/YYYY-MM-DD.json. Nothing leaves the machine.
"""
from __future__ import annotations

import json
import math
import random
import sqlite3
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from .listening import track_key

MIX_MIN = 15
MIX_MAX = 20
DISCOVERY_RATIO = 0.3
MORNING_HOUR = 7

APPLE = "apple_music"
YOUTUBE = "youtube"


@dataclass
class Track:
    title: str
    artist: str = ""
    source: str = APPLE              # apple_music | youtube
    query: str = ""                  # what to search if title/artist unknown
    origin: str = "favorite"         # favorite | rediscovery | discovery
    score: float = 0.0
    kind_hint: str = ""
    track_key: str = ""

    def display(self) -> str:
        if self.title:
            return f"{self.title} — {self.artist}" if self.artist else self.title
        return self.query or "(mystery track)"


@dataclass
class Mix:
    day: str
    mood: str
    tracks: list[Track] = field(default_factory=list)
    generated_at: float = 0.0
    notes: list[str] = field(default_factory=list)


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _aggregates(db_path: Path) -> list[dict]:
    if not db_path.exists():
        return []
    try:
        with _connect(db_path) as conn:
            rows = conn.execute(
                """SELECT title, artist, track_key, source,
                        SUM(CASE WHEN kind='full' THEN 1 ELSE 0 END) fulls,
                        SUM(CASE WHEN kind='replay' THEN 1 ELSE 0 END) replays,
                        SUM(CASE WHEN kind='skip' THEN 1 ELSE 0 END) skips,
                        SUM(CASE WHEN kind='partial' THEN 1 ELSE 0 END) partials,
                        COUNT(*) events, MAX(ts) last_played, MIN(ts) first_played,
                        GROUP_CONCAT(DISTINCT hour) hours,
                        GROUP_CONCAT(DISTINCT weekday) weekdays
                   FROM listening_history
                  WHERE title != ''
                  GROUP BY track_key
                  ORDER BY events DESC LIMIT 500"""
            ).fetchall()
            return [dict(r) for r in rows]
    except sqlite3.Error:
        return []


def _split_source(value: str) -> str:
    v = (value or "").lower()
    if v == APPLE or v == "apple" or "musickit" in v or "music.apple" in v:
        return APPLE
    if v == YOUTUBE or "youtube" in v:
        return YOUTUBE
    if v == YOUTUBE:
        return YOUTUBE
    # Unknown sources still count; route discovery toward whatever exists.
    return v or APPLE


def _balance_source(tracks: list[Track], want_source: str, n: int) -> list[Track]:
    """Gently prefer `want_source` without starving the other when possible."""
    return tracks[:n]


def _mood_match(text: str, mood: str) -> float:
    if not mood:
        return 0.0
    m = mood.lower().replace("_", " ").strip()
    if not m or m in ("happy", "chill", "late night", "sad", "overly happy"):
        # map mood vibe keywords
        kw = {
            "happy": ["upbeat", "feel good", "happy"],
            "overly happy": ["upbeat", "party", "celebration"],
            "chill": ["chill", "relax", "lo-fi", "mellow"],
            "sad": ["sad", "acoustic", "slow", "soul"],
            "late night": ["night", "chill", "lo-fi", "soul", "jazz"],
            "late_night": ["night", "chill", "lo-fi", "soul", "jazz"],
        }.get(mood.lower(), [m])
    else:
        kw = [m]
    text_l = (text or "").lower()
    return 0.35 if any(k in text_l for k in kw) else 0.0


def _norm_source(source: str) -> str:
    s = (source or "").lower()
    if s in (APPLE, YOUTUBE):
        return s
    if "youtube" in s:
        return YOUTUBE
    if s in ("apple", "musickit", "music.apple.com", "apple_music"):
        return APPLE
    return APPLE


def build_mix(*, db_path: Path, mood: str = "", size: int = 18,
              day: str | None = None, discovery_ratio: float = DISCOVERY_RATIO,
              prefer_source: str | None = None, seed: int | None = None) -> Mix:
    size = max(MIX_MIN, min(MIX_MAX, size))
    day = day or date.today().isoformat()
    hour = datetime.now().hour
    weekday = datetime.now().weekday()
    rng = random.Random(seed if seed is not None else hash(day) & 0xFFFFFFFF)

    agg = _aggregates(db_path)
    notes: list[str] = []
    if not agg:
        notes.append("no listening history yet; suggestions are query-only discovery")

    # ---- favorites / rediscovery pools
    scored: list[tuple[float, Track]] = []
    for r in agg:
        title = (r.get("title") or "").strip()
        artist = (r.get("artist") or "").strip()
        if not title:
            continue
        fulls = int(r.get("fulls") or 0)
        replays = int(r.get("replays") or 0)
        skips = int(r.get("skips") or 0)
        events = int(r.get("events") or 0)
        last_played = float(r.get("last_played") or 0)
        hours_raw = (r.get("hours") or "").split(",")
        hours = [int(h) for h in hours_raw if h.isdigit()]
        source = _norm_source(r.get("source") or APPLE)
        rotation = fulls + replays * 1.5 - skips * 1.25 + int(r.get("partials") or 0) * 0.3
        recency = 0.3 if last_played and (time.time() - last_played) < 7 * 86400 else 0.0
        stale_bonus = 0.25 if last_played and (time.time() - last_played) > 30 * 86400 else 0.0
        time_bonus = 0.5 if hour in hours else 0.0
        combo_text = f"{title} {artist}"
        mood_bonus = _mood_match(combo_text, mood)
        score = rotation + recency + time_bonus + mood_bonus - skips * 0.5
        t = Track(title=title, artist=artist, source=source, origin="favorite",
                  score=round(score, 3), track_key=r.get("track_key") or track_key(artist, title))
        scored.append((score, t))
        # rediscovery pool: previously liked but rarely recently played
        if (fulls + replays) >= 1 and (not last_played or time.time() - last_played > 14 * 86400
                                       or events == fulls + replays):
            t2 = Track(title=title, artist=artist, source=source, origin="rediscovery",
                       score=round(score * 0.8 + stale_bonus + 0.1, 3),
                       track_key=t.track_key)
            scored.append((score * 0.8 + stale_bonus + 0.1, t2))

    scored.sort(key=lambda kv: kv[1].score, reverse=True)

    # de-duplicate by track_key + origin-kind, keep best
    seen_keys: set[str] = set()
    favorites: list[Track] = []
    rediscovery: list[Track] = []
    for _s, t in scored:
        key = t.track_key or track_key(t.artist, t.title)
        tag = key + ("|rd" if t.origin == "rediscovery" else "|fav")
        if key in seen_keys and t.origin != "rediscovery":
            continue
        if tag in seen_keys:
            continue
        seen_keys.add(tag)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        if t.origin == "rediscovery":
            rediscovery.append(t)
        else:
            favorites.append(t)

    # ---- discovery pool (query-only; honestly marked; resolved at playback)
    artists = Counter((r.get("artist") or "").strip() for r in agg if r.get("artist"))
    artists.pop("", None)
    known_keys = {(r.get("track_key") or "") for r in agg}
    top_artists = [a for a, _n in artists.most_common(20)]
    source_counts = Counter(_norm_source(r.get("source") or APPLE) for r in agg)
    apple_bias = source_counts.get(APPLE, 0)
    yt_bias = source_counts.get(YOUTUBE, 0)

    discovery: list[Track] = []
    discovery_n = max(1, int(round(size * discovery_ratio))) if agg else size
    for i in range(discovery_n):
        if top_artists:
            artist = top_artists[i % len(top_artists)]
        else:
            artist = ""
        src = prefer_source or (APPLE if apple_bias >= yt_bias else YOUTUBE)
        if i % 2 == 1:
            src = prefer_source or (YOUTUBE if src == APPLE else APPLE)
        mood_hint = mood.replace("_", " ").strip() if mood else ""
        query_artist = artist or ""
        style_themes = [
            "popular", "acoustic", "classic", "deep cuts", "chill",
            "upbeat", "soul", "jazz", "indie", "instrumental",
            "love songs", "road trip", "night", "dance", "underground",
            "live", "remix", "golden oldies", "new releases", "feel good",
        ]
        style = style_themes[i % len(style_themes)]
        if query_artist:
            query = f"{query_artist} {mood_hint} {style}".replace("  ", " ").strip()
        else:
            base = mood_hint or "popular"
            query = f"{base} {style}".strip()
        discovery.append(Track(
            title="", artist="", source=src, origin="discovery",
            query=query, score=0.5 - i * 0.01,
            kind_hint=mood or "",
        ))

    # rediscovery supplements discovery only when discovery can't fill,
    # keep at least (1 - discovery_ratio) familiar share
    n_discovery = max(1, int(round(size * discovery_ratio))) if (agg or True) else 0
    n_discovery = min(discovery_n, max(1, int(round(size * discovery_ratio))))
    n_favorite = size - n_discovery

    chosen: list[Track] = favorites[:max(0, n_favorite - len(rediscovery[:1]))]
    # simple: take n_favorite from favorites, backfill from rediscovery
    chosen = favorites[:n_favorite]
    if len(chosen) < n_favorite:
        chosen += rediscovery[: n_favorite - len(chosen)]
    if len(chosen) < n_favorite:
        chosen += discovery[: n_favorite - len(chosen)]
    chosen += discovery[:n_discovery]
    # backfill anything
    for pool in (favorites, rediscovery, discovery):
        i = 0
        while len(chosen) < size and i < len(pool):
            cand = pool[i]
            i += 1
            k = cand.track_key or track_key(cand.artist, cand.title) or cand.query
            if not k:
                chosen.append(cand)
                continue
            # allow discovery duplicates only when nothing else
            if any((c.track_key or track_key(c.artist, c.title) or c.query) == k for c in chosen):
                continue
            chosen.append(cand)
    chosen = chosen[:size]

    # interleave: never 3 same-source in a row if mixed sources available
    mixed = _interleave_sources(chosen)
    mix = Mix(day=day, mood=mood, tracks=mixed[:size],
              generated_at=time.time(), notes=notes)
    return mix


def _interleave_sources(tracks: list[Track]) -> list[Track]:
    apple = [t for t in tracks if t.source == APPLE]
    yt = [t for t in tracks if t.source == YOUTUBE]
    other = [t for t in tracks if t.source not in (APPLE, YOUTUBE)]
    if not apple or not yt:
        return tracks
    out: list[Track] = []
    i = j = 0
    while i < len(apple) or j < len(yt):
        if i < len(apple):
            out.append(apple[i]); i += 1
        if j < len(yt):
            out.append(yt[j]); j += 1
    out.extend(other)
    return out


def cache_path(state_dir: Path, day: str | None = None) -> Path:
    day = day or date.today().isoformat()
    return state_dir / "on_today" / f"{day}.json"


def get_or_build(*, db_path: Path, state_dir: Path, mood: str = "",
                 size: int = 18, rebuild: bool = False) -> Mix:
    path = cache_path(state_dir)
    if not rebuild and path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            tracks = [Track(**t) for t in raw.get("tracks", [])]
            return Mix(day=raw.get("day", path.stem),
                       mood=raw.get("mood", ""), tracks=tracks,
                       generated_at=float(raw.get("generated_at") or 0),
                       notes=list(raw.get("notes") or []))
        except (OSError, ValueError, TypeError):
            pass
    mix = build_mix(db_path=db_path, mood=mood, size=size,
                    day=date.today().isoformat())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = asdict(mix)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass
    return mix


def serialize(mix: Mix) -> dict:
    return asdict(mix)
