"""Song name pronunciation + history + BPM.

The on-board AI (Ollama) is asked, strictly, to return a clean spoken title,
a short verified-sounding fun fact, and an estimated tempo. It is never asked
for phonetics: only hand-checked overrides in ``PRONUNCIATION_OVERRIDES`` may
respell a name, and only in the speech that is synthesized (never in the text
shown in notifications or the app). When Ollama isn't reachable or has no
model, we fall back to the raw title and mark unknowns honestly — we never
invent facts, phonetics, or a BPM.

BPM of the *next* song cannot be measured before it has audio; reliable
lookup needs an external BPM source. `BPM_API_URL` (a URL template with
``{title}``/``{artist}`` returning JSON with a numeric ``bpm``) can be set; it
is not used unless provided. `estimate_bpm_from_wav` can measure a captured
clip locally for the *current* song.
"""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass, replace
from typing import Any

import aiohttp

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SongInfo:
    title: str
    artist: str
    spoken_title: str          # title as it should be spoken
    spoken_artist: str
    fact: str | None           # short history/fun fact, or None
    bpm: int | None            # tempo, or None when unknown
    source: str                # "ollama" | "raw"


def _raw(title: str, artist: str) -> SongInfo:
    return SongInfo(
        title=title,
        artist=artist,
        spoken_title=title.strip(),
        spoken_artist=artist.strip(),
        fact=None,
        bpm=None,
        source="raw",
    )


# Confident pronunciation overrides; ASCII syllables, CAPITALS mark stress.
PRONUNCIATION_OVERRIDES: dict[str, str] = {
    "despacito": "deh-spah-SEE-toh",
    "besame mucho": "BEH-sah-meh MOO-choh",
    "el perdon": "ehl per-DOHN",
    "dakiti": "DAH-kee-tee",
    "bailando": "by-LAHN-doh",
    "gasolina": "gah-so-LEE-nah",
    "vivir mi vida": "vee-VEER mee VEE-dah",
    "livin la vida loca": "LEE-vin lah VEE-dah LOH-kah",
    "livin' la vida loca": "LEE-vin lah VEE-dah LOH-kah",
    "la bicicleta": "lah bee-see-KLEH-tah",
    "la cucaracha": "lah koo-kah-RAH-chah",
    "cielito lindo": "see-EH-lee-toh LEEN-doh",
    "cuando volveras": "KWAHN-doh bohl-VEH-rahs",
    "shakira": "shah-KEE-rah",
    "luis fonsi": "loo-EEZ FON-see",
    "bad bunny": "BAD BUN-ee",
    "nicky jam": "NICK-ee JAM",
    "juanes": "HWAH-nes",
    "ricky martin": "RIK-ee MAR-tin",
    "marc anthony": "MARK AN-thon-ee",
    "enrique iglesias": "en-REE-keh ee-GLE-see-ahs",
    "romeo santos": "ro-MEH-oh SAHN-tos",
    "juan luis guerra": "HWAHN loo-EEZ GEH-rah",
    "daddy yankee": "DAD-ee YANG-kee",
    "don omar": "DON oh-MAR",
    "carlos vives": "KAR-los VEE-ves",
    "maluma": "mah-LOO-mah",
    "ozuna": "oh-ZOO-nah",
    "karol g": "KA-rol JEE",
    "rauw alejandro": "ROW al-EH-han-droh",
}


def _ascii_name(value: str) -> str:
    import unicodedata
    return "".join(
        char for char in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(char)
    )


def spoken_name(value: str) -> str:
    """Curated English respelling for a name, or "" when we are not confident.

    Only hand-checked overrides are ever used. The song-info model is never
    trusted to invent phonetics: its respellings were inconsistent, leaked
    into the on-screen text, and got read out as if they were the name.
    """
    key = _ascii_name(" ".join(value.split())).casefold().strip()
    if not key:
        return ""
    return PRONUNCIATION_OVERRIDES.get(key, "")


def apply_pronunciation(script: str, *names: str) -> str:
    """Respell known names for speech only; displayed text keeps real spelling."""
    spoken = script
    for original in names:
        replacement = spoken_name(original)
        if not replacement:
            continue
        needle = " ".join(original.split())
        if not needle:
            continue
        # Never stack respellings: if it is already phonetic, leave it alone.
        if re.search(
            r"(?<!\w)" + re.escape(replacement) + r"(?!\w)", spoken, re.IGNORECASE
        ):
            continue
        spoken = re.sub(
            r"(?<!\w)" + re.escape(needle) + r"(?!\w)",
            replacement.replace("\\", "\\\\"),
            spoken,
            flags=re.IGNORECASE,
        )
        # Accent-free form too ("Besame Mucho" for "Bésame Mucho").
        plain = _ascii_name(needle)
        if plain != needle:
            spoken = re.sub(
                r"(?<!\w)" + re.escape(plain) + r"(?!\w)",
                replacement.replace("\\", "\\\\"),
                spoken,
                flags=re.IGNORECASE,
            )
    return spoken


async def song_info(
    ollama_url: str,
    model: str,
    title: str,
    artist: str,
    bpm_api_url: str = "",
    timeout: float = 6.0,
) -> SongInfo:
    title = title.strip()
    artist = artist.strip()
    base = _raw(title, artist)

    external_bpm = (
        await _external_bpm(bpm_api_url, title, artist, timeout)
        if _network_connected()
        else None
    )
    info = await _ollama_song_info(ollama_url, model, title, artist, timeout)
    if info is None:
        return replace(base, bpm=external_bpm)
    bpm = external_bpm if external_bpm is not None else info.bpm
    return replace(info, bpm=bpm)


async def _ollama_song_info(
    ollama_url: str, model: str, title: str, artist: str, timeout: float
) -> SongInfo | None:
    if not title:
        return None
    system = (
        "You are a music fact assistant. Answer ONLY with compact JSON, no markdown. "
        "Keys: spoken_title (original title, cleaned; preserve Spanish/Latin accents, never translate), "
        "spoken_artist (original artist name, cleaned; preserve accents), "
        "fact (one short, accurate fun fact/history note about THIS song, or null — never invent; "
        "if unsure use null), bpm (integer tempo if you truly know it, else null). "
        "Never transliterate, translate, phoneticize, or respell names. "
        "Return names exactly as written."
    )
    prompt = (
        f"Song title: {title}\nArtist: {artist or 'unknown'}\n"
        "Return JSON for THIS song. Spoken words only inside string values."
    )
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "system": system,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2, "num_predict": 120},
    }
    try:
        timeout_cfg = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=timeout_cfg) as session:
            async with session.post(ollama_url, json=payload) as response:
                if response.status != 200:
                    return None
                data = await response.json(content_type=None)
    except Exception:
        return None

    raw = data.get("response") if isinstance(data, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None

    fact = parsed.get("fact")
    fact = fact.strip() if isinstance(fact, str) and fact.strip() else None
    if fact and fact.lower() in {"unknown", "null", "n/a", "none"}:
        fact = None
    bpm = _as_int(parsed.get("bpm"))
    spoken_title = _clean(parsed.get("spoken_title")) or title
    spoken_artist = _clean(parsed.get("spoken_artist")) or artist
    return SongInfo(
        title=title,
        artist=artist,
        spoken_title=spoken_title,
        spoken_artist=spoken_artist,
        fact=fact,
        bpm=bpm,
        source="ollama",
    )


async def _external_bpm(
    url_template: str, title: str, artist: str, timeout: float
) -> int | None:
    if not url_template.strip() or not title:
        return None
    try:
        url = url_template.replace("{title}", title).replace("{artist}", artist)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout)
        ) as session:
            async with session.get(url) as response:
                if response.status != 200:
                    return None
                data = await response.json(content_type=None)
    except Exception:
        return None
    if isinstance(data, dict):
        for key in ("bpm", "tempo", "BPM"):
            value = _as_int(data.get(key))
            if value:
                return value
        nested = data.get("data")
        if isinstance(nested, dict):
            return _as_int(nested.get("bpm") or nested.get("tempo"))
    return None


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return number if 30 <= number <= 300 else None


def estimate_bpm_from_wav(path: str, sample_rate: int = 48000) -> int | None:
    """Rough tempo estimate from a captured clip (not next-song lookup)."""
    try:
        import wave

        import numpy as np  # noqa: PLC0415
    except Exception:
        return None
    try:
        with wave.open(str(path), "rb") as wav:
            channels = wav.getnchannels()
            rate = wav.getframerate()
            sampwidth = wav.getsampwidth()
            raw = wav.readframes(wav.getnframes())
        if sampwidth == 2:
            data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sampwidth == 4:
            data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        elif sampwidth == 1:
            data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            return None
        if channels > 1:
            data = data.reshape(-1, channels).mean(axis=1)
        samples = data
        sample_rate = rate or sample_rate
    except Exception:
        return None
    if samples is None or len(samples) < sample_rate * 4:
        return None

    # Onset envelope: positive spectral difference on a hop.
    hop = max(256, sample_rate // 200)
    window = hop * 4
    if len(samples) < window + hop:
        return None
    env = []
    prev = np.abs(np.fft.rfft(samples[:window]))
    for start in range(window, len(samples) - hop, hop):
        segment = samples[start : start + window]
        if len(segment) < window:
            segment = np.pad(segment, (0, window - len(segment)))
        cur = np.abs(np.fft.rfft(segment))
        diff = cur - prev
        env.append(float(np.maximum(diff, 0).sum()))
        prev = cur
    if len(env) < 8:
        return None
    env_arr = np.array(env, dtype=float)
    env_arr = env_arr - env_arr.mean()
    # Autocorrelation of the onset envelope -> beat period.
    hop_rate = sample_rate / hop
    best_lag = None
    best_score = 0.0
    min_lag = max(1, int(hop_rate * 60 / 200))   # 200 BPM
    max_lag = max(min_lag + 1, int(hop_rate * 60 / 60))  # 60 BPM
    for lag in range(min_lag, min(max_lag, len(env_arr) - 1)):
        score = float(np.dot(env_arr[:-lag], env_arr[lag:]))
        if score > best_score:
            best_score = score
            best_lag = lag
    if not best_lag:
        return None
    bpm = 60.0 * hop_rate / best_lag
    if not math.isfinite(bpm):
        return None
    return int(round(bpm))


def _network_connected() -> bool:
    """Gate ONLY external lookups; local Ollama always runs."""
    try:
        import socket

        with socket.create_connection(("1.1.1.1", 53), timeout=1.5):
            return True
    except Exception:
        return False
