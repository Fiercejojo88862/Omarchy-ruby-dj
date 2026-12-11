"""Feature 6 — Automatic Car USB / iPod offline mix exporter.

Renders On Today mix into either:
  * `gapless`  one seamless broadcast M4A/MP3
  * `tracks`   numbered, ID3-tagged per-track folder

Pipeline per track: yt-dlp fetch (best matching audio; Apple-only history
tracks are *matched* on YouTube — anything unresolvable is skipped with a
reason, never invented) → DJ Ruby intro (local Ollama + fallback) →
Silver Star Radio station ID → FFmpeg Automix-style acrossfades →
FM-mastered output. Source copyright is your responsibility; rendering
requires network for yt-dlp.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
from datetime import date
from pathlib import Path

from .audio_engine import FM_FILTER, AudioEngineError

LOGGER = logging.getLogger(__name__)

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"
YT_DLP = shutil.which("yt-dlp") or "yt-dlp"

CROSSFADE_SECONDS = 5.0
STATION_ID_TEXT = "You're listening to Silver Star Radio. Here's your On Today mix."


def _run(cmd: list[str], timeout: float = 180.0) -> tuple[int, str]:
    try:
        proc = subprocess_run_sync(cmd, timeout)
    except Exception:
        return 1, ""
    return proc[0], proc[1]


def subprocess_run_sync(cmd: list[str], timeout: float) -> tuple[int, str]:
    import subprocess
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 1, "timeout"
    err = (r.stderr or b"").decode("utf-8", errors="replace")[-800:]
    return r.returncode, err


async def _arun(cmd: list[str], timeout: float = 180.0) -> int:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill(); await proc.wait(); return 1
    return proc.returncode or 0


def _safe_filename(text: str, fallback: str = "track") -> str:
    t = re.sub(r"[^\w\s.-]+", "", text or "").strip()
    t = re.sub(r"\s+", " ", t)
    return (t[:80] or fallback)


async def _fetch_track(track: dict, dest_dir: Path, idx: int) -> Path | None:
    title = (track.get("title") or "").strip()
    artist = (track.get("artist") or "").strip()
    query = (track.get("query") or "").strip()
    if title:
        q = " ".join(p for p in (artist, title) if p).strip()
    elif query:
        q = query
    else:
        return None
    out_pattern = str(dest_dir / f"src{idx}.%(ext)s")
    src_pattern = f"ytsearch1:{q}"
    ok = await _arun(
        [YT_DLP, "--no-playlist", "-x", "--audio-format", "wav",
         "-o", out_pattern, src_pattern], timeout=240)
    srcs = [p for p in dest_dir.glob(f"src{idx}*") if p.is_file()]
    if ok != 0 or not srcs:
        return None
    src = srcs[0]
    wav = dest_dir / f"song{idx}.wav"
    if await _arun([FFMPEG, "-v", "error", "-y", "-i", str(src),
                    "-ar", "48000", "-ac", "2", str(wav)], timeout=120) != 0:
        return None
    src.unlink(missing_ok=True)
    return wav


async def _render_voice(orchestrator, text: str, out: Path, *,
                        include_stinger: bool = False) -> bool:
    try:
        await orchestrator.audio.render_broadcast_break(
            text, out, include_stinger=include_stinger)
        return out.is_file() and out.stat().st_size > 100
    except Exception:
        LOGGER.exception("voice render failed for offline mix")
        return False


async def _intro_line(orchestrator, track: dict, next_track: dict | None,
                      prev_track: dict | None) -> str:
    title = (track.get("title") or track.get("query") or "this one").strip()
    artist = (track.get("artist") or "").strip()
    next_title = (next_track or {}).get("title") or (next_track or {}).get("query") or ""
    next_artist = (next_track or {}).get("artist") or ""
    prev_title = (prev_track or {}).get("title") or ""
    prev_artist = (prev_track or {}).get("artist") or ""
    settings = orchestrator.settings
    try:
        line = await orchestrator.brain.generate(
            event_type="intro",
            current_title=title, current_artist=artist,
            next_title=next_title, next_artist=next_artist,
            previous_title=prev_title, previous_artist=prev_artist,
            vulgarity=settings.vulgarity, lightness=settings.lightness,
            mood=getattr(orchestrator, "mood", ""),
            station_name=settings.station_name, user_name=settings.user_name,
            time_weather=False,
        )
        return line.strip() or _fallback_intro(title, artist)
    except Exception:
        LOGGER.debug("offline intro generation fallback", exc_info=True)
        return _fallback_intro(title, artist)


def _fallback_intro(title: str, artist: str) -> str:
    if artist:
        return f"Up next, {title} by {artist}."
    return f"Up next, {title}."


async def _duration_seconds(path: Path) -> float | None:
    proc = await asyncio.create_subprocess_exec(
        FFPROBE, "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    except asyncio.TimeoutError:
        proc.kill(); await proc.wait(); return None
    try:
        return float(out.decode().strip())
    except (ValueError, UnicodeDecodeError):
        return None


async def _combine_gapless(segments: list[Path], output: Path, fmt: str,
                           *, crossfade: float = CROSSFADE_SECONDS,
                           title: str = "On Today", artist: str = "DJ Ruby") -> bool:
    if not segments:
        return False
    inputs: list[str] = []
    for p in segments:
        inputs += ["-i", str(p)]
    # Real per-pair crossfade durations, clamped to neighboring segment lengths.
    n = len(segments)
    durations: list[float | None] = []
    for p in segments:
        durations.append(await _duration_seconds(p))
    chain_parts = ["[0:a]aformat=sample_rates=48000:channel_layouts=stereo[a0in];"]
    cur = "[a0in]"
    for i in range(1, n):
        out = "[aout]" if i == n - 1 else f"[a{i}]"
        requested = max(0.05, float(crossfade or CROSSFADE_SECONDS))
        prev_len = durations[i - 1] or requested
        next_len = durations[i] or requested
        # `d` must be shorter than either input; keep at least a short fade.
        d = max(0.05, min(requested, prev_len * 0.45, next_len * 0.45))
        chain_parts.append(
            f"{cur}[{i}:a]acrossfade=d={d:.3f}:c1=tri:c2=tri{out};")
        cur = out
    filter_complex = "".join(chain_parts).rstrip(";")
    map_label = cur
    if n == 1:
        filter_complex = "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[aout]"
        map_label = "[aout]"
    codec = (["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"]
             if fmt == "m4a" else ["-c:a", "libmp3lame", "-q:a", "2", "-id3v2_version", "3"])
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *inputs,
           "-filter_complex", filter_complex, "-map", map_label,
           *codec, "-ar", "48000", "-ac", "2",
           "-metadata", f"title={title}", "-metadata", f"artist={artist}",
           "-metadata", "album=Silver Star Radio — On Today",
           str(output)]
    return await _arun(cmd, timeout=600) == 0 and output.is_file() and output.stat().st_size > 100


async def _combine_track(audio: Path, voice: Path, output: Path, fmt: str, *,
                         track: dict, idx: int, total: int) -> bool:
    title = (track.get("title") or track.get("query") or f"Track {idx}").strip()
    artist = (track.get("artist") or "").strip()
    filter_complex = (
        "[0:a]aformat=sample_rates=48000:channel_layouts=stereo[a0];"
        "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[a1];"
        "[a0][a1]acrossfade=d=0.5:c1=tri:c2=tri[aout]"
    )
    codec = (["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart"]
             if fmt == "m4a" else ["-c:a", "libmp3lame", "-q:a", "2", "-id3v2_version", "3"])
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(voice), "-i", str(audio),
           "-filter_complex", filter_complex, "-map", "[aout]", *codec,
           "-ar", "48000", "-ac", "2",
           "-metadata", f"title={title}",
           "-metadata", f"artist={artist or 'Unknown'}",
           "-metadata", "album=Silver Star Radio — On Today",
           "-metadata", f"track={idx}/{total}",
           str(output)]
    return await _arun(cmd, timeout=120) == 0 and output.is_file() and output.stat().st_size > 100


async def export_mix(*, orchestrator, mode: str = "gapless", fmt: str = "m4a",
                     output_path: Path | None = None) -> dict:
    """Render On Today mix to disk; returns honest report (included + skipped)."""
    fmt = fmt if fmt in {"m4a", "mp3"} else "m4a"
    mode = "tracks" if mode in {"tracks", "folder", "numbered"} else "gapless"
    day = date.today().isoformat()
    station = orchestrator.settings.station_name or "Silver Star Radio"
    project = orchestrator.settings.project_root
    export_root = Path(os.environ.get("RUBY_DJ_EXPORT_DIR")
                       or (Path.home() / "Music" / "Silver Star Radio" / "On Today"))
    ext = ".m4a" if fmt == "m4a" else ".mp3"

    # Get today's mix
    try:
        mix = await orchestrator.peek_on_today()
    except Exception:
        mix = {}
    tracks: list[dict] = list(mix.get("tracks") or [])
    if not tracks:
        return {"ok": False, "error": "no On Today mix; build one first",
                "mode": mode, "format": fmt, "included": [], "skipped": []}

    included: list[dict] = []
    skipped: list[dict] = []

    tmp = Path(tempfile.mkdtemp(prefix="on-today-export-"))
    try:
        rendered_songs: list[tuple[dict, Path]] = []
        # render + fetch
        for i, t in enumerate(tracks, start=1):
            title = (t.get("title") or t.get("query") or "").strip()
            if not title:
                skipped.append({"track": t.get("display") or t, "reason": "no title/query"})
                continue
            song = await _fetch_track(t, tmp, i)
            if song is None:
                skipped.append({
                    "track": (t.get("title") or t.get("query") or ""),
                    "artist": t.get("artist", ""),
                    "source": t.get("source", ""),
                    "reason": "yt-dlp could not resolve/fetch a match; not invented",
                })
                continue
            rendered_songs.append((t, song))

        if not rendered_songs:
            return {"ok": False, "error": "no tracks could be fetched",
                    "mode": mode, "format": fmt, "included": [], "skipped": skipped}

        total = len(rendered_songs)
        if output_path:
            output_path = output_path.expanduser()
        if mode == "tracks":
            if output_path:
                out_dir = output_path if output_path.suffix == "" else output_path.parent
                if output_path.suffix:
                    out_dir = output_path.parent
            else:
                out_dir = export_root / f"{day}-tracks-{fmt}"
            out_dir.mkdir(parents=True, exist_ok=True)
            for i, (t, song) in enumerate(rendered_songs, start=1):
                title = (t.get("title") or t.get("query") or f"Track {i}").strip()
                artist = (t.get("artist") or "").strip()
                script = await _intro_line(
                    orchestrator, t,
                    rendered_songs[i][0] if i < total else None,
                    rendered_songs[i - 2][0] if i >= 2 else None)
                voice = tmp / f"voice{i}.wav"
                voice_ok = await _render_voice(orchestrator, script, voice,
                                               include_stinger=False)
                if not voice_ok:
                    skipped.append({"track": title, "artist": artist,
                                    "reason": "voice render failed"})
                    continue
                name = _safe_filename(
                    f"{i:02d} - {artist} - {title}" if artist else f"{i:02d} - {title}",
                    fallback=f"{i:02d}")
                target = out_dir / (name + ext)
                ok = await _combine_track(song, voice, target, fmt, track=t, idx=i, total=total)
                if ok:
                    included.append({"track": title, "artist": artist, "file": str(target)})
                else:
                    skipped.append({"track": title, "artist": artist, "reason": "ffmpeg render failed"})
            return {"ok": bool(included), "mode": "tracks", "format": fmt,
                    "output": str(out_dir), "included": included, "skipped": skipped,
                    "rendered": len(included), "requested": len(tracks)}

        # gapless broadcast
        if output_path:
            output_file = output_path
            output_file.parent.mkdir(parents=True, exist_ok=True)
            if output_file.suffix.lower() not in (".m4a", ".mp3"):
                output_file = output_file.with_suffix(ext)
        else:
            export_root.mkdir(parents=True, exist_ok=True)
            output_file = export_root / f"On-Today-{day}{ext}"

        segments: list[Path] = []
        station_seg = tmp / "station_id.wav"
        if await _render_voice(
                orchestrator,
                f"You're listening to {station}. Here's your On Today mix.",
                station_seg, include_stinger=True):
            segments.append(station_seg)

        for i, (t, song) in enumerate(rendered_songs, start=1):
            title = (t.get("title") or t.get("query") or f"Track {i}").strip()
            artist = (t.get("artist") or "").strip()
            script = await _intro_line(
                orchestrator, t,
                rendered_songs[i][0] if i < total else None,
                rendered_songs[i - 2][0] if i >= 2 else None)
            voice = tmp / f"voice{i}.wav"
            if await _render_voice(orchestrator, script, voice, include_stinger=False):
                segments.append(voice)
            segments.append(song)
            included.append({"track": title, "artist": artist, "source": t.get("source", "")})
            # skipped apple-music note for honesty
            if (t.get("source") or "").lower() != "youtube":
                included[-1]["cue_source"] = "matched_on_youtube_for_export"

        # Real Automix crossfades, using the live Automix overlap setting.
        automix_overlap = float(getattr(orchestrator.settings, "automix_overlap_seconds", CROSSFADE_SECONDS) or CROSSFADE_SECONDS)
        ok = await _combine_gapless(segments, output_file, fmt, crossfade=automix_overlap,
                                    title=f"On Today {day}", artist="DJ Ruby")
        if not ok:
            return {"ok": False, "error": "ffmpeg gapless render failed",
                    "mode": "gapless", "format": fmt,
                    "included": [], "skipped": skipped + included}
        return {"ok": True, "mode": "gapless", "format": fmt,
                "output": str(output_file), "included": included, "skipped": skipped,
                "rendered": len(included), "requested": len(tracks)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
