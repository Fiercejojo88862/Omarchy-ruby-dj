"""Shared audio levels for the Ruby DJ app.

Runs ONE cava child process reading the PipeWire monitor of the default sink
(the mix the user actually hears, including Ruby's voice) and emits raw ASCII
spectrum frames: `bars` bands ordered low->high, each 0..ascii_max_range.

Nothing is installed. If cava is missing, levels stay flat (all zeros).
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from pathlib import Path

LOGGER = logging.getLogger("dj_cara.levels")

BARS = 24
MAX_RANGE = 1000
FRAMERATE = 30

CONFIG = f"""[general]
framerate = {FRAMERATE}
bars = {BARS}
autosens = 1
lower_cutoff_freq = 60
higher_cutoff_freq = 12000
sleep_timer = 0

[input]
method = pipewire
source = auto
active = 1
virtual = 1

[output]
method = raw
raw_target = /dev/stdout
data_format = ascii
ascii_max_range = {MAX_RANGE}
bar_delimiter = 59
frame_delimiter = 10
channels = mono
mono_option = average

[smoothing]
noise_reduction = 25
"""


def parse_frame(line: str) -> list[int] | None:
    """Parse one raw ascii cava frame (`b;b;b;…[;]\n`); None if invalid."""
    if not line:
        return None
    raw = line.strip().strip(";")
    if not raw:
        return None
    parts = raw.split(";")
    if len(parts) < BARS:
        return None
    parts = parts[:BARS]
    try:
        vals = [max(0, min(MAX_RANGE, int(v))) for v in parts if v != ""]
    except ValueError:
        return None
    if len(vals) < BARS:
        return None
    return vals


class LevelSource:
    """Supervised single cava instance. `latest` holds the last good frame."""

    def __init__(self) -> None:
        self.latest: list[int] = [0] * BARS
        self.peak = 0
        self.frames = 0
        self.available = shutil.which("cava") is not None
        self.error = "" if self.available else "cava not installed"
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task[None] | None = None
        self._config_path: Path | None = None

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        if not self.available:
            return
        if self._task is not None:
            return
        tmp = tempfile.NamedTemporaryFile(
            "w", prefix="ruby-dj-cava-", suffix=".conf", delete=False,
        )
        tmp.write(CONFIG)
        tmp.close()
        self._config_path = Path(tmp.name)
        self._task = asyncio.create_task(self._supervise(), name="ruby-dj-levels")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=2)
            except TimeoutError:
                self._proc.kill()
        self._proc = None
        if self._config_path is not None:
            try:
                self._config_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._config_path = None
        self.latest = [0] * BARS
        self.peak = 0

    def snapshot(self, speaking: bool = False, enabled: bool = True) -> dict:
        bands = list(self.latest) if self.running and enabled else [0] * BARS
        return {
            "ok": True,
            "bands": bands,
            "peak": max(bands) if bands else 0,
            "speaking": bool(speaking and enabled),
            "available": self.available,
            "error": self.error,
        }

    async def _supervise(self) -> None:
        backoff = 1.0
        while True:
            try:
                await self._run_once()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep visualiser resilient
                self.error = str(exc)
                LOGGER.warning("cava crashed: %s; restart in %.1fs", exc, backoff)
            finally:
                if self._proc is not None and self._proc.returncode is None:
                    self._proc.terminate()
                    try:
                        await asyncio.wait_for(self._proc.wait(), timeout=2)
                    except TimeoutError:
                        self._proc.kill()
                self._proc = None
                self.latest = [0] * BARS
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                raise
            backoff = min(backoff * 2, 15.0)

    async def _run_once(self) -> None:
        assert self._config_path is not None
        self._proc = await asyncio.create_subprocess_exec(
            "cava", "-p", str(self._config_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout = self._proc.stdout
        assert stdout is not None
        while True:
            line_bytes = await stdout.readline()
            if not line_bytes:
                raise RuntimeError("cava exited")
            frame = parse_frame(line_bytes.decode("ascii", "replace"))
            if frame is None:
                continue
            self.latest = frame
            self.peak = max(frame)
            self.frames += 1
            if self.frames == 1:
                self.error = ""
