"""Feature 7 — Vocal-Aware DJ Cue Detection.

Analyze incoming track leading audio energy (or conservative timing metadata
fallback) to pick a cleaner voiceover window: speak over instrumental intros
and beat outros, avoid cutting across opening vocals.

We can't classify vocals vs instruments perfectly; we use honest heuristics:
  * sample leading ~4s from Firefox sink monitor when available
  * find candidate hops with low energy (instrumental/silence pockets)
  * if opening energy is immediately high, delay DJ voiceover modestly
  * if nothing can be sampled, use conservative safe minimum intro delay
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import struct
import tempfile
import wave
from pathlib import Path

LOGGER = logging.getLogger(__name__)

SAMPLE_SECONDS = 4.0
HOP_SECONDS = 0.5
MAX_SHIFT_SECONDS = 4.0
SAFE_MIN_INTRO_DELAY = 0.8
OPENING_RMS_THRESHOLD = 1200.0      # room/music sensitive, same ballpark as repo RMS checks
QUIET_RMS_THRESHOLD = 500.0


async def _run(cmd: list[str], timeout: float = 6.0) -> int:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill(); await proc.wait(); return 1
    return proc.returncode or 0


async def _capture_monitor_source() -> str | None:
    pactl = shutil.which("pactl")
    if pactl is None:
        return None
    # Resolve default sink monitor
    proc = await asyncio.create_subprocess_exec(
        pactl, "get-default-sink", stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=3)
    except asyncio.TimeoutError:
        proc.kill(); await proc.wait(); return None
    sink = out.decode().strip()
    if not sink:
        return None
    return sink + ".monitor"


def _rms(frames: bytes) -> float:
    if len(frames) < 2:
        return 0.0
    n = len(frames) // 2
    if n == 0:
        return 0.0
    vals = struct.unpack(f"<{n}h", frames[: n * 2])
    return (sum(v * v for v in vals) / n) ** 0.5


def _hop_rms_values(wav_path: Path, sr: int = 16000) -> list[float]:
    try:
        with wave.open(str(wav_path), "rb") as w:
            width = w.getsampwidth()
            if width != 2:
                return []
            raw = w.readframes(w.getnframes())
            actual_sr = w.getframerate() or sr
    except (OSError, wave.Error):
        return []
    hop = max(1, int(actual_sr * HOP_SECONDS))
    vals: list[float] = []
    for i in range(0, len(raw), hop * 2):
        chunk = raw[i : i + hop * 2]
        if len(chunk) < 4:
            break
        vals.append(_rms(chunk))
    return vals


async def sample_leading_energy(seconds: float = SAMPLE_SECONDS) -> list[float] | None:
    pw_record = shutil.which("pw-record")
    if pw_record is None:
        return None
    monitor = await _capture_monitor_source()
    if not monitor:
        return None
    tmp = Path(tempfile.mkstemp(suffix=".wav")[1])
    tmp.unlink(missing_ok=True)
    try:
        proc = await asyncio.create_subprocess_exec(
            pw_record, "--target", monitor, "--rate=16000", "--channels=1",
            str(tmp), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.sleep(seconds)
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                proc.kill(); await proc.wait()
        if not tmp.is_file() or tmp.stat().st_size < 100:
            return None
        return _hop_rms_values(tmp)
    except Exception:
        LOGGER.debug("leading-energy sample failed", exc_info=True)
        return None
    finally:
        tmp.unlink(missing_ok=True)


def suggested_shift_from_energy(values: list[float] | None,
                                *, max_shift: float = MAX_SHIFT_SECONDS,
                                safe_min: float = SAFE_MIN_INTRO_DELAY) -> float:
    """Conservative shift in seconds based on leading hop energy.

    We pick a clean pocket if an early low-energy hop exists; if opening
    energy is immediately high, delay; if nothing known, safe minimum.
    """
    if not values:
        return safe_min
    n = len(values)
    if n < 3:
        return safe_min
    first = values[0]
    early = values[: min(4, n)]
    # Find a quiet pocket within first ~2s
    quiet_at = None
    for i, v in enumerate(values[: min(4, n)]):
        if v < QUIET_RMS_THRESHOLD:
            quiet_at = i * HOP_SECONDS
            break
    if quiet_at is not None:
        # speak at the quiet pocket, but never shift past max
        return max(0.0, min(max_shift, quiet_at))
    if first > OPENING_RMS_THRESHOLD:
        # opening hit/vocals — don't plow over them; find lowest early hop
        i = min(range(len(early)), key=lambda j: early[j])
        return max(safe_min, min(max_shift, i * HOP_SECONDS or safe_min))
    # mid energy intro — modest safety shift
    return min(max_shift, safe_min)


def suggested_shift_from_timing(*, position: float | None, duration: float | None,
                                safe_min: float = SAFE_MIN_INTRO_DELAY) -> float:
    """Conservative fallback when audio can't be sampled."""
    if position is not None and position > 1.0:
        return 0.0
    if duration is not None and duration > 0 and duration < 45:
        return 0.0
    return safe_min


async def vocal_aware_intro_delay(*, position: float | None = None,
                                  duration: float | None = None,
                                  sample: bool = True) -> float:
    """Return seconds to delay DJ voiceover for a cleaner instrumental window."""
    if position is not None and position > 2.0:
        return 0.0
    values = None
    if sample:
        values = await sample_leading_energy(SAMPLE_SECONDS)
    if values:
        return suggested_shift_from_energy(values)
    return suggested_shift_from_timing(position=position, duration=duration)


async def vocal_aware_outro_adjust(remaining: float | None, *,
                                   safe_min_tail: float = 0.5) -> float:
    """Outro helper: don't shove voice into the last syllable; small lead pad."""
    if remaining is None:
        return safe_min_tail
    if remaining < safe_min_tail:
        return safe_min_tail
    return 0.0
