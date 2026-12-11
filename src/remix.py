"""Render optional FFmpeg remix variants for local or licensed audio only."""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

REMIX_VARIANTS = ("nightcore", "slowed", "slowed_reverb", "bass_boost")

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"


async def _sample_rate(source: Path) -> int:
    proc = await asyncio.create_subprocess_exec(
        FFPROBE, "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=sample_rate", "-of", "csv=p=0", str(source),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    try:
        return int(out.decode().strip()) or 48000
    except ValueError:
        return 48000


def _filter(name: str, sample_rate: int) -> str:
    if name in {"nightcore", "slowed", "slowed_reverb"}:
        factor = 1.12 if name == "nightcore" else 0.88
        chain = f"asetrate={sample_rate}*{factor},aresample={sample_rate}"
        if name == "slowed_reverb":
            chain += ",aecho=0.8:0.88:60:0.4"
        return chain
    if name == "bass_boost":
        return "bass=g=8"
    raise ValueError(name)


async def render_remix_variants(source: str | Path, output_dir: str | Path | None = None) -> list[Path]:
    source = Path(source).expanduser()
    if not source.is_file():
        raise FileNotFoundError(source)
    destination = Path(output_dir).expanduser() if output_dir else source.parent / "remixes"
    destination.mkdir(parents=True, exist_ok=True)
    sample_rate = await _sample_rate(source)
    rendered: list[Path] = []
    for name in REMIX_VARIANTS:
        output = destination / f"{source.stem}.{name}.m4a"
        proc = await asyncio.create_subprocess_exec(
            FFMPEG, "-v", "error", "-y", "-i", str(source), "-vn",
            "-af", _filter(name, sample_rate), "-c:a", "aac", str(output),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        if await proc.wait() == 0 and output.is_file():
            rendered.append(output)
    return rendered
