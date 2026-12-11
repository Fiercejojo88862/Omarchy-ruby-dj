"""Suggestion scorekeeper: propose a blendable track, then grade what plays.

DJ Ruby suggests one specific song that blends well with the current track.
On the next song change she checks what actually started:
  * match    → praise
  * no match → the opposite (a roast of skipping her pick), scaled by the
               roast intensity

Nothing about the music is invented: suggestions are clearly framed as
recommendations, facts about songs are not claimed, and offline fallbacks are
pulled from verified listening history. Never a factual claim about she or
you; only about what she said would work.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

from .dj_brain import DJBrain
from .listening import track_key

PRAISE_LINES = (
    "There it is! You actually listened. Taste saved.",
    "Knew it. My suggestion and your ears were syncing.",
    "And there we go! Perfect pickup. You trusted the captain.",
    "Called it. That was the move, and you made it.",
)

MISS_LINES = (
    "I recommended {suggested}, not this. Knew you'd chicken out.",
    "Really? Instead of {suggested} you chose this? Bold. Foolish, but bold.",
    "I saw it coming. You said 'I'll listen next time', and that was a lie.",
    "My pick was right there. You passed. The music loses a little tonight.",
)

MISS_LINES_HARD = (
    "I said play {suggested}. You didn't. Was I wrong, or just inconvenient?",
    "You heard me say {suggested}. You played this anyway. What was the point of asking?",
    "I didn't suggest that. I suggested {suggested}. You're wasting both our time.",
    "Skipping my suggestion for this? That takes effort. And it still doesn't work.",
)


def _ascii(value: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", value or "")
        if not unicodedata.combining(c)
    )


def _norm(value: str) -> str:
    text = _ascii(value).casefold()
    text = re.sub(r"\s*\((?:feat|ft|with|from|remaster[^)]*)[^)]*\)", "", text)
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def song_match(t1: str, a1: str, t2: str, a2: str) -> bool:
    """Loose title match; artist match required when both sides have one."""
    if not t1.strip() or not t2.strip():
        return False
    title_ok = _norm(t1) == _norm(t2)
    if not title_ok:
        n1, n2 = _norm(t1), _norm(t2)
        title_ok = bool(n1) and (n1 in n2 or n2 in n1)
    if not title_ok:
        return False
    art1, art2 = _norm(a1), _norm(a2)
    if art1 and art2:
        if art1 == art2 or art1 in art2 or art2 in art1:
            return True
        # First artist in a combined credit list.
        return art1.split(" ")[0] in art2 or art2.split(" ")[0] in art1
    return True


def _clean(value: Any, limit: int = 120) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()[:limit]


def _trim_reason(value: Any, limit: int = 140) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split()).strip()
    if len(text) <= limit:
        return text
    for stop in (". ", "! ", "? "):
        cut = text.rfind(stop, 0, limit)
        if cut > 40:
            return text[:cut + 1]
    cut = text.rfind(" ", 0, limit)
    kept = text[:cut] if cut > 0 else text[:limit]
    return kept.rstrip(" ,;:").rstrip() + "..."


def _extract_json(raw: str) -> dict | None:
    match = re.search(r"\{.*\}", raw.strip(), re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def suggested_display(title: str, artist: str) -> str:
    return f"{title} by {artist}" if artist else title


async def suggest_companion(
    brain: DJBrain,
    current_title: str,
    current_artist: str,
    *,
    user_name: str = "Joseph",
) -> dict | None:
    """Ask the on-board AI for ONE real song that blends well. None if shaky."""
    current_title = current_title.strip()
    current_artist = current_artist.strip()
    if not current_title:
        return None
    prompt = (
        "You are DJ Ruby, a music expert. Currently playing: "
        f"{current_title} — {current_artist or 'unknown artist'}.\n"
        "Recommend ONE specific real song (not invented, not the current song, "
        "not the same artist repeating themselves if avoidable) that blends "
        "well after this one. Pick something you are confident exists.\n"
        "Return ONLY compact JSON: {\"title\": \"...\", \"artist\": \"...\", "
        "\"reason\": \"...\"}. reason = one short sentence on why it blends. "
        "Names exactly as written; no phonetic spelling.\n"
        f"The listener is {user_name}."
    )
    try:
        raw = await brain._request_suggestion(prompt)
    except Exception:
        return None
    data = _extract_json(raw or "")
    if not data:
        return None
    title = _clean(data.get("title"))
    artist = _clean(data.get("artist"))
    reason = _trim_reason(data.get("reason"), 140)
    if not title:
        return None
    # Never recommend what is already playing.
    if song_match(title, artist, current_title, current_artist):
        return None
    return {"title": title, "artist": artist, "reason": reason}


def history_blend(
    db_path: Path, current_title: str, current_artist: str
) -> dict | None:
    """Offline verified suggestion from the listener's own listening history."""
    if not Path(db_path).exists():
        return None
    try:
        conn = sqlite3.connect(str(db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT title, artist FROM listening_history
               WHERE title != '' AND kind IN ('full','replay')
               ORDER BY ts DESC LIMIT 400"""
        ).fetchall()
        conn.close()
    except sqlite3.Error:
        return None
    candidates: list[dict[str, str]] = []
    seen = {track_key(current_artist, current_title).casefold()}
    for row in rows:
        title = _clean(row["title"], 200)
        artist = _clean(row["artist"], 200)
        if not title:
            continue
        key = track_key(artist, title).casefold()
        if key in seen:
            continue
        if song_match(title, artist, current_title, current_artist):
            continue
        seen.add(key)
        candidates.append({"title": title, "artist": artist})
    if not candidates:
        return None
    same_artist = [
        c for c in candidates
        if current_artist and _norm(c["artist"]) == _norm(current_artist)
    ]
    pick = (same_artist or candidates)[0]
    return {
        **pick,
        "reason": "Already in your rotation; it shouldn't clash.",
    }


def verdict_line(
    *,
    matched: bool,
    suggested_title: str,
    suggested_artist: str,
    roast_intensity: int = 70,
    pick: int = 0,
) -> str:
    suggested = suggested_display(suggested_title, suggested_artist)
    if matched:
        return PRAISE_LINES[pick % len(PRAISE_LINES)]
    if roast_intensity >= 60:
        return MISS_LINES_HARD[pick % len(MISS_LINES_HARD)].format(suggested=suggested)
    return MISS_LINES[pick % len(MISS_LINES)].format(suggested=suggested)


def suggestion_intro(title: str, artist: str, reason: str = "") -> str:
    line = f"If you want what blends, play {suggested_display(title, artist)}."
    if reason:
        line += f" {reason}"
    return " ".join(line.split())
