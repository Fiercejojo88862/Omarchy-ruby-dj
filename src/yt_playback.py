"""YouTube streaming through yt-dlp + mpv, with DJ ducking kept intact.

Tracks are resolved honestly: known URLs play directly; query-only discovery
uses `ytsearch1:` resolution by mpv/yt-dlp; nothing is invented.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

LOGGER = logging.getLogger(__name__)

MPV = shutil.which("mpv") or "mpv"
YT_DLP = shutil.which("yt-dlp") or "yt-dlp"


@dataclass
class YtTrack:
    title: str = ""
    artist: str = ""
    query: str = ""
    url: str = ""

    def target(self) -> str:
        if self.url:
            return self.url
        if self.title or self.artist:
            q = " ".join(p for p in (self.artist, self.title) if p).strip()
            return f"ytsearch1:{q}" if q else ""
        if self.query:
            return f"ytsearch1:{self.query}"
        return ""


class YtPlayback:
    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None

    async def stop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.returncode is None:
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            except ProcessLookupError:
                pass
        self._proc = None
        try:
            import shutil as _shutil
            if getattr(self, "_work", None):
                _shutil.rmtree(getattr(self, "_work"), ignore_errors=True)
                self._work = None
        except Exception:
            pass

    async def play(self, tracks: list[YtTrack], *, audio_only: bool = True,
                   automix: bool = True, crossfade: float = 5.0) -> bool:
        await self.stop()
        prepared = [t for t in tracks if t.target()]
        if not prepared:
            return False
        if shutil.which("mpv") is None:
            LOGGER.warning("mpv not installed; cannot stream YouTube")
            return False

        targets: list[str] = []
        if automix and len(prepared) > 1:
            rendered = await self._render_crossfade_playlist(prepared, crossfade=crossfade)
            if rendered:
                targets = [rendered]
            else:
                LOGGER.warning("Rendered Automix failed; streaming individual tracks in order")
                try:
                    import shutil as _shutil
                    if getattr(self, "_work", None):
                        _shutil.rmtree(getattr(self, "_work"), ignore_errors=True)
                        self._work = None
                except Exception:
                    pass
                targets = [t.target() for t in prepared if t.target()]
        else:
            targets = [t.target() for t in prepared if t.target()]

        args = [
            MPV, "--no-video", "--audio-display=no", "--force-window=no",
            "--really-quiet", "--prefetch-playlist=yes", "--ytdl=yes",
            f"--script-opts=ytdl_hook-ytdl_path={YT_DLP}",
        ]
        if targets == [t.target() for t in prepared if t.target()]:
            args.append("--gapless-audio=yes")
        args.extend(targets)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            LOGGER.exception("mpv failed to start")
            return False
        return True

    async def _render_crossfade_playlist(self, tracks: list[YtTrack], *,
                                         crossfade: float = 5.0) -> str | None:
        """Render source tracks with FFmpeg per-pair acrossfades into one file."""
        try:
            from .offline_mix import _combine_gapless, _fetch_track
        except Exception:
            LOGGER.debug("offline mix helpers unavailable", exc_info=True)
            return None
        import tempfile
        work = Path(tempfile.mkdtemp(prefix="ruby-dj-automix-"))
        self._work = str(work)
        rendered: list[Path] = []
        for i, t in enumerate(tracks, start=1):
            track = {
                "title": t.title, "artist": t.artist, "query": t.query,
                "url": t.url, "source": "youtube",
            }
            # _fetch_track doesn't accept URLs; handle URL queries directly.
            if t.url:
                # simple URL fetch path
                src_pattern = str(work / f"url{i}.%(ext)s")
                ok = await _run([
                    YT_DLP, "--no-playlist", "-x", "--audio-format", "wav",
                    "-o", src_pattern, t.url], timeout=240)
                srcs = [p for p in work.glob(f"url{i}*") if p.is_file()]
                if ok != 0 or not srcs:
                    continue
                song = work / f"song{i}.wav"
                if await _run([shutil.which("ffmpeg") or "ffmpeg", "-v", "error",
                               "-y", "-i", str(srcs[0]), "-ar", "48000", "-ac", "2",
                               str(song)], timeout=120) != 0:
                    continue
            else:
                song = await _fetch_track(track, work, i)
            if song:
                rendered.append(song)
        if len(rendered) < 2:
            return None
        output = work / "automix.m4a"
        ok = await _combine_gapless(rendered, output, "m4a", crossfade=crossfade,
                                    title="On Today", artist="DJ Ruby")
        return str(output) if ok else None

def split_playlist(mix_tracks: list[dict]) -> tuple[list[dict], list[YtTrack]]:
    apple: list[dict] = []
    youtube: list[YtTrack] = []
    for t in mix_tracks:
        src = (t.get("source") or "").lower()
        if src == "youtube":
            youtube.append(YtTrack(
                title=t.get("title", ""), artist=t.get("artist", ""),
                query=t.get("query", ""), url=t.get("url", "")))
        else:
            apple.append(t)
    return apple, youtube
