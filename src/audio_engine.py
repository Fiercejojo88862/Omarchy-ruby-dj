"""Piper synthesis, FM mastering, Firefox ducking, and playback."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from .config import Settings

LOGGER = logging.getLogger(__name__)

RAW_WAV = Path("/tmp/ruby_raw.wav")
EQ_WAV = Path("/tmp/ruby_eq.wav")
BROADCAST_WAV = Path("/tmp/ruby_broadcast.wav")
TAIL_RAW = Path("/tmp/dj_cara_tail.wav")
TAIL_FX = Path("/tmp/dj_cara_tail_fx.wav")
SIGNOFF_WAV = Path("/tmp/dj_cara_signoff.wav")

_AUDIO_APPS = ("firefox", "spotify", "vlc", "sidra")

EDGE_TTS_NAME = "edge-tts"
# A failing online voice should tell the listener once, not once per announcement.
VOICE_ALERT_INTERVAL = 300.0


def _edge_tts_command() -> list[str] | None:
    """Resolve the edge-tts CLI even when the service PATH is minimal.

    systemd user services on this machine start with
    ``PATH=/usr/local/bin:/usr/bin``, which hides ``~/.local/bin/edge-tts``.
    Resolution order: ``DJ_EDGE_TTS_BIN`` override, PATH lookup, then the
    usual install locations, then the module in the running interpreter.
    """
    candidates: list[str] = []
    override = (os.environ.get("DJ_EDGE_TTS_BIN") or "").strip()
    if override:
        candidates.append(override)
    found = shutil.which(EDGE_TTS_NAME)
    if found:
        candidates.append(found)
    candidates += [
        str(Path.home() / ".local" / "bin" / EDGE_TTS_NAME),
        f"/usr/local/bin/{EDGE_TTS_NAME}",
        f"/usr/bin/{EDGE_TTS_NAME}",
    ]
    seen: set[str] = set()
    for candidate in candidates:
        path = Path(candidate).expanduser()
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.is_file() and os.access(path, os.X_OK):
            return [key]
    try:
        import edge_tts  # noqa: F401  (module available to this interpreter)
    except Exception:
        return None
    return [sys.executable, "-m", "edge_tts"]

FM_FILTER = (
    "highpass=f=280,"
    "lowpass=f=3600,"
    "acompressor=threshold=-18dB:ratio=4:attack=4:release=45,"
    "equalizer=f=3000:t=q:w=1.2:g=3,"
    "equalizer=f=12000:t=q:w=1.0:g=2,"
    "dynaudnorm"
)


class AudioEngineError(RuntimeError):
    """Raised when a required audio operation fails."""



# ------------------------------------------------------------------
# Feature 8: Broadcast Booth Mixing — beds + vinyl + Silver Star Radio stinger
# ------------------------------------------------------------------
BOOTH_WAV = Path("/tmp/ruby_booth.wav")
BOOTH_RAW = Path("/tmp/ruby_booth_raw.wav")
BOOTH_BED_WAV = Path("/tmp/ruby_booth_bed.wav")
BOOTH_FM_WAV = Path("/tmp/ruby_booth_fm.wav")


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def find_broadcast_beds() -> dict[str, Path]:
    project = _project_root()
    beds_dir = project / "assets" / "beds"
    stingers_dir = project / "assets" / "stingers"
    found: dict[str, Path] = {}

    def _first(directory: Path, names: tuple[str, ...], key: str) -> None:
        if not directory.is_dir():
            return
        for name in names:
            for ext in (".wav", ".mp3", ".ogg"):
                p = directory / (name + ext)
                if p.is_file():
                    found[key] = p
                    return

    _first(beds_dir, ("radio_bed", "bed", "silver_star_radio_bed"), "bed")
    _first(beds_dir, ("vinyl_crackle", "crackle", "vinyl"), "vinyl")
    _first(stingers_dir, ("silver_star", "silver_star_radio", "silverstar"), "stinger")
    if "stinger" not in found:
        _first(stingers_dir, ("chime",), "stinger")
    return found


class AudioEngine:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._announcement_lock = asyncio.Lock()
        self._ducked_sink_ids: set[int] = set()
        self._pactl = shutil.which("pactl")
        self._pw_play = shutil.which("pw-play")
        self._pw_record = shutil.which("pw-record")
        self._ffmpeg = shutil.which("ffmpeg")
        self._ffprobe = shutil.which("ffprobe")
        self._edge_command = _edge_tts_command()
        self._last_voice_alert = 0.0
        self._last_voice_error = ""

    async def _alert_online_voice_down(self, reason: str) -> None:
        """Popup: the online voice is unavailable and Piper is covering."""
        self._last_voice_error = reason.strip()
        now = time.monotonic()
        if now - self._last_voice_alert < VOICE_ALERT_INTERVAL:
            return
        self._last_voice_alert = now
        detail = self._last_voice_error or "edge-tts did not respond"
        await self._notify(
            f"Ruby AI: my online voice is down, so I'm on the local Piper "
            f"voice right now. Reason: {detail}",
            summary="Ruby AI",
        )

    async def _render_edge_tts(
        self, text: str, output: Path, *, voice: str, pitch: str,
        rate: str, volume: str,
    ) -> bool:
        """Render energetic online speech; reduce punctuation dead air."""
        edge = self._edge_command
        if not edge:
            LOGGER.error(
                "Online voice unavailable: edge-tts not found in PATH or "
                "~/.local/bin; falling back to Piper"
            )
            await self._alert_online_voice_down("edge-tts is not installed or not on PATH")
            return False
        # Keep sentence energy without inserting an extra pause after commas.
        talking = re.sub(r",\s*", " ", text)
        talking = re.sub(r"\s+,", "", talking)
        talking = re.sub(r"(?<=[A-Za-z0-9])\.(?=\s|$)", "!", talking)
        output.unlink(missing_ok=True)
        command = [
            *edge,
            "--voice", voice,
            "--pitch=" + pitch,
            "--rate=" + rate,
            "--volume=" + volume,
            "--text", talking,
            "--write-media", str(output),
            "--no-progress",
        ]
        code, _stdout, stderr = await self._run_command(command, timeout=90)
        if code != 0 or not output.is_file() or output.stat().st_size < 100:
            reason = self._error_text(stderr) or f"edge-tts exited {code}"
            LOGGER.warning("Online voice failed: %s", reason)
            output.unlink(missing_ok=True)
            await self._alert_online_voice_down(reason)
            return False
        return True

    async def _render_raw_voice(self, text: str, output: Path) -> None:
        """Render raw voice, preferring regular Ruby's online voice when selected."""
        output.unlink(missing_ok=True)
        conf_path = Path.home() / ".config" / "voice-assistant" / "voice.conf"
        try:
            lines = conf_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        regular: dict[str, str] = {}
        for line in lines:
            key, separator, value = line.partition("=")
            if separator:
                regular[key.strip()] = value.split("#", 1)[0].strip()

        def voice_setting(regular_key: str, env_key: str, default: str) -> str:
            return (os.environ.get(env_key) or regular.get(regular_key) or default).strip()

        engine = voice_setting("VOICE_ENGINE", "DJ_TTS_ENGINE", "piper").lower()
        if engine in {"edge", "online", "microsoft", "microsoft_edge"}:
            rendered = await self._render_edge_tts(
                text, output,
                voice=voice_setting(
                    "VOICE_EDGE_VOICE", "DJ_EDGE_VOICE", "en-US-EmmaMultilingualNeural",
                ),
                pitch=voice_setting("VOICE_EDGE_PITCH", "DJ_EDGE_PITCH", "+10Hz"),
                rate=voice_setting("VOICE_EDGE_RATE", "DJ_EDGE_RATE", "+0%"),
                volume=voice_setting("VOICE_EDGE_VOLUME", "DJ_EDGE_VOLUME", "+0%"),
            )
            if rendered:
                LOGGER.info(
                    "Synthesizing DJ voice with regular Ruby online voice (%s)",
                    " ".join(self._edge_command or ["edge-tts"]),
                )
                return
            LOGGER.warning("Online voice failed; falling back to Piper")

        piper = str(self.settings.piper_bin)
        piper_command = [
            piper,
            "--model", str(self.settings.piper_model),
            "--output_file", str(output),
            "--length-scale", f"{self.settings.piper_length_scale:.3f}",
            "--noise-scale", f"{self.settings.piper_noise_scale:.3f}",
            "--noise-w", f"{self.settings.piper_noise_w:.3f}",
            "--sentence-silence", f"{self.settings.piper_sentence_silence:.3f}",
        ]
        LOGGER.info("Synthesizing DJ voice with Piper fallback")
        code, _stdout, stderr = await self._run_command(
            piper_command, timeout=90, stdin_data=text.encode("utf-8"),
        )
        if code != 0:
            raise AudioEngineError(f"Piper failed ({code}): {self._error_text(stderr)}")
        if not output.is_file() or output.stat().st_size < 100:
            raise AudioEngineError("Voice synthesis produced no usable output")

    async def synthesize_radio_voice(self, text: str) -> Path:
        """Synthesize text through Piper and the FM broadcast chain."""
        text = " ".join(text.split())
        if not text:
            raise AudioEngineError("Cannot synthesize empty DJ copy")
        if self._ffmpeg is None:
            raise AudioEngineError("ffmpeg is not installed")

        for path in (RAW_WAV, EQ_WAV, BROADCAST_WAV):
            path.unlink(missing_ok=True)
        await self._render_raw_voice(text, RAW_WAV)

        eq_command = [
            self._ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(RAW_WAV),
            "-af",
            FM_FILTER,
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(EQ_WAV),
        ]
        code, _stdout, stderr = await self._run_command(eq_command, timeout=60)
        if code != 0 or not EQ_WAV.is_file() or EQ_WAV.stat().st_size < 100:
            raise AudioEngineError(
                f"ffmpeg FM mastering failed ({code}): {self._error_text(stderr)}"
            )

        stinger = self._pick_stinger()
        if stinger is not None:
            merged = await self._merge_stinger(stinger, EQ_WAV, BROADCAST_WAV)
            if merged:
                LOGGER.info("Prepended stinger: %s", stinger.name)
                return BROADCAST_WAV
            LOGGER.warning(
                "Stinger merge failed; broadcasting without %s", stinger.name
            )

        EQ_WAV.replace(BROADCAST_WAV)
        return BROADCAST_WAV


    async def render_broadcast_break(self, text: str, output: Path | None = None,
                                     *, include_stinger: bool = True) -> Path:
        """Feature 8 — render one Silver Star Radio break.

        Voice (Piper) + subtle radio bed + vinyl crackle + station stinger,
        layered *under* voice; **then** FM mastering. `text` is spoken copy
        (station IDs, intros, weather...). Returns rendered wav path.
        """
        text = " ".join(text.split())
        if not text:
            raise AudioEngineError("Cannot synthesize empty broadcast break")
        if self._ffmpeg is None:
            raise AudioEngineError("ffmpeg is not installed")
        output = output or BOOTH_WAV

        for path in (BOOTH_RAW, BOOTH_BED_WAV, BOOTH_FM_WAV, output):
            path.unlink(missing_ok=True)
        await self._render_raw_voice(text, BOOTH_RAW)

        beds = find_broadcast_beds()
        voice_input = BOOTH_RAW
        if beds:
            mixed = await self._mix_booth_beds_under(
                BOOTH_RAW, BOOTH_BED_WAV, beds,
                include_stinger=include_stinger)
            if mixed:
                voice_input = BOOTH_BED_WAV

        eq_command = [
            self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(voice_input), "-af", FM_FILTER,
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(output),
        ]
        code, _stdout, stderr = await self._run_command(eq_command, timeout=60)
        if code != 0 or not output.is_file() or output.stat().st_size < 100:
            raise AudioEngineError(
                f"ffmpeg FM mastering failed ({code}): {self._error_text(stderr)}")
        return output

    async def _mix_booth_beds_under(self, voice_raw: Path, output: Path,
                                    beds: dict[str, Path], *,
                                    include_stinger: bool = True) -> bool:
        if self._ffmpeg is None or not voice_raw.is_file():
            return False
        gain = max(0.0, self.settings.dj_voice_gain)
        inputs = [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                  "-i", str(voice_raw)]
        filters = ["[0:a]aformat=sample_rates=48000:channel_layouts=stereo[voice]"]
        labels = ["[voice]"]
        n_in = 1

        if "bed" in beds:
            inputs += ["-stream_loop", "-1", "-i", str(beds["bed"])]
            i = n_in; n_in += 1
            filters.append(
                f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"volume=0.06[bed]")
            labels.append("[bed]")
        if "vinyl" in beds:
            inputs += ["-stream_loop", "-1", "-i", str(beds["vinyl"])]
            i = n_in; n_in += 1
            filters.append(
                f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"volume=0.10[vinyl]")
            labels.append("[vinyl]")
        if include_stinger and "stinger" in beds:
            inputs += ["-i", str(beds["stinger"])]
            i = n_in; n_in += 1
            filters.append(
                f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"volume={0.22 * gain:.3f},apad[sting]")
            labels.append("[sting]")

        filters.append(
            "".join(labels)
            + f"amix=inputs={len(labels)}:duration=first:dropout_transition=0:"
              "normalize=0[out]")
        command = inputs + ["-filter_complex", ";".join(filters),
                            "-map", "[out]", "-ar", "48000", "-ac", "2",
                            "-c:a", "pcm_s16le", str(output)]
        try:
            code, _stdout, stderr = await self._run_command(command, timeout=60)
        except Exception:
            LOGGER.debug("booth bed mix failed", exc_info=True)
            return False
        if code != 0 or not output.is_file() or output.stat().st_size < 100:
            LOGGER.debug("booth bed ffmpeg error: %s", self._error_text(stderr))
            return False
        return True

    async def _merge_stinger(
        self, stinger: Path, voice: Path, output: Path
    ) -> bool:
        if self._ffmpeg is None:
            return False
        command = [
            self._ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(stinger),
            "-i",
            str(voice),
            "-filter_complex",
            (
                "[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"volume={0.8 * max(0.0, self.settings.dj_voice_gain):.3f}[sting];"
                "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[voice];"
                "[sting][voice]acrossfade=d=0.2:c1=tri:c2=tri[out]"
            ),
            "-map",
            "[out]",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(output),
        ]
        code, _stdout, stderr = await self._run_command(command, timeout=60)
        if code != 0 or not output.is_file() or output.stat().st_size < 100:
            LOGGER.debug("Stinger ffmpeg error: %s", self._error_text(stderr))
            return False
        return True

    def _pick_stinger(self) -> Path | None:
        directory = self.settings.stingers_dir
        if not directory.is_dir():
            return None
        candidates = sorted(
            path for path in directory.glob("*.wav") if path.is_file()
        )
        if not candidates:
            return None

        mode = (self.settings.stinger_mode or "every").casefold()
        if mode in {"off", "none", "no"}:
            return None

        if not hasattr(self, "_stinger_counter"):
            self._stinger_counter = 0
        self._stinger_counter += 1

        if mode in {"every_n", "every-n"}:
            every = max(1, self.settings.stinger_every_n)
            if self._stinger_counter % every != 0:
                return None
        elif mode in {"top_of_hour", "top-of-hour"}:
            from datetime import datetime

            if datetime.now().minute != 0 and self._stinger_counter % 997 != 0:
                return None

        # Sequential cursor so "reroll next stinger" can skip forward.
        if not hasattr(self, "_stinger_cursor"):
            self._stinger_cursor = 0
        chosen = candidates[self._stinger_cursor % len(candidates)]
        return chosen

    def reroll_stinger(self) -> None:
        if not hasattr(self, "_stinger_cursor"):
            self._stinger_cursor = 0
        self._stinger_cursor += 1

    def _choose_stinger(self) -> Path | None:
        return self._pick_stinger()

    async def get_firefox_sink_inputs(self) -> list[int]:
        """Return PipeWire/Pulse sink-input indexes belonging to Firefox."""
        if self._pactl is None:
            raise AudioEngineError("pactl is not installed")

        code, stdout, _stderr = await self._run_command(
            [self._pactl, "--format=json", "list", "sink-inputs"], timeout=3
        )
        if code == 0:
            try:
                payload = json.loads(stdout.decode("utf-8", errors="replace"))
                indexes: list[int] = []
                if isinstance(payload, list):
                    for entry in payload:
                        if not isinstance(entry, dict):
                            continue
                        properties = entry.get("properties")
                        if not isinstance(properties, dict):
                            continue
                        binary = str(properties.get("application.process.binary", ""))
                        name = str(properties.get("application.name", ""))
                        label = (binary + " " + name).casefold()
                        if any(app in label for app in _AUDIO_APPS):
                            try:
                                indexes.append(int(entry["index"]))
                            except (KeyError, TypeError, ValueError):
                                continue
                if indexes:
                    return sorted(set(indexes))
                if isinstance(payload, list):
                    # Valid JSON can legitimately mean "no Firefox stream".
                    return []
            except (json.JSONDecodeError, UnicodeDecodeError):
                LOGGER.debug("pactl JSON parsing failed; using text fallback")

        code, stdout, stderr = await self._run_command(
            [self._pactl, "list", "sink-inputs"], timeout=3
        )
        if code != 0:
            raise AudioEngineError(
                f"pactl could not list sink inputs: {self._error_text(stderr)}"
            )
        text = stdout.decode("utf-8", errors="replace")
        indexes = []
        for block in re.split(r"(?=^Sink Input #\d+)", text, flags=re.MULTILINE):
            match = re.search(r"^Sink Input #(\d+)", block, flags=re.MULTILINE)
            if not match:
                continue
            if re.search(
                r'(?im)^\s*application\.(?:process\.binary|name)\s*=\s*"[^"]*(?:firefox|spotify|vlc|sidra)',
                block,
            ):
                indexes.append(int(match.group(1)))
        return sorted(set(indexes))

    async def ramp_firefox_volume(
        self,
        sink_ids: list[int],
        start_pct: int,
        end_pct: int,
        steps: int = 10,
        duration: float = 0.45,
    ) -> None:
        if not sink_ids or steps <= 0:
            return
        if self._pactl is None:
            raise AudioEngineError("pactl is not installed")

        start_pct = max(0, min(100, int(start_pct)))
        end_pct = max(0, min(100, int(end_pct)))
        delay = max(0.0, duration) / steps

        for step in range(1, steps + 1):
            percent = round(start_pct + (end_pct - start_pct) * step / steps)
            await asyncio.gather(
                *(
                    self._set_sink_volume(sink_id, percent)
                    for sink_id in sink_ids
                )
            )
            if delay:
                await asyncio.sleep(delay)

    async def _set_sink_volume(self, sink_id: int, percent: int) -> None:
        if self._pactl is None:
            return
        code, _stdout, stderr = await self._run_command(
            [self._pactl, "set-sink-input-volume", str(sink_id), f"{percent}%"],
            timeout=2,
        )
        if code != 0:
            LOGGER.debug(
                "Could not set sink input %s volume: %s",
                sink_id,
                self._error_text(stderr),
            )

    async def broadcast_rendered_announcement(self, text: str, audio_path: Path,
                                              *, notify: bool = True) -> None:
        """Duck, play a pre-rendered audio file, restore. Same restore safety."""
        async with self._announcement_lock:
            text = " ".join(text.split()) or "DJ Ruby"
            sink_ids = await self.get_firefox_sink_inputs()
            try:
                if sink_ids:
                    self._ducked_sink_ids = set(sink_ids)
                    await self.ramp_firefox_volume(
                        sink_ids, self.settings.normal_volume_percent,
                        self.settings.duck_volume_percent)
                if notify:
                    await self._notify(text)
                if self._pw_play is None:
                    raise AudioEngineError("pw-play is not installed")
                code, _stdout, stderr = await self._run_command(
                    self._play_command(audio_path), timeout=180)
                if code != 0:
                    raise AudioEngineError(
                        f"pw-play failed ({code}): {self._error_text(stderr)}")
            finally:
                if sink_ids:
                    try:
                        await self.ramp_firefox_volume(
                            sink_ids, self.settings.duck_volume_percent,
                            self.settings.normal_volume_percent)
                    except Exception:
                        LOGGER.exception("Could not restore Firefox volume")
                        self.restore_now_sync()
                self._ducked_sink_ids.clear()

    async def broadcast_announcement(
        self, text: str, use_transition_fx: bool = False,
        *, display_text: str = "",
    ) -> None:
        """Duck Firefox, play one announcement, then restore everything.

        ``text`` is what gets synthesized (it may carry curated phonetic
        respellings); ``display_text`` is the clean copy for notifications.
        """
        async with self._announcement_lock:
            text = " ".join(text.split())
            shown = " ".join((display_text or text).split())
            if not text:
                return

            # Synthesize before touching volume: a TTS failure must not leave
            # the music ducked with no DJ.
            # Feature 8: when booth beds are present, render break with
            # bed + vinyl + station stinger *under* voice, then FM.
            try:
                from src.audio_engine import find_broadcast_beds
            except Exception:
                find_broadcast_beds = None  # type: ignore
            if find_broadcast_beds is not None and find_broadcast_beds():
                audio_path = await self.render_broadcast_break(text)
            else:
                audio_path = await self.synthesize_radio_voice(text)

            sink_ids = await self.get_firefox_sink_inputs()
            transition_applied = False
            if not sink_ids:
                LOGGER.warning(
                    "No Firefox sink input found; playing DJ voice without ducking"
                )

            try:
                if use_transition_fx and self.settings.easyeffects_transition_preset:
                    transition_applied = await self._set_easyeffects_preset(
                        self.settings.easyeffects_transition_preset,
                        "transition",
                    )

                if sink_ids:
                    self._ducked_sink_ids = set(sink_ids)
                    LOGGER.info(
                        "Ducking Firefox inputs %s to %d%%",
                        sink_ids,
                        self.settings.duck_volume_percent,
                    )
                    await self.ramp_firefox_volume(
                        sink_ids,
                        self.settings.normal_volume_percent,
                        self.settings.duck_volume_percent,
                    )

                await self._notify(shown)

                if self._pw_play is None:
                    raise AudioEngineError("pw-play is not installed")
                LOGGER.info("Broadcasting DJ Ruby announcement")
                code, _stdout, stderr = await self._run_command(
                    self._play_command(audio_path),
                    timeout=180,
                )
                if code != 0:
                    raise AudioEngineError(
                        f"pw-play failed ({code}): {self._error_text(stderr)}"
                    )
            finally:
                if sink_ids:
                    try:
                        await self.ramp_firefox_volume(
                            sink_ids,
                            self.settings.duck_volume_percent,
                            self.settings.normal_volume_percent,
                        )
                    except Exception:
                        LOGGER.exception("Could not restore Firefox volume")
                        self.restore_now_sync()
                if (
                    transition_applied
                    and self.settings.easyeffects_default_preset
                ):
                    await self._set_easyeffects_preset(
                        self.settings.easyeffects_default_preset,
                        "default",
                    )
                self._ducked_sink_ids.clear()

    # ------------------------------------------------------------------
    # Automix: capture the outgoing tail and blend it over the next intro
    # ------------------------------------------------------------------

    async def capture_firefox_tail(
        self, duration: float, output: Path = TAIL_RAW
    ) -> Path | None:
        """Record the last few seconds of Firefox's audio as a mixable tail."""
        if self._pw_record is None:
            LOGGER.warning("Automix: pw-record is not installed")
            return None
        if duration <= 0:
            return None
        monitor = await self._capture_monitor_source()
        if not monitor:
            LOGGER.warning("Automix: could not resolve a sink monitor source")
            return None

        output.unlink(missing_ok=True)
        try:
            process = await asyncio.create_subprocess_exec(
                self._pw_record,
                "--target",
                monitor,
                "-P",
                '{"stream.capture.sink": true}',
                "--rate",
                "48000",
                "--channels",
                "2",
                "--format",
                "s16",
                str(output),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            LOGGER.warning("Automix: could not start pw-record: %s", exc)
            return None

        try:
            await asyncio.sleep(duration)
        finally:
            if process.returncode is None:
                process.send_signal(signal.SIGINT)
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except TimeoutError:
                    process.kill()
                    await process.wait()

        if not output.is_file() or output.stat().st_size < 1000:
            LOGGER.warning("Automix: tail capture produced no usable audio")
            return None
        actual = await self._audio_duration(output)
        LOGGER.info(
            "Automix: captured %.2fs tail from %s",
            actual if actual is not None else duration,
            monitor,
        )
        return output

    async def broadcast_mix_tail(
        self,
        path: Path,
        level_percent: int,
        lowpass_hz: int,
        overlap_seconds: float,
        silence_trim: bool = True,
    ) -> bool:
        """Fade the captured tail into the incoming track."""
        if self._ffmpeg is None or self._pw_play is None:
            return False
        if not path.is_file():
            return False
        duration = await self._audio_duration(path)
        if duration is None or duration <= 0.3:
            return False

        overlap = min(overlap_seconds, duration)
        level = max(0.0, min(100, level_percent)) / 100
        lowpass = max(200, min(20000, lowpass_hz))
        TAIL_FX.unlink(missing_ok=True)
        command = [
            self._ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(path),
            "-ss",
            f"{duration - overlap:.3f}",
            "-af",
            (
                ("silenceremove=stop_periods=1:stop_duration=0.15:stop_threshold=-45dB," if silence_trim else "")
                + f"lowpass=f={lowpass},"
                + f"volume={level:.3f},"
                + "afade=t=in:st=0:d=0.15:curve=iqsin,"
                + f"afade=t=out:st=0:d={overlap:.3f}:curve=qsin"
            ),
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(TAIL_FX),
        ]
        code, _stdout, stderr = await self._run_command(command, timeout=30)
        if code != 0 or not TAIL_FX.is_file():
            LOGGER.warning("Automix: blend render failed: %s", self._error_text(stderr))
            return False

        LOGGER.info(
            "Automix: blending %.1fs tail over the new track at %d%%",
            overlap,
            level_percent,
        )
        try:
            async with self._announcement_lock:
                code, _stdout, stderr = await self._play_crossfade(overlap)
        except AudioEngineError as exc:
            LOGGER.warning("Automix: playback failed: %s", exc)
            return False
        if code != 0:
            LOGGER.warning(
                "Automix: pw-play failed (%s): %s",
                code,
                self._error_text(stderr),
            )
            return False
        return True

    async def _ramp_volume_equal_power(
        self, sink_ids: list[int], target: int, duration: float, *, steps: int = 24
    ) -> None:
        """Ramp 0→target with a sinusoidal (equal-power) rise."""
        import math

        if not sink_ids or steps <= 0:
            return
        end = max(0, min(100, int(target)))
        delay = max(0.0, duration) / steps
        for step in range(1, steps + 1):
            t = step / steps
            percent = round(end * math.sin(t * math.pi / 2))
            await asyncio.gather(
                *(self._set_sink_volume(sid, percent) for sid in sink_ids)
            )
            if delay:
                await asyncio.sleep(delay)

    async def _play_crossfade(self, duration: float) -> tuple[int, bytes, bytes]:
        sink_ids = await self.get_firefox_sink_inputs()
        play_command = [self._pw_play, str(TAIL_FX)]
        if not sink_ids:
            return await self._run_command(play_command, timeout=60)

        normal = self.settings.normal_volume_percent
        start = 0  # Fade the incoming track up symmetrically with tail fade-out.
        self._ducked_sink_ids = set(sink_ids)
        try:
            await self.ramp_firefox_volume(sink_ids, start, start, steps=1, duration=0)
            async with asyncio.TaskGroup() as tasks:
                playback = tasks.create_task(self._run_command(play_command, timeout=60))
                tasks.create_task(self._ramp_volume_equal_power(
                    sink_ids, normal, duration,
                ))
            return playback.result()
        finally:
            try:
                await self.ramp_firefox_volume(
                    sink_ids, normal, normal, steps=1, duration=0,
                )
            except Exception:
                LOGGER.exception("Automix: could not restore player volume")
                self.restore_now_sync()
            self._ducked_sink_ids.clear()

    async def _capture_monitor_source(self) -> str | None:
        """Pick a sink monitor; never the default mic input."""
        sinks = await self._list_sinks_raw()
        # If the user routed DJ voice to a specific sink, capture that monitor.
        output = (self.settings.output_sink or "").strip()
        if output:
            for sink in sinks:
                if sink.get("name") == output:
                    mon = sink.get("monitor_source")
                    return mon or f"{output}.monitor"
            return output if output.endswith(".monitor") else f"{output}.monitor"
        return await self._firefox_monitor_source()

    async def _list_sinks_raw(self) -> list[dict]:
        if self._pactl is None:
            return []
        try:
            code, stdout, _stderr = await self._run_command(
                [self._pactl, "--format=json", "list", "sinks"], timeout=3
            )
        except AudioEngineError:
            return []
        if code != 0:
            return []
        try:
            data = json.loads(stdout.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return []
        return [s for s in data if isinstance(s, dict)] if isinstance(data, list) else []

    async def _firefox_monitor_source(self) -> str | None:
        if self._pactl is None:
            return None
        code, stdout, _stderr = await self._run_command(
            [self._pactl, "--format=json", "list", "sink-inputs"], timeout=3
        )
        sink_index: int | None = None
        if code == 0:
            try:
                inputs = json.loads(stdout.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                inputs = []
            if isinstance(inputs, list):
                for entry in inputs:
                    if not isinstance(entry, dict):
                        continue
                    properties = entry.get("properties")
                    if not isinstance(properties, dict):
                        continue
                    label = (
                        str(properties.get("application.process.binary", ""))
                        + " "
                        + str(properties.get("application.name", ""))
                    ).casefold()
                    if any(app in label for app in _AUDIO_APPS):
                        value = entry.get("sink")
                        if isinstance(value, int):
                            sink_index = value
                            break

        code, stdout, _stderr = await self._run_command(
            [self._pactl, "--format=json", "list", "sinks"], timeout=3
        )
        if code != 0:
            return None
        try:
            sinks = json.loads(stdout.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(sinks, list):
            return None
        for sink in sinks:
            if not isinstance(sink, dict):
                continue
            if sink_index is not None and sink.get("index") != sink_index:
                continue
            monitor = sink.get("monitor_source")
            if isinstance(monitor, str) and monitor:
                return monitor
        return None

    async def _audio_duration(self, path: Path) -> float | None:
        if self._ffprobe is None:
            return None
        code, stdout, _stderr = await self._run_command(
            [
                self._ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            timeout=15,
        )
        if code != 0:
            return None
        try:
            value = float(stdout.decode("utf-8", errors="replace").strip())
        except ValueError:
            return None
        return value if value > 0 else None

    # ------------------------------------------------------------------
    # Sign-off easter egg: power down the voice with a slowing tape stop
    # ------------------------------------------------------------------

    async def broadcast_signoff(self, text: str) -> None:
        """Duck, play a normal sign-off line, then restore."""
        text = " ".join(text.split())
        if not text:
            return
        async with self._announcement_lock:
            audio_path = await self._render_signoff(text)
            sink_ids = await self.get_firefox_sink_inputs()
            try:
                if sink_ids:
                    self._ducked_sink_ids = set(sink_ids)
                    await self.ramp_firefox_volume(
                        sink_ids,
                        self.settings.normal_volume_percent,
                        self.settings.duck_volume_percent,
                    )
                await self._notify(text, summary="DJ Ruby signs off")
                if self._pw_play is None:
                    raise AudioEngineError("pw-play is not installed")
                LOGGER.info("Broadcasting DJ Ruby sign-off")
                code, _stdout, stderr = await self._run_command(
                    self._play_command(audio_path), timeout=120
                )
                if code != 0:
                    raise AudioEngineError(
                        f"pw-play failed ({code}): {self._error_text(stderr)}"
                    )
            finally:
                if sink_ids:
                    try:
                        await self.ramp_firefox_volume(
                            sink_ids,
                            self.settings.duck_volume_percent,
                            self.settings.normal_volume_percent,
                        )
                    except Exception:
                        LOGGER.exception("Could not restore Firefox volume")
                        self.restore_now_sync()
                self._ducked_sink_ids.clear()

    async def _render_signoff(self, text: str) -> Path:
        # Normal voice, no tape-stop/slowdown/dive — sign-off shouldn't sound
        # scary or possessed. The easter egg is in the phrase, not the DSP.
        # Feature 8: station breaks get beds + stinger when assets exist.
        if find_broadcast_beds():
            return await self.render_broadcast_break(text)
        return await self.synthesize_radio_voice(text)

    def _play_command(self, audio_path: Path) -> list[str]:
        if self._pw_play is None:
            raise AudioEngineError("pw-play is not installed")
        command = [self._pw_play]
        gain = max(0.0, float(self.settings.dj_voice_gain))
        if abs(gain - 1.0) > 1e-3:
            command += ["--volume", f"{gain:.3f}"]
        if self.settings.output_sink.strip():
            command += ["--target", self.settings.output_sink.strip()]
        command.append(str(audio_path))
        return command

    async def mix_two_songs(
        self,
        song_a_path: str | Path,
        song_b_path: str | Path,
        output_path: str | Path,
        *,
        tail_seconds: float = 8.0,
        intro_seconds: float = 8.0,
        level_percent: int = 100,
        lowpass_hz: int = 20000,
        play: bool = True,
    ) -> Path | None:
        """Render a real crossfade mix of two audio files (not just next-track blend).

        Unlike Automix (replay a captured tail over the next song), this mixes
        two chosen songs A + B with ffmpeg acrossfade. Requires readable audio
        files; Apple Music/Spotify DRM streams cannot be used directly.
        """
        if self._ffmpeg is None:
            return None
        a_path = Path(song_a_path).expanduser()
        b_path = Path(song_b_path).expanduser()
        out = Path(output_path).expanduser()
        if not a_path.is_file() or not b_path.is_file():
            LOGGER.warning("mix_two_songs: need two readable audio files")
            return None

        dur_a = await self._audio_duration(a_path)
        tail = max(1.0, tail_seconds)
        if dur_a is not None:
            tail = max(0.5, min(tail, dur_a))
        level = max(0, min(100, level_percent)) / 100.0
        lowpass = max(200, min(20000, lowpass_hz))
        out.parent.mkdir(parents=True, exist_ok=True)

        command = [
            self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(a_path), "-i", str(b_path),
            "-filter_complex",
            (
                "[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"atrim=start={max(0.0, (dur_a or tail) - tail):.3f},asetpts=PTS-STARTPTS,"
                f"lowpass=f={lowpass},volume={level:.3f}[a];"
                "[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"atrim=duration={max(1.0, intro_seconds):.3f},asetpts=PTS-STARTPTS[b];"
                f"[a][b]acrossfade=d={tail:.3f}:c1=tri:c2=tri[out]"
            ),
            "-map", "[out]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out),
        ]
        code, _stdout, stderr = await self._run_command(command, timeout=120)
        if code != 0 or not out.is_file():
            LOGGER.warning("mix_two_songs render failed: %s", self._error_text(stderr))
            return None
        if play and self._pw_play is not None:
            await self._run_command(self._play_command(out), timeout=180)
        return out

    async def play_fx(self, name: str, volume: float = 0.9) -> bool:
        """Render + play a short DJ effect (scratches, rewind, airhorn, drop)."""
        if self._ffmpeg is None or self._pw_play is None:
            return False
        name = name.strip().lower().replace("-", "_")
        out = Path("/tmp/dj_cara_fx.wav")
        out.unlink(missing_ok=True)
        vol = max(0.0, min(1.5, float(volume)))

        samples = {
            # classic vinyl scratch / scrape
            "scratch": "aevalsrc='(0.9*sin(2*PI*(900+520*sin(2*PI*t*23))*t))*(1-abs(sin(2*PI*t*17)))':d=0.55",
            "scratch_burst": "aevalsrc='0.85*(1-exp(-t*30))*sin(2*PI*(1100+760*sin(2*PI*t*41))*t)':d=0.35",
            # rewind / backspin
            "rewind": "aevalsrc='0.75*sin(2*PI*(420+1200*(1-t))*t)*sin(2*PI*t*30)':d=0.45",
            # needle drop + scratch
            "needle_drop": "aevalsrc='0.5*sin(2*PI*(1400+500*t)*t)*exp(-t*12)+0.3*sin(2*PI*320*t)':d=0.5",
            # airhorn
            "airhorn": "sine=frequency=440:duration=0.5",
            # beat drop kick + riser
            "beat_drop": "sine=frequency=90:duration=0.4",
            # clap
            "clap": "anoisesrc=d=0.18:color=white",
        }

        if name in {"airhorn", "clap", "beat_drop", "scratch", "scratch_burst", "rewind", "needle_drop"}:
            source = samples[name]
            if name == "airhorn":
                filter = "volume=0.85,afreqshift=shift=-20"
            elif name == "clap":
                filter = "highpass=f=800,volume=0.9,afade=t=out:st=0.02:d=0.12"
            elif name == "beat_drop":
                filter = "volume=1.0,afade=t=in:st=0:d=0.02,asetrate=48000,aresample=48000"
            else:
                filter = "volume=0.9"
        else:
            # unknown fx: synthesize a scratch anyway
            source = samples["scratch"]
            filter = "volume=0.9"

        # Stereoize + gain.
        command = [
            self._ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", source,
            "-af", f"aformat=sample_rates=48000:channel_layouts=stereo,{filter},volume={vol:.3f}",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out),
        ]
        code, _stdout, stderr = await self._run_command(command, timeout=30)
        if code != 0 or not out.is_file():
            LOGGER.warning("FX %s render failed: %s", name, self._error_text(stderr))
            return False
        try:
            await self._run_command(self._play_command(out), timeout=15)
        except AudioEngineError:
            return False
        return True

    async def _notify(self, text: str, summary: str = "DJ Ruby") -> None:
        """Show a desktop notification with what she is saying."""
        if not self.settings.notifications_enabled:
            return
        notify = shutil.which("notify-send")
        if notify is None:
            return
        command = [notify, "-a", "DJ Ruby", "-t", "8000"]
        icon = self.settings.notification_icon
        if icon.is_file():
            command += ["-i", str(icon)]
        command += [summary, text]
        try:
            await self._run_command(command, timeout=5)
        except (AudioEngineError, OSError):
            LOGGER.debug("Desktop notification failed", exc_info=True)

    async def _set_easyeffects_preset(self, preset: str, phase: str) -> bool:
        executable = shutil.which("easyeffects")
        if executable is None:
            LOGGER.warning("EasyEffects is not installed; skipping %s preset", phase)
            return False
        code, _stdout, stderr = await self._run_command(
            [executable, "-l", preset], timeout=10
        )
        if code != 0:
            LOGGER.warning(
                "EasyEffects %s preset %r failed (%s): %s",
                phase,
                preset,
                code,
                self._error_text(stderr),
            )
            return False
        LOGGER.info("EasyEffects loaded %s preset: %s", phase, preset)
        return True

    async def panic_un_duck(self) -> None:
        """Snap everything back: volume + any transition filter."""
        self.restore_now_sync()
        try:
            sink_ids = await self.get_firefox_sink_inputs()
            for sink_id in sink_ids:
                await self._set_sink_volume(sink_id, self.settings.normal_volume_percent)
        except AudioEngineError:
            pass
        self._ducked_sink_ids.clear()
        if shutil.which("easyeffects") and self.settings.easyeffects_default_preset:
            await self._set_easyeffects_preset(self.settings.easyeffects_default_preset, "default")
        LOGGER.info("Panic un-duck: Firefox restored, filters cleared")

    def restore_now_sync(self) -> None:
        """Best-effort immediate volume restore, safe for a signal handler."""
        sinks = list(self._ducked_sink_ids)
        self._ducked_sink_ids.clear()
        if not sinks or self._pactl is None:
            return
        for sink_id in sinks:
            try:
                subprocess.run(
                    [
                        self._pactl,
                        "set-sink-input-volume",
                        str(sink_id),
                        f"{self.settings.normal_volume_percent}%",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

    async def _run_command(
        self,
        command: list[str],
        *,
        timeout: float,
        stdin_data: bytes | None = None,
    ) -> tuple[int, bytes, bytes]:
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=(
                    asyncio.subprocess.PIPE
                    if stdin_data is not None
                    else asyncio.subprocess.DEVNULL
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise AudioEngineError(f"Command not found: {command[0]}") from exc
        except OSError as exc:
            raise AudioEngineError(f"Could not start {command[0]}: {exc}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(stdin_data), timeout=timeout
            )
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            raise AudioEngineError(
                f"{Path(command[0]).name} timed out after {timeout:g}s"
            ) from exc
        except asyncio.CancelledError:
            process.kill()
            await process.wait()
            raise
        return process.returncode or 0, stdout, stderr

    @staticmethod
    def _error_text(stderr: bytes) -> str:
        text = stderr.decode("utf-8", errors="replace").strip()
        return " ".join(text.split())[:400] or "no error output"
