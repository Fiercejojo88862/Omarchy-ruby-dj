"""Dual-DJ co-host banter: DJ Ruby + contrasting local Piper voice."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import shutil
import urllib.request
from pathlib import Path

from .audio_engine import FM_FILTER, AudioEngineError

LOGGER = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PRIMARY_SPEAKER = "DJ Ruby"
GUEST_SPEAKER = "Guest"  # Backwards-compatible speaker tag; generated shows use real names.
GUEST_PROFILES: tuple[dict[str, str], ...] = (
    {"name": "Cleo Bennett", "style": "warm, curious, concise", "voice_hint": "alba"},
    {"name": "Marcus Reed", "style": "sharp, playful, thoughtful", "voice_hint": "ryan"},
    {"name": "Priya Shah", "style": "energetic, insightful, naturally funny", "voice_hint": "jenny"},
    {"name": "Sam Ortiz", "style": "relaxed, observant, warmly skeptical", "voice_hint": "southern"},
    {"name": "Nora Blake", "style": "quick-witted, kind, conversational", "voice_hint": "alba"},
    {"name": "Theo Williams", "style": "measured, friendly, imaginative", "voice_hint": "ryan"},
)
_RECENT_GUESTS: list[str] = []
SECONDARY_VOICE_CANDIDATES = (
    "en_US-ryan-high.onnx",
    "en_GB-alba-medium.onnx",
    "en_GB-jenny_dioco-medium.onnx",
    "en_GB-southern_english_female-low.onnx",
)


def find_secondary_voices() -> list[Path]:
    explicit = __import__("os").environ.get("RUBY_DJ_COHOST_VOICE", "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        return [p] if p.is_file() else []
    piper_dir = Path.home() / ".local/share/piper"
    return [p for name in SECONDARY_VOICE_CANDIDATES if (p := piper_dir / name).is_file()]


def find_secondary_voice() -> Path | None:
    voices = find_secondary_voices()
    return voices[0] if voices else None


def last_guest_name() -> str:
    return _RECENT_GUESTS[-1] if _RECENT_GUESTS else "Named guest"


def _fallback_lines(topic: str, user_name: str = "",
                    guest_name: str = "Cleo Bennett") -> list[tuple[str, str]]:
    return [
        (PRIMARY_SPEAKER, f"Please welcome {guest_name}. What are your thoughts on {topic}?"),
        (guest_name, f"Thanks. I'm {guest_name}; that question opens up plenty of angles."),
        (PRIMARY_SPEAKER, "What first pulled you into that perspective?"),
        (guest_name, "Honestly, it grew out of arguments I kept having and experiences worth sharing."),
        (PRIMARY_SPEAKER, "Where would you take that conversation next?"),
        (guest_name, "I'd challenge one assumption, then see what listeners bring to the table."),
    ]


async def _ollama_available(url: str) -> bool:
    try:
        def _check() -> bool:
            with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=2) as r:
                r.read()
            return True
        return await asyncio.to_thread(_check)
    except Exception:
        return False


def _ollama_base(settings) -> str:
    u = (getattr(settings, "ollama_url", "") or "").strip()
    if u.endswith("/api/generate"):
        return u[: -len("/api/generate")]
    return u or "http://localhost:11434"


async def generate_banter(settings, topic: str, context: str = "",
                          user_name: str = "",
                          guest_name: str = "Cleo Bennett",
                          guest_style: str = "conversational") -> list[tuple[str, str]]:
    """A named, open-ended guest conversation; fallback copy if offline."""
    base = _ollama_base(settings)
    model = getattr(settings, "ollama_model", "llama3.2:3b") or "llama3.2:3b"
    listener = (f"Optional listener name: {user_name}; do not repeat it. "
                if user_name.strip() else "")
    prompt = (
        f"Write 12-18 short alternating lines for a Silver Star Radio guest break. "
        f"Speakers: {PRIMARY_SPEAKER} (warm, bright, cute American pop host; no British slang) and "
        f"{guest_name} (named guest, {guest_style}, contrasting perspective, not mean). "
        f"Alternate starting with {PRIMARY_SPEAKER}; both speakers get equal time. "
        f"{PRIMARY_SPEAKER} first announces the guest's name; {guest_name} then "
        f"introduces themselves. Discuss the supplied topic but follow natural tangents "
        f"wherever the conversation takes you; do not restrict the subject or invent facts. "
        f"Include reactions, questions, humor, and a natural ending. Under 22 words per line. "
        f"No emoji, no markdown. Starting topic: {topic}. Context: {context[:500]}. "
        + listener
        + f"Format exactly 'DJ Ruby: ...' / '{guest_name}: ...'."
    )
    if await _ollama_available(base):
        try:
            payload = {"model": model, "prompt": prompt, "stream": False,
                       "options": {"temperature": 0.85, "num_predict": 600}}
            req = urllib.request.Request(
                base + "/api/generate", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"}, method="POST")

            def _post() -> dict:
                with urllib.request.urlopen(req, timeout=45) as r:
                    return json.loads(r.read().decode())

            data = await asyncio.to_thread(_post)
            raw = (data.get("response") or "").strip()
            lines: list[tuple[str, str]] = []
            for line in raw.splitlines():
                line = line.strip().lstrip("-").strip()
                if not line:
                    continue
                speaker_prefix, separator, content = line.partition(":")
                tag = speaker_prefix.strip().lower()
                if separator and tag in {
                    PRIMARY_SPEAKER.lower(), "dj", "cara", "ruby", "dj ruby",
                }:
                    who = PRIMARY_SPEAKER
                    line = content.strip()
                elif separator and tag in {
                    guest_name.lower(), GUEST_SPEAKER.lower(), "guest", "cohost", "co-host",
                }:
                    who = guest_name
                    line = content.strip()
                else:
                    who = PRIMARY_SPEAKER if len(lines) % 2 == 0 else guest_name
                if not line:
                    continue
                lines.append((who, line))
                if len(lines) >= 18:
                    break
            if len(lines) >= 12:
                return lines[:18]
        except Exception:
            LOGGER.debug("dual-DJ Ollama failed", exc_info=True)
    return _fallback_lines(topic, user_name, guest_name)


async def _run(cmd: list[str], *, timeout: float = 60.0,
               stdin_data: bytes | None = None) -> int:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.communicate(stdin_data), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 1
    return proc.returncode or 0


async def _render_voice(text: str, voice_model: Path, piper_bin: Path,
                        piper_length_scale: float, out: Path, ffmpeg: str,
                        tmp_raw: Path) -> bool:
    tmp_raw.unlink(missing_ok=True)
    out.unlink(missing_ok=True)
    piper_cmd = [str(piper_bin), "--model", str(voice_model),
                 "--output_file", str(tmp_raw),
                 "--length-scale", f"{piper_length_scale:.3f}",
                 "--noise-scale", "0.85", "--noise-w", "0.95",
                 "--sentence-silence", "0.05"]
    if await _run(piper_cmd, timeout=90, stdin_data=text.encode("utf-8")) != 0:
        return False
    if not tmp_raw.is_file():
        return False
    if await _run([ffmpeg, "-v", "error", "-y", "-i", str(tmp_raw),
                   "-af", FM_FILTER, "-ar", "48000", "-ac", "2",
                   "-c:a", "pcm_s16le", str(out)], timeout=60) != 0:
        return False
    return out.is_file() and out.stat().st_size > 100


def _make_silence(path: Path, seconds: float = 0.35, sr: int = 48000) -> None:
    import wave
    n = int(seconds * sr)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(b"\x00\x00\x00\x00" * n)


async def render_dual_break(audio: AudioEngine, topic: str, *,
                            context: str = "", output: Path | None = None,
                            user_name: str = "") -> Path:
    """Render a named guest break; caller handles ducking/playback."""
    settings = audio.settings
    piper_bin = settings.piper_bin
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    primary_voice = settings.piper_model
    secondary_voices = find_secondary_voices()
    if not secondary_voices:
        raise AudioEngineError("No contrasting secondary local Piper voice found")

    recent = set(_RECENT_GUESTS[-len(GUEST_PROFILES) + 1:])
    available = [p for p in GUEST_PROFILES if p["name"] not in recent] or list(GUEST_PROFILES)
    guest = random.choice(available)
    _RECENT_GUESTS.append(guest["name"])
    del _RECENT_GUESTS[:-20]

    voice_names = {
        "alba": "en_GB-alba-medium.onnx",
        "ryan": "en_US-ryan-high.onnx",
        "jenny": "en_GB-jenny_dioco-medium.onnx",
        "southern": "en_GB-southern_english_female-low.onnx",
    }
    preferred = next(
        (p for p in secondary_voices if p.name == voice_names.get(guest["voice_hint"], "")),
        None,
    )
    secondary = preferred or random.choice(secondary_voices)
    lines = await generate_banter(
        settings, topic, context, user_name,
        guest_name=guest["name"], guest_style=guest["style"],
    )
    guest_name = guest["name"]
    if not any(guest_name.lower() in text.lower() for _, text in lines[:3]):
        lines.insert(0, (PRIMARY_SPEAKER, f"Please welcome {guest_name}."))
    if not any(speaker == guest_name for speaker, _ in lines[:4]):
        lines.insert(1, (guest_name, f"Thanks. I'm {guest_name}."))
    # Re-align speakers after any introduction repairs.
    lines = [
        (PRIMARY_SPEAKER if i % 2 == 0 else guest_name, text)
        for i, (_, text) in enumerate(lines[:18])
    ]

    output = Path(output) if output else None
    work = output.parent if output else Path("/tmp")
    output = output or work / "dual_dj_break.wav"
    parts_dir = work / "dual_dj_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    speech: list[Path] = []
    silence = parts_dir / "silence.wav"
    _make_silence(silence)

    for i, (speaker, text) in enumerate(lines[:18]):
        voice = primary_voice if speaker == PRIMARY_SPEAKER else secondary
        part = parts_dir / f"part{i}.wav"
        raw = parts_dir / f"part{i}_raw.wav"
        if speaker == PRIMARY_SPEAKER:
            raw.unlink(missing_ok=True)
            part.unlink(missing_ok=True)
            await audio._render_raw_voice(text, raw)
            ok = await _run([
                ffmpeg, "-v", "error", "-y", "-i", str(raw),
                "-af", FM_FILTER, "-ar", "48000", "-ac", "2",
                "-c:a", "pcm_s16le", str(part),
            ], timeout=60) == 0 and part.is_file() and part.stat().st_size > 100
        else:
            ok = await _render_voice(text, voice, piper_bin,
                                     settings.piper_length_scale, part, ffmpeg, raw)
        if not ok:
            continue
        speech.append(part)
    if len(speech) < 2:
        raise AudioEngineError("Could not render dual-DJ voices")
    rendered: list[Path] = []
    for p in speech:
        rendered.append(p)
        rendered.append(silence)
    rendered.pop()  # no trailing silence

    listing = parts_dir / "concat.txt"
    listing.write_text("".join(f"file '{p}'\n" for p in rendered), encoding="utf-8")
    if await _run([ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0",
                   "-i", str(listing), "-c:a", "pcm_s16le", str(output)],
                  timeout=60) != 0 or not output.is_file():
        raise AudioEngineError("Could not concatenate dual-DJ break")
    return output
