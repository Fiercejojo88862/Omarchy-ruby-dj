"""Guess the Intro — voice-controlled music trivia.

Cue the first 3 seconds of a random song from local listening history
(Apple Music + YouTube), take a spoken guess, track streak in SQLite,
hype correct guesses / roast wrong ones. No invented songs; if history
is empty we say so. Cue audio is resolved honestly; Apple Music tracks
without an accessible cue are matched on a query for cue playback only
(original source remains untouched).
"""
from __future__ import annotations

import asyncio
import difflib
import random
import re
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS guess_intro_rounds(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL, title TEXT, artist TEXT, source TEXT,
  guess TEXT, correct INTEGER, streak_after INTEGER
);
CREATE TABLE IF NOT EXISTS guess_intro_streak(
  id INTEGER PRIMARY KEY CHECK(id=1),
  current_streak INTEGER DEFAULT 0,
  best_streak INTEGER DEFAULT 0,
  total_correct INTEGER DEFAULT 0,
  total_rounds INTEGER DEFAULT 0,
  last_played REAL DEFAULT 0
);
"""

CUE_SECONDS = 3.0
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
YT_DLP = shutil.which("yt-dlp") or "yt-dlp"
MPV = shutil.which("mpv") or "mpv"


def _norm(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"\s*\(.*?\)\s*$", "", t)
    t = re.sub(r"\s*\[.*?\]\s*$", "", t)
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _init(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT OR IGNORE INTO guess_intro_streak(id, current_streak,"
            " best_streak, total_correct, total_rounds, last_played)"
            " VALUES (1,0,0,0,0,0)")


def _pool(db_path: Path) -> list[dict]:
    if not db_path.exists():
        return []
    try:
        with _connect(db_path) as conn:
            rows = conn.execute(
                """SELECT title, artist, source, track_key,
                        SUM(CASE WHEN kind='full' THEN 1 ELSE 0 END) fulls,
                        SUM(CASE WHEN kind='replay' THEN 1 ELSE 0 END) replays
                   FROM listening_history
                  WHERE title != '' AND kind IN ('full','replay')
                  GROUP BY track_key
                  ORDER BY (fulls + replays) DESC LIMIT 300"""
            ).fetchall()
            return [dict(r) for r in rows if (r["title"] or "").strip()]
    except sqlite3.Error:
        return []


def pick_track(db_path: Path, avoid_recent: int = 5) -> dict | None:
    pool = _pool(db_path)
    if not pool:
        return None
    # Avoid songs already used in recent rounds.
    try:
        with _connect(db_path) as conn:
            recent = {(r["title"], r["artist"]) for r in conn.execute(
                "SELECT title, artist FROM guess_intro_rounds ORDER BY id DESC LIMIT ?",
                (avoid_recent,)).fetchall()}
    except sqlite3.Error:
        recent = set()
    fresh = [t for t in pool if (t["title"], t.get("artist") or "") not in recent]
    return random.choice(fresh or pool)


def check_guess(title: str, artist: str, guess: str) -> bool:
    g = _norm(guess)
    if not g:
        return False
    t = _norm(title)
    a = _norm(artist)
    if not t:
        return False
    # strip leading/trailing conversational fluff
    g = re.sub(r"^(i think (it'?s|it is)|i guess|guessing|guess|it'?s|it is|the song is|song is|answer|artist|title)\s+", "", g).strip()
    g = re.sub(r"\s+(by|from)\s+.*$", "", g).strip() if len(g.split()) > 1 else g
    # accept title match, artist match, or title+artist combos
    candidates = [t, f"{t} {a}".strip(), f"{a} {t}".strip(), a]
    for c in candidates:
        if not c:
            continue
        if g == c or g in c or c in g:
            return True
        if difflib.SequenceMatcher(None, g, c).ratio() >= 0.78:
            return True
    # word overlap (title words present)
    tw = {w for w in t.split() if len(w) > 2}
    gw = set(g.split())
    if tw and len(tw & gw) / max(1, len(tw)) >= 0.6:
        return True
    return False


def record_round(db_path: Path, *, title: str, artist: str, source: str,
                 guess: str, correct: bool) -> dict:
    _init(db_path)
    with _connect(db_path) as conn:
        streak_row = conn.execute("SELECT * FROM guess_intro_streak WHERE id=1").fetchone()
        current = int(streak_row["current_streak"] or 0)
        best = int(streak_row["best_streak"] or 0)
        total_correct = int(streak_row["total_correct"] or 0)
        total_rounds = int(streak_row["total_rounds"] or 0)
        if correct:
            current += 1
            total_correct += 1
        else:
            current = 0
        best = max(best, current)
        total_rounds += 1
        conn.execute(
            """UPDATE guess_intro_streak
                  SET current_streak=?, best_streak=?, total_correct=?,
                      total_rounds=?, last_played=?
                WHERE id=1""",
            (current, best, total_correct, total_rounds, time.time()))
        conn.execute(
            """INSERT INTO guess_intro_rounds(ts,title,artist,source,guess,
                   correct,streak_after) VALUES (?,?,?,?,?,?,?)""",
            (time.time(), title, artist, source or "", guess, 1 if correct else 0, current))
    return {"current_streak": current, "best_streak": best,
            "total_correct": total_correct, "total_rounds": total_rounds}


def streak(db_path: Path) -> dict:
    _init(db_path)
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM guess_intro_streak WHERE id=1").fetchone()
    return {k: row[k] for k in ("current_streak", "best_streak",
                                "total_correct", "total_rounds", "last_played")}


# ---------------------------------------------------------------- cue render
async def _run(cmd: list[str], timeout: float = 90.0) -> int:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill(); await proc.wait(); return 1
    return proc.returncode or 0


async def render_cue(track: dict, output: Path) -> tuple[Path, str] | None:
    """Render first CUE_SECONDS seconds of a matching song to wav.

    Returns (path, cue_source). `cue_source` honestly reports 'youtube_match'
    when an Apple Music history track is cued via a matching YouTube render.
    """
    title = (track.get("title") or "").strip()
    artist = (track.get("artist") or "").strip()
    if not title:
        return None
    query = " ".join(p for p in (artist, title) if p).strip()
    tmpdir = Path(tempfile.mkdtemp(prefix="guess-intro-"))
    src_pattern = str(tmpdir / "cue_src.%(ext)s")
    output.unlink(missing_ok=True)
    search = f"ytsearch1:{query}"
    # honestly record source
    source = (track.get("source") or "").lower()
    cue_source = "youtube" if "youtube" in source else "youtube_match_for_apple"
    # Try sectioned download; fall back to full stream + ffmpeg -t.
    sectioned = await _run(
        [YT_DLP, "--no-playlist", "--download-sections", f"*0-{CUE_SECONDS + 1:.0f}",
         "--force-keyframes-at-cuts", "-x", "--audio-format", "wav",
         "-o", src_pattern, search], timeout=90)
    src_files = list(tmpdir.glob("cue_src*"))
    if sectioned != 0 or not src_files:
        sectioned = await _run(
            [YT_DLP, "--no-playlist", "-x", "--audio-format", "wav",
             "-o", src_pattern, search], timeout=120)
        src_files = list(tmpdir.glob("cue_src*"))
    if not src_files:
        return None
    src = src_files[0]
    ok = await _run([FFMPEG, "-v", "error", "-y", "-i", str(src),
                     "-t", f"{CUE_SECONDS:.1f}", "-ar", "48000", "-ac", "2",
                     str(output)], timeout=60)
    if ok != 0 or not output.is_file() or output.stat().st_size < 100:
        return None
    return output, cue_source


# ---------------------------------------------------------------- reactions
HYPE = [
    "You got it! {title} by {artist}. Streak {n} — keep that coming.",
    "Nailed it! {title}. Streak {n}. Silver Star Radio is impressed.",
    "Correct! {title} by {artist}. You're on fire — streak {n}.",
]
ROAST = [
    "Nope! That was {title} by {artist}. Streak reset. Rough cue.",
    "Not quite. It was {title} by {artist}. Better luck next intro.",
    "Close only counts in horseshoes. It was {title}. Streak reset!",
]


def reaction(correct: bool, title: str, artist: str, guess: str,
             streak_info: dict) -> str:
    title = title or "that track"
    artist = artist or "an unknown artist"
    n = int(streak_info.get("current_streak") or 0)
    if correct:
        tpl = random.choice(HYPE)
    else:
        tpl = random.choice(ROAST)
    return tpl.format(title=title, artist=artist, n=n, guess=guess[:60])
