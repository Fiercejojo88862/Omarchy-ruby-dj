"""DJ Ruby daemon entry point."""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import signal
import sys
import json
import shutil
import sqlite3
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from .audio_engine import AudioEngine, AudioEngineError
from .browser_bridge import BrowserBridge, UpNext
from .config import ConfigError, Settings, load_settings
from .dj_brain import RETURN_LINES, SIGNOFF_LINES, DJBrain
from .mpris_watcher import EventType, MprisEvent, MprisWatcher
from .phrases import PhraseBook
from .song_info import SongInfo, apply_pronunciation, song_info

LOGGER = logging.getLogger("dj_cara")


_MOOD_FX_DENSITY = {
    "overly_happy": 1.0,
    "happy": 0.8,
    "chill": 0.5,
    "sad": 0.3,
    "late_night": 0.35,
}



def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _suggestion_track_key(artist: str, title: str) -> str:
    try:
        from .listening import track_key
        return track_key(artist, title).casefold()
    except Exception:
        a = re.sub(r"\s+", " ", (artist or "").strip().lower())
        t = re.sub(r"\s+", " ", (title or "").strip().lower())
        return f"{a} — {t}".casefold()


def _pick_callback(context: str = "signoff") -> str:
    """One cooldown-cleared callback from Ruby's shared memory.db; marks used."""
    db_path = Path.home() / ".local/share/voice-assistant/memory.db"
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return ""
    try:
        cur = conn.execute("SELECT * FROM callbacks")
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    except sqlite3.Error:
        conn.close()
        return ""
    conn.close()
    now = time.time()
    eligible = [r for r in rows
                if float(r.get("last_used") or 0) + float(r.get("cooldown") or 86400) <= now]
    if not eligible:
        return ""
    eligible.sort(key=lambda r: float(r.get("weight") or 1.0), reverse=True)
    pick = eligible[0]
    blurb = str(pick.get("detail") or pick.get("theme") or "").strip().rstrip(".")
    if not blurb:
        return ""
    frames = ("One last callback — {x}.", "Shout-out to {x}.",
              "Remember when {x}? Good times.", "Inside joke drop: {x}.")
    frame = frames[int(pick.get("uses") or 0) % len(frames)]
    line = frame.format(x=blurb)
    try:
        rw = sqlite3.connect(str(db_path), timeout=3)
        rw.execute("UPDATE callbacks SET last_used=?, uses=uses+1 WHERE id=?",
                   (now, pick.get("id")))
        rw.commit()
        rw.close()
    except sqlite3.Error:
        pass
    return " " + line

class DJOrchestrator:
    """Turn playback events into occasional, well-timed DJ announcements."""

    def __init__(
        self,
        settings: Settings,
        bridge: BrowserBridge,
        brain: DJBrain,
        audio: AudioEngine,
        dry_run: bool,
    ) -> None:
        self.settings = settings
        self.bridge = bridge
        self.brain = brain
        self.audio = audio
        self.dry_run = dry_run
        self.auto_fx = True
        self.auto_tempo_match = True
        self.suggestion_mode = bool(getattr(settings, "suggestion_mode", False))
        self._pending_suggestion: dict | None = None
        self.mood = "happy"          # synced from Ruby affect engine
        self.mood_fx_density: float | None = None
        from .yt_playback import YtPlayback
        self._yt_playback = YtPlayback()
        self._last_on_today: dict = {}
        self._last_export: dict = {}
        self._guess_intro: dict = {}
        self._auto_fx_last = ""
        self._auto_fx_count = 0
        self._tempo_match_last_key = ""
        self.track_count = 0
        self.announcement_due = False
        self.previous_track: tuple[str, str] | None = None
        self.watcher: Any = None
        self.last_taste_at = 0.0
        self.last_track_started_at = 0.0
        self.last_pause_resume_at = 0.0
        self._pause_pending: asyncio.Task[None] | None = None
        self._pause_announced = False
        self._bridge_source = ""
        self.enabled = self._load_enabled()
        self.bridge.enabled = self.enabled
        self.bridge.control_state = self.control_snapshot()
        self._tail_task: asyncio.Task[None] | None = None
        self._tail_path: Path | None = None
        self._tail_meta: tuple[str, str] | None = None
        self._tail_at = 0.0
        self._tail_next: tuple[str, str] | None = None
        self._mix_task: asyncio.Task[None] | None = None
        self.phrases = PhraseBook(
            settings.project_root / "assets" / "phrases.json",
            settings.state_dir / "phrases-used.json",
            fallback={"signoff": SIGNOFF_LINES, "return": RETURN_LINES},
        )

    # ------------------------------------------------------------------
    # Bar toggle
    # ------------------------------------------------------------------

    def _load_enabled(self) -> bool:
        try:
            return self.settings.enabled_flag_path.read_text().strip() != "0"
        except OSError:
            return True

    def _save_enabled(self, enabled: bool) -> None:
        try:
            self.settings.state_dir.mkdir(parents=True, exist_ok=True)
            self.settings.enabled_flag_path.write_text("1" if enabled else "0")
        except OSError:
            LOGGER.warning("Could not persist DJ Ruby's on/off state")

    async def handle_control(self, payload: dict) -> dict:
        """Bar/app control: on/off, live toggles, and one-shot actions."""
        if isinstance(payload, dict):
            enabled = payload.get("enabled")
            if isinstance(enabled, bool):
                await self.set_enabled(enabled)
            action = payload.get("action")
            if isinstance(action, str) and action:
                action_key = action.strip().lower().replace("-", "_")
                if action_key in {"mix_two", "mix"}:
                    await self._mix_two(payload)
                elif action_key in {"remix", "remix_versions", "render_remix"}:
                    from .remix import render_remix_variants
                    source = payload.get("source") or payload.get("audio") or payload.get("audio_a")
                    if not source:
                        raise ValueError("remix needs a local or licensed source audio file")
                    outputs = await render_remix_variants(
                        source, payload.get("output_dir") or None,
                    )
                    self._record_last_line("REMIX", f"Rendered {len(outputs)} remix versions")
                elif action_key in {"am_autofade", "autofade", "am_auto_fade"}:
                    from .am_autofade import render_am_autofade, AmAutofadeOptions
                    raw_sources = payload.get("sources") or payload.get("source_files") or payload.get("audio") or []
                    if isinstance(raw_sources, str):
                        raw_sources = [raw_sources]
                    raw_sources = [str(s) for s in raw_sources if str(s).strip()]
                    if not raw_sources:
                        raise ValueError("AM Autofade needs local/licensed source audio files")
                    output = payload.get("output") or payload.get("output_path")
                    if not output:
                        output_dir = Path(payload.get("output_dir") or (Path.home() / "Music" / "DJ Ruby" / "Autofade"))
                        output = output_dir / "am_autofade.m4a"
                    opts = AmAutofadeOptions(
                        overlap_seconds=float(payload.get("overlap_seconds") or payload.get("overlap") or 5.0),
                        silence_trim=payload.get("silence_trim", True) is not False,
                        tempo_match=payload.get("tempo_match", True) is not False,
                        equal_power=payload.get("equal_power", True) is not False,
                        adaptive_overlap=payload.get("adaptive_overlap", True) is not False,
                        transition_style=str(payload.get("transition_style") or payload.get("transition") or "equal_power"),
                        transitions=_string_list(payload.get("transitions") or payload.get("multiple_transitions") or []),
                        effects=_string_list(payload.get("effects") or payload.get("fx") or payload.get("track_effects") or []),
                        effect_mode=str(payload.get("effect_mode") or payload.get("fx_mode") or "rotate"),
                    )
                    report = await render_am_autofade(raw_sources, output, opts)
                    self._record_last_line("AM AUTOFADE", f"Rendered {report.output}")
                elif action_key in {
                    "fx", "scratch", "disc_scratch", "scratch_burst",
                    "rewind", "backspin", "airhorn", "beat_drop", "clap",
                    "needle_drop", "scrape",
                }:
                    fx = payload.get("name") or payload.get("fx") or (
                        "scratch" if action_key in {"scratch", "disc_scratch", "scrape"}
                        else "rewind" if action_key == "backspin"
                        else action_key
                    )
                    await self.audio.play_fx(str(fx), float(payload.get("volume", 0.9) or 0.9))
                elif action_key in {"play_on_today", "play_mix", "on_today", "play_today"}:
                    self._last_on_today = await self.play_on_today()
                elif action_key in {"export_mix", "export_on_today", "export"}:
                    self._last_export = await self.export_on_today(payload)
                elif action_key in {"refresh_on_today", "rebuild_on_today"}:
                    self._last_on_today = await self.refresh_on_today()
                elif action_key in {"guess_the_intro", "guess_intro", "play_guess_the_intro", "guess"}:
                    await self.guess_the_intro()
                elif action_key in {"guess_answer", "answer_guess", "guess_reply"}:
                    await self.guess_answer(payload)
                elif action_key in {"guess_stop", "stop_guess", "end_guess"}:
                    await self.guess_stop()
                elif action_key in {"guess_status", "guess_streak"}:
                    self._guess_intro_status = await self.guess_status()
                elif action_key in {"dedication", "time_capsule", "future_self", "on_air_dedication"}:
                    await self.dedication(payload)
                elif action_key in {"set_tempo", "set_speed", "set_bpm"}:
                    await self._set_tempo(payload)
                elif action_key in {"match_tempo", "match_bpm", "match_next", "match_next_bpm"}:
                    await self._match_tempo_to_next()
                else:
                    await self.perform_action(action)
            changes = {
                key: payload[key]
                for key in (
                    "automix",
                    "auto_fx",
                    "auto_tempo_match",
                    "taste",
                    "notifications",
                    "announce_every_n_tracks",
                    "vulgarity",
                    "lightness",
                    "roast_intensity",
                    "affection",
                    "suggestion_mode",
                    "outro_seconds",
                    "taste_cooldown_seconds",
                    "automix_tail_seconds",
                    "automix_overlap_seconds",
                    "automix_level_percent",
                    "automix_lowpass_hz",
                    "automix_silence_trim",
                    "duck_volume_percent",
                    "dj_voice_gain",
                    "stinger_mode",
                    "stinger_every_n",
                    "station_name",
                    "user_name",
                    "persona",
                    "time_weather",
                    "mood",
                    "output_sink",
                    "easyeffects_transition_preset",
                )
                if key in payload
            }
            if changes:
                self.apply_controls(changes)
        return self.control_snapshot()

    async def _set_tempo(self, payload: dict) -> None:
        """Adjust the browser song speed, preserving pitch when supported."""
        try:
            rate = float(payload.get("rate") or payload.get("speed") or payload.get("tempo_rate") or 1.0)
        except (TypeError, ValueError):
            rate = 1.0
        if payload.get("bpm") and payload.get("current_bpm"):
            try:
                rate = float(payload["bpm"]) / float(payload["current_bpm"])
            except (TypeError, ValueError, ZeroDivisionError):
                rate = 1.0
        rate = max(0.75, min(1.5, rate))
        preserve_pitch = payload.get("preserve_pitch", payload.get("preserves_pitch", True)) is not False
        sent = await self.bridge.send_to_browser({
            "type": "set_tempo",
            "rate": rate,
            "preserve_pitch": preserve_pitch,
        })
        LOGGER.info("set_tempo rate=%.3f preserve_pitch=%s sent=%d", rate, preserve_pitch, sent)

    def _pick_auto_fx(self, choices: list[str]) -> str:
        pool = [name for name in choices if name != self._auto_fx_last] or list(choices)
        if not pool:
            return ""
        self._auto_fx_count += 1
        name = pool[(self._auto_fx_count - 1) % len(pool)]
        self._auto_fx_last = name
        return name

    async def _play_auto_fx(self, choices: list[str], volume: float = 0.7) -> None:
        if not self.auto_fx or self.dry_run or not choices:
            return
        # Mood shapes FX frequency (never correctness): per-mood density 0..1.
        density = self.mood_fx_density if self.mood_fx_density is not None else _MOOD_FX_DENSITY.get(self.mood, 0.8)
        if density <= 0:
            return
        if density < 1.0:
            import random
            if random.random() >= density:
                return
        name = self._pick_auto_fx(choices)
        if not name:
            return
        try:
            LOGGER.info("Ruby FX: %s", name)
            await self.audio.play_fx(name, volume=volume)
        except Exception as exc:
            LOGGER.warning("Ruby FX %s failed: %s", name, exc)

    @staticmethod
    def _pre_fx_choices(event_type: str) -> list[str]:
        if event_type == "outro":
            return ["rewind", "scratch", "scratch_burst", "needle_drop"]
        if event_type in {"taste", "skip", "pause", "resume"}:
            return ["scratch_burst", "scratch", "rewind", "clap"]
        if event_type == "intro":
            return ["scratch", "rewind", "needle_drop", "scratch_burst", "clap"]
        return ["scratch", "scratch_burst", "rewind"]

    @staticmethod
    def _post_fx_choices(event_type: str) -> list[str]:
        if event_type == "intro":
            return ["clap", "scratch_burst", "beat_drop", "airhorn"]
        if event_type == "outro":
            return ["rewind", "clap", "beat_drop", "scratch_burst"]
        if event_type in {"taste", "skip", "resume"}:
            return ["scratch_burst", "clap", "rewind"]
        if event_type == "pause":
            return ["scratch", "scratch_burst"]
        return []

    async def _match_tempo_to_next(
        self,
        starting_title: str | None = None,
        starting_artist: str | None = None,
    ) -> None:
        """Match current song tempo to the next song's BPM when both are known."""
        current = self.bridge.current_track
        title = starting_title or current[0]
        artist = starting_artist or current[1]
        starting_key = (title.strip().casefold(), artist.strip().casefold())
        try:
            up_next = await self.bridge.get_up_next(title, artist)
        except Exception:
            up_next = None
        next_title = up_next.title if up_next else ""
        next_artist = up_next.artist if up_next else ""
        if not title or not next_title:
            LOGGER.info("match_tempo needs current + next track; got %r/%r", title, next_title)
            return

        async def _bpm(t: str, a: str) -> int | None:
            try:
                info = await song_info(
                    self.brain.url, self.brain.model, t, a, self.settings.bpm_api_url,
                )
                return info.bpm
            except Exception:
                return None

        current_bpm = await _bpm(title, artist)
        next_bpm = await _bpm(next_title, next_artist)
        if not current_bpm or not next_bpm:
            LOGGER.info(
                "match_tempo: BPM unknown current=%s next=%s; no change",
                current_bpm, next_bpm,
            )
            return
        now_playing = self.bridge.current_track
        if starting_key:
            current_key = (now_playing[0].strip().casefold(), now_playing[1].strip().casefold())
            if current_key != starting_key:
                LOGGER.info("match_tempo: track changed during BPM lookup; skipping")
                return
        rate = max(0.85, min(1.2, next_bpm / current_bpm))
        await self._set_tempo({"rate": rate, "preserve_pitch": True})

    async def _mix_two(self, payload: dict) -> None:
        audio_a = payload.get("audio_a") or payload.get("song_a_file") or ""
        audio_b = payload.get("audio_b") or payload.get("song_b_file") or ""
        song_a = payload.get("song_a") or payload.get("title_a") or ""
        song_b = payload.get("song_b") or payload.get("title_b") or ""
        output = payload.get("output") or "/tmp/ruby_mix.wav"
        if not audio_a or not audio_b:
            # Names alone can't render: Apple Music/Spotify audio is DRM; need files.
            LOGGER.warning(
                "mix_two needs audio_a + audio_b files (DRM streams can't be mixed); got songs=%r/%r",
                song_a, song_b,
            )
            return
        result = await self.audio.mix_two_songs(
            audio_a, audio_b, output,
            tail_seconds=float(payload.get("tail_seconds", 8.0) or 8.0),
            intro_seconds=float(payload.get("intro_seconds", 8.0) or 8.0),
            level_percent=int(payload.get("level_percent", 100) or 100),
            lowpass_hz=int(payload.get("lowpass_hz", 20000) or 20000),
        )
        if result is not None:
            self._record_last_line("MIX", f"Mixed {song_a or 'A'} + {song_b or 'B'}")

    async def perform_action(self, action: str) -> None:
        """One-shot Live DJ actions from the app."""
        action = action.strip().lower().replace("-", "_")
        current = self.bridge.current_track
        title = current[0] or "the current track"
        artist = current[1] or ""
        event = MprisEvent(
            event_type=EventType.TRACK_STARTED,
            title=title,
            artist=artist,
            source="app",
        )
        try:
            if action in {"speak", "speak_now"}:
                await self._announce("intro", event, await self.bridge.get_up_next(title, artist))
            elif action in {"roast", "roast_track", "taste"}:
                prev = self.previous_track
                await self._announce(
                    "taste", event, None,
                    previous_title=prev[0] if prev else "",
                    previous_artist=prev[1] if prev else "",
                )
            elif action in {"test_voice", "test"}:
                script = await self.brain.generate(
                    event_type="intro",
                    current_title=title,
                    current_artist=artist,
                    vulgarity=self.settings.vulgarity,
                    lightness=self.settings.lightness,
                    mood=self.mood,
                )
                if not self.dry_run:
                    await self.audio.broadcast_announcement(script)
                    self._record_last_line("TEST", script)
            elif action in {"un_duck", "panic", "panic_un_duck"}:
                await self.audio.panic_un_duck()
                self._cancel_mix()
            elif action in {"dual_dj", "co_host", "cohost", "dual", "guest_dj"}:
                await self.dual_dj_break()
            elif action in {"suggest", "suggestion", "suggest_song", "suggest_blend", "recommend", "suggest_next"}:
                await self.suggest_next()
            elif action in {"reroll_stinger", "skip_stinger"}:
                self.audio.reroll_stinger()
        except Exception:
            LOGGER.exception("App action %s failed", action)

    async def guess_the_intro(self) -> None:
        """Feature 10 — Guess the Intro. Cue 3s; spoken guesses scored."""
        from .guess_intro import pick_track, render_cue
        state_dir = self.settings.state_dir
        db_path = state_dir / "listening.db"
        track = pick_track(db_path)
        if track is None:
            await self.audio.broadcast_announcement(
                "No listening history yet, sir. Play a few tracks first, "
                "then ask me to play Guess the Intro.")
            self._guess_intro = {"active": False}
            return
        title = (track.get("title") or "").strip()
        artist = (track.get("artist") or "").strip()
        source = (track.get("source") or "").strip()
        self._guess_intro = {
            "active": True, "title": title, "artist": artist,
            "source": source, "guess": "", "started": time.time(),
        }
        await self.audio.broadcast_announcement(
            "Guess the Intro! First three seconds. Name the song or artist.")
        rendered = await render_cue(track, Path("/tmp/guess_intro_cue.wav"))
        if rendered is None:
            await self.audio.broadcast_announcement(
                "I can't render that intro right now. Skipping to another. "
                "Say Guess the Intro again.")
            self._guess_intro["active"] = False
            return
        path, cue_source = rendered
        self._guess_intro["cue_source"] = cue_source
        self._sync_control_state()
        await self.audio.broadcast_rendered_announcement(
            "Guess the Intro cue", path, notify=False)

    async def guess_answer(self, payload: dict | None = None) -> None:
        from .guess_intro import check_guess, reaction, record_round
        if not self._guess_intro.get("active"):
            await self.audio.broadcast_announcement(
                "No Guess the Intro round is active. Say Guess the Intro to start.")
            return
        payload = payload or {}
        guess = str(payload.get("guess") or payload.get("answer")
                    or payload.get("text") or "").strip()
        if not guess:
            return
        title = self._guess_intro.get("title", "")
        artist = self._guess_intro.get("artist", "")
        source = self._guess_intro.get("source", "")
        correct = check_guess(title, artist, guess)
        info = record_round(
            self.settings.state_dir / "listening.db",
            title=title, artist=artist, source=source, guess=guess, correct=correct,
        )
        line = reaction(correct, title, artist, guess, info)
        self._guess_intro = {**self._guess_intro, "active": False,
                             "last_correct": correct, "streak": info}
        self._record_last_line("GUESS", line)
        self._sync_control_state()
        await self.audio.broadcast_announcement(line)

    async def guess_stop(self) -> None:
        self._guess_intro = {**self._guess_intro, "active": False}
        self._sync_control_state()
        await self.audio.broadcast_announcement("Guess the Intro off.")

    async def guess_status(self) -> dict:
        from .guess_intro import streak
        st = streak(self.settings.state_dir / "listening.db")
        return {"active": bool(self._guess_intro.get("active")), **st}

    async def suggest_next(self) -> None:
        """Suggest a blendable song; check what actually plays next."""
        from .suggestion import suggest_companion, history_blend, suggestion_intro

        current = self.bridge.current_track or ("", "")
        title = (current[0] or "").strip()
        artist = (current[1] or "").strip()
        if not title:
            await self.audio.broadcast_announcement(
                "Nothing is playing, so I can't match it."
            )
            return

        info = await suggest_companion(
            self.brain, title, artist, user_name=self.settings.user_name
        )
        if info is None:
            info = history_blend(
                self.settings.state_dir / "listening.db", title, artist
            )
        if not info:
            await self.audio.broadcast_announcement(
                "I don't have a confident match right now; ask me again in a moment."
            )
            return

        suggested_title = (info.get("title") or "").strip()
        suggested_artist = (info.get("artist") or "").strip()
        reason = (info.get("reason") or "").strip()
        if not suggested_title:
            return

        intro = suggestion_intro(suggested_title, suggested_artist, reason)
        self._pending_suggestion = {
            "title": suggested_title,
            "artist": suggested_artist,
            "reason": reason,
            "base_title": title,
            "base_artist": artist,
            "base_key": _suggestion_track_key(artist, title),
            "created": time.monotonic(),
        }
        self._record_last_line("SUGGESTION", intro)
        try:
            from .song_info import apply_pronunciation
            spoken = apply_pronunciation(
                intro, title, artist, suggested_title, suggested_artist
            )
        except Exception:
            spoken = intro
        await self.audio.broadcast_announcement(spoken, display_text=intro)

    def _pop_pending_suggestion(self, event: MprisEvent) -> dict | None:
        pending = self._pending_suggestion
        if not pending:
            return None
        incoming_key = _suggestion_track_key(
            (event.artist or "").strip(), (event.title or "").strip()
        )
        base_key = pending.get("base_key", "")
        if base_key and incoming_key == base_key:
            return None  # same track re-firing; don't consume
        # Stale suggestions expire after 15 minutes.
        if time.monotonic() - float(pending.get("created", 0.0)) > 900:
            self._pending_suggestion = None
            return None
        self._pending_suggestion = None
        return pending

    async def _suggestion_verdict(
        self, event: MprisEvent, pending: dict
    ) -> None:
        from .song_info import apply_pronunciation
        from .suggestion import song_match, verdict_line

        suggested_title = (pending.get("title") or "").strip()
        suggested_artist = (pending.get("artist") or "").strip()
        if not suggested_title:
            return
        incoming_title = (event.title or "").strip()
        incoming_artist = (event.artist or "").strip()
        matched = song_match(
            incoming_title, incoming_artist, suggested_title, suggested_artist
        )
        self._suggestion_pick = int(getattr(self, "_suggestion_pick", 0)) + 1
        line = verdict_line(
            matched=matched,
            suggested_title=suggested_title,
            suggested_artist=suggested_artist,
            roast_intensity=self.settings.roast_intensity,
            pick=self._suggestion_pick - 1,
        )
        self._record_last_line(
            "SUGGESTION_OK" if matched else "SUGGESTION_MISS", line
        )
        spoken = apply_pronunciation(
            line,
            suggested_title, suggested_artist, incoming_title, incoming_artist,
        )
        await self.audio.broadcast_announcement(spoken, display_text=line)

    async def dedication(self, payload: dict | None = None) -> None:
        """Feature 17 — scheduled future-self on-air dedication."""
        payload = payload or {}
        message = str(payload.get("message") or payload.get("body") or payload.get("text")
                      or "").strip()
        if not message:
            return
        message = " ".join(message.split())[:800]
        title = str(payload.get("title") or "Time Capsule").strip()[:80]
        source = str(payload.get("source") or "").strip()
        user = self.settings.user_name or "you"
        source_prefix = "Time-capsule reminder." if source == "time_capsule" else "On-air dedication."
        line = (
            f"Silver Star Radio {source_prefix} "
            f"A note for {user}: {message}"
        )
        self._record_last_line("DEDICATION", line)
        await self.audio.broadcast_announcement(line)

    async def dual_dj_break(self, payload: dict | None = None) -> None:
        """Feature 9 — occasional named-guest break (DJ Ruby + guest voice)."""
        from .dual_dj import last_guest_name, render_dual_break
        payload = payload or {}
        current = self.bridge.current_track
        title = current[0] or ""
        artist = current[1] or ""
        prev = self.previous_track or ("", "")
        up_next_title, up_next_artist = "", ""
        try:
            up_next = await self.bridge.get_up_next(title, artist)
            if up_next:
                up_next_title, up_next_artist = up_next.title, up_next.artist
        except Exception:
            pass
        n = int(getattr(self, "_dual_dj_count", 0) or 0)
        self._dual_dj_count = n + 1
        topic = str(
            payload.get("topic")
            or payload.get("context_track")
            or title
            or "whatever naturally comes up"
        )
        context_bits = [
            f"Current track: {title} — {artist}" if title else "No current track",
            f"Previous track: {prev[0]} — {prev[1]}" if prev[0] else "",
            f"Next track: {up_next_title} — {up_next_artist}" if up_next_title else "",
        ]
        out = await render_dual_break(
            self.audio, topic,
            context="\n".join(b for b in context_bits if b),
            user_name=self.settings.user_name,
        )
        guest_name = last_guest_name()
        spoken = f"Named-guest break: {guest_name}."
        self._record_last_line("DUAL", spoken + " " + topic)

        async def playerctl(*args: str) -> str:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "playerctl", *args,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3)
                return stdout.decode().strip() if proc.returncode == 0 else ""
            except Exception:
                return ""

        paused_by_us = False
        try:
            import wave
            with wave.open(str(out), "rb") as rendered:
                duration = rendered.getnframes() / float(rendered.getframerate())
        except Exception:
            duration = 0.0

        # Long guest breaks need breathing room; short breaks retain music ducking.
        if duration > 30.0 and (await playerctl("status")).lower() == "playing":
            await playerctl("pause")
            # playerctl pause returns empty output on success; verify state.
            paused_by_us = (await playerctl("status")).lower() == "paused"
        try:
            await self.audio.broadcast_rendered_announcement(
                f"DJ Ruby + {guest_name} — {topic}", out)
        finally:
            if paused_by_us:
                await playerctl("play")

    async def peek_on_today(self) -> dict:
        from .on_today import get_or_build, serialize
        state_dir = self.settings.state_dir
        mix = get_or_build(db_path=state_dir / "listening.db", state_dir=state_dir,
                           mood=getattr(self, "mood", ""), rebuild=False)
        out = serialize(mix)
        out["display_rows"] = [t.display() for t in mix.tracks]
        return out

    async def play_on_today(self) -> dict:
        """Play today's curated mix: Apple Music queue + YouTube streams."""
        from .on_today import APPLE, YOUTUBE, get_or_build, serialize
        from .yt_playback import YtTrack
        state_dir = self.settings.state_dir
        db_path = state_dir / "listening.db"
        mix = get_or_build(db_path=db_path, state_dir=state_dir,
                           mood=getattr(self, "mood", ""), rebuild=False)
        tracks = []
        for t in mix.tracks:
            tracks.append({
                "title": t.title, "artist": t.artist, "source": t.source,
                "query": t.query, "origin": t.origin, "score": t.score,
                "track_key": t.track_key,
            })
        apple_tracks = [t for t in tracks if (t["source"] or "").lower() in
                        (APPLE, "apple", "apple_music", "musickit")]
        apple_tracks = [t for t in apple_tracks if t.get("title") or t.get("query")]
        youtube_tracks = []
        for t in tracks:
            if (t["source"] or "").lower() != YOUTUBE:
                continue
            youtube_tracks.append(YtTrack(
                title=t.get("title", ""), artist=t.get("artist", ""),
                query=t.get("query", "")))
        # Apple Music via Firefox MusicKit bridge
        apple_payload_tracks = [
            {"title": t.get("title", ""), "artist": t.get("artist", ""),
             "query": t.get("query", ""), "origin": t.get("origin", "")}
            for t in apple_tracks
        ]
        sent = await self.bridge.send_to_browser({
            "type": "play_mix",
            "tracks": apple_payload_tracks,
            "apple_tracks": apple_payload_tracks,
            "station": self.settings.station_name,
            "mix_day": mix.day,
        })
        # YouTube picks streamed through yt-dlp + mpv
        yt_ok = await self._yt_playback.play(
            youtube_tracks,
            automix=bool(self.settings.automix_enabled),
            crossfade=float(self.settings.automix_overlap_seconds or 5.0),
        ) if youtube_tracks else True
        # Requirement: DJ voice ducking + Automix active for mix playback.
        self.apply_controls({"automix": True})
        mix_json = serialize(mix)
        mix_json["apple_track_count"] = len(apple_payload_tracks)
        mix_json["youtube_track_count"] = len(youtube_tracks)
        mix_json["apple_bridge_clients"] = sent
        mix_json["youtube_ok"] = yt_ok
        mix_json["mixed_source"] = bool(apple_payload_tracks and youtube_tracks)
        return mix_json

    async def export_on_today(self, payload: dict | None = None) -> dict:
        """Render offline gapless or numbered ID3-tagged mix for car/iPod."""
        from .offline_mix import export_mix
        opts = payload or {}
        mode = str(opts.get("mode") or "gapless")
        fmt = str(opts.get("format") or opts.get("fmt") or "m4a").lower()
        if fmt not in {"m4a", "mp3"}:
            fmt = "m4a"
        output = opts.get("output") or None
        result = await export_mix(
            orchestrator=self, mode=mode, fmt=fmt,
            output_path=Path(output) if output else None,
        )
        return result

    async def refresh_on_today(self) -> dict:
        from .on_today import get_or_build, serialize
        state_dir = self.settings.state_dir
        mix = get_or_build(db_path=state_dir / "listening.db", state_dir=state_dir,
                           mood=getattr(self, "mood", ""), rebuild=True)
        return serialize(mix)

    def _record_last_line(self, trigger: str, script: str) -> None:
        self.bridge.last_trigger = trigger
        self.bridge.last_line = script
        self._sync_control_state()

    def _phrase(self, name: str) -> str:
        line = self.phrases.pick(name)
        # Personalize station + user name in the phrase book.
        line = line.replace("Silver Star Radio", self.settings.station_name)
        if self.settings.user_name:
            line = line.replace("{name}", self.settings.user_name)
        return line

    _PERSIST_KEYS = (
        "automix", "auto_fx", "auto_tempo_match", "taste", "notifications", "announce_every_n_tracks",
        "vulgarity", "lightness", "roast_intensity", "affection",
        "suggestion_mode", "outro_seconds", "taste_cooldown_seconds",
        "automix_tail_seconds", "automix_overlap_seconds", "automix_level_percent",
        "automix_lowpass_hz", "duck_volume_percent", "dj_voice_gain",
        "automix_silence_trim",
        "stinger_mode", "stinger_every_n", "station_name", "user_name",
        "persona", "time_weather", "output_sink", "easyeffects_transition_preset",
        "mood",
    )

    def _persist_controls(self) -> None:
        snap = self.control_snapshot()
        data = {k: snap[k] for k in self._PERSIST_KEYS if k in snap}
        try:
            self.settings.state_dir.mkdir(parents=True, exist_ok=True)
            path = self.settings.state_dir / "controls.json"
            path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError:
            LOGGER.warning("Could not persist controls.json")

    def _load_persisted_controls(self) -> None:
        try:
            path = self.settings.state_dir / "controls.json"
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict):
            self.apply_controls(data)

    def apply_controls(self, changes: dict) -> None:
        settings = self.settings
        notifications = self.audio.settings.notifications_enabled

        if "mood" in changes and isinstance(changes["mood"], str):
            mood = changes["mood"].strip().lower()
            if mood in _MOOD_FX_DENSITY:
                self.mood = mood
                self._sync_control_state()

        if "automix" in changes and isinstance(changes["automix"], bool):
            settings = replace(settings, automix_enabled=changes["automix"])
        if "auto_fx" in changes and isinstance(changes["auto_fx"], bool):
            self.auto_fx = changes["auto_fx"]
        if "auto_tempo_match" in changes and isinstance(changes["auto_tempo_match"], bool):
            self.auto_tempo_match = changes["auto_tempo_match"]
        if "taste" in changes and isinstance(changes["taste"], bool):
            settings = replace(settings, taste_judgments=changes["taste"])
        if "time_weather" in changes and isinstance(changes["time_weather"], bool):
            settings = replace(settings, time_weather=changes["time_weather"])
        if "notifications" in changes and isinstance(changes["notifications"], bool):
            notifications = changes["notifications"]
            settings = replace(settings, notifications_enabled=notifications)
        if "announce_every_n_tracks" in changes:
            try:
                every = int(changes["announce_every_n_tracks"])
            except (TypeError, ValueError):
                every = settings.announce_every_n_tracks
            if every >= 1:
                settings = replace(settings, announce_every_n_tracks=every)

        for key in ("vulgarity", "lightness", "roast_intensity"):
            if key in changes:
                try:
                    val = max(0, min(100, int(changes[key])))
                except (TypeError, ValueError):
                    continue
                settings = replace(settings, **{key: val})

        if "affection" in changes and isinstance(changes["affection"], str):
            level = changes["affection"].strip().lower()
            if level in {"none", "friendly", "warm", "loving"}:
                settings = replace(settings, affection=level)
        if "automix_silence_trim" in changes and isinstance(changes["automix_silence_trim"], bool):
            settings = replace(settings, automix_silence_trim=changes["automix_silence_trim"])
        if "suggestion_mode" in changes and isinstance(changes["suggestion_mode"], bool):
            self.suggestion_mode = changes["suggestion_mode"]

        for skey in ("stinger_mode", "station_name", "user_name", "persona", "output_sink", "easyeffects_transition_preset"):
            if skey in changes and isinstance(changes[skey], str):
                settings = replace(settings, **{skey: changes[skey]})
        if "dj_voice_gain" in changes:
            try:
                settings = replace(settings, dj_voice_gain=max(0.0, float(changes["dj_voice_gain"])))
            except (TypeError, ValueError):
                pass
        if "stinger_every_n" in changes:
            try:
                settings = replace(settings, stinger_every_n=max(1, int(changes["stinger_every_n"])))
            except (TypeError, ValueError):
                pass

        numeric = {
            "outro_seconds": ("outro_trigger_seconds", 0.0, 60.0),
            "taste_cooldown_seconds": ("taste_cooldown_seconds", 0.0, 3600.0),
            "automix_tail_seconds": ("automix_tail_seconds", 1.0, 30.0),
            "automix_overlap_seconds": ("automix_overlap_seconds", 0.5, 30.0),
            "automix_level_percent": ("automix_level_percent", 0, 100),
            "automix_lowpass_hz": ("automix_lowpass_hz", 200, 20000),
            "duck_volume_percent": ("duck_volume_percent", 0, 100),
        }
        for key, (field, lo, hi) in numeric.items():
            if key in changes:
                try:
                    val = float(changes[key])
                except (TypeError, ValueError):
                    continue
                val = max(lo, min(hi, val))
                if field in {"automix_level_percent", "duck_volume_percent", "automix_lowpass_hz"}:
                    val = int(round(val))
                settings = replace(settings, **{field: val})

        self.settings = settings
        # The audio engine holds its own copy of the immutable Settings.
        self.audio.settings = replace(settings, notifications_enabled=notifications)
        # Keep the watcher in sync with a changed outro window.
        if self.watcher is not None:
            self.watcher.outro_trigger_seconds = settings.outro_trigger_seconds

        LOGGER.info("Applied control changes: %s", changes)
        self._sync_control_state()
        self._persist_controls()

    def _sync_control_state(self) -> None:
        self.bridge.control_state = self.control_snapshot()

    def control_snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "automix": self.settings.automix_enabled,
            "auto_fx": self.auto_fx,
            "mood": self.mood,
            "on_today": self._last_on_today,
            "export": self._last_export,
            "guess_intro": {
                "active": bool(self._guess_intro.get("active")),
                "last_correct": self._guess_intro.get("last_correct"),
                "streak": self._guess_intro.get("streak", {}),
                "cue_source": self._guess_intro.get("cue_source", ""),
            },
            "auto_tempo_match": self.auto_tempo_match,
            "taste": self.settings.taste_judgments,
            "notifications": self.audio.settings.notifications_enabled,
            "announce_every_n_tracks": self.settings.announce_every_n_tracks,
            "vulgarity": self.settings.vulgarity,
            "lightness": self.settings.lightness,
            "roast_intensity": self.settings.roast_intensity,
            "affection": self.settings.affection,
            "suggestion_mode": self.suggestion_mode,
            "outro_seconds": self.settings.outro_trigger_seconds,
            "taste_cooldown_seconds": self.settings.taste_cooldown_seconds,
            "automix_tail_seconds": self.settings.automix_tail_seconds,
            "automix_overlap_seconds": self.settings.automix_overlap_seconds,
            "automix_level_percent": self.settings.automix_level_percent,
            "automix_lowpass_hz": self.settings.automix_lowpass_hz,
            "automix_silence_trim": self.settings.automix_silence_trim,
            "duck_volume_percent": self.settings.duck_volume_percent,
            "dj_voice_gain": self.settings.dj_voice_gain,
            "stinger_mode": self.settings.stinger_mode,
            "stinger_every_n": self.settings.stinger_every_n,
            "station_name": self.settings.station_name,
            "user_name": self.settings.user_name,
            "persona": self.settings.persona,
            "time_weather": self.settings.time_weather,
            "output_sink": self.settings.output_sink,
            "easyeffects_transition_preset": self.settings.easyeffects_transition_preset,
            "station_name": self.settings.station_name,
            "last_line": self.bridge.last_line,
            "last_trigger": self.bridge.last_trigger,
            "network_connected": network_connected(),
            "bridge_source": self._bridge_source,
            "brain_mode": self.brain.last_mode,
        }

    async def _maybe_first_run_intro(self) -> bool:
        """Speak the full first-run introduction once, then never again."""
        if self.dry_run or not self.enabled:
            return False
        try:
            from . import first_run
        except Exception:
            LOGGER.exception("First-run intro module unavailable")
            return False
        state_dir = self.settings.state_dir
        if not first_run.should_introduce(state_dir):
            return False
        text = first_run.intro_text(
            station_name=self.settings.station_name,
            announce_every=self.settings.announce_every_n_tracks,
            outro_seconds=self.settings.outro_trigger_seconds,
            model=self.settings.ollama_model,
        )
        await self.audio.broadcast_announcement(text)
        first_run.mark_done(state_dir)
        LOGGER.info("DJ Ruby played the first-run introduction")
        return True

    async def set_enabled(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        if enabled == self.enabled:
            self.bridge.enabled = enabled
            return self.enabled

        self.enabled = enabled
        self.bridge.enabled = enabled
        self._sync_control_state()
        self._save_enabled(enabled)

        if enabled:
            LOGGER.info("DJ Ruby switched ON from the bar")
            self.previous_track = None
            self.last_taste_at = time.monotonic()
            if not self.dry_run:
                try:
                    if not await self._maybe_first_run_intro():
                        await self.audio.broadcast_announcement(
                            self._phrase("return") + _pick_callback("return")
                        )
                except Exception:
                    LOGGER.exception("Could not play DJ Ruby's return line")
        else:
            LOGGER.info("DJ Ruby switched OFF from the bar")
            self._cancel_tail()
            self._cancel_mix()
            self._cancel_pause_pending()
            self.announcement_due = False
            self.previous_track = None
            if not self.dry_run:
                try:
                    await self.audio.broadcast_signoff(
                        self._phrase("signoff") + _pick_callback("signoff")
                    )
                except Exception:
                    LOGGER.exception("Could not play DJ Ruby's sign-off")
                finally:
                    self.audio.restore_now_sync()
        return self.enabled

    # ------------------------------------------------------------------
    # Automix tail bookkeeping
    # ------------------------------------------------------------------

    async def _maybe_schedule_tail(self, event: MprisEvent) -> None:
        # Queue-end guard: don't cut the final song if there's no next track.
        up_next = await self.bridge.get_up_next(event.title, event.artist)
        if up_next is None:
            LOGGER.info("Automix: skipping; no upcoming track (queue end)")
            return
        self._schedule_tail(event)
        self._tail_next = (up_next.title.strip().casefold(), up_next.artist.strip().casefold())
        LOGGER.info(
            "Automix: tail capture queued (%.1fs remaining)",
            event.remaining or 0.0,
        )

    def _schedule_tail(self, event: MprisEvent) -> None:
        self._cancel_tail()
        remaining = event.remaining or 0.0
        tail = min(self.settings.automix_tail_seconds, max(1.0, remaining))
        delay = max(0.0, remaining - tail)
        self._tail_task = asyncio.create_task(
            self._capture_tail_later(delay, tail, event.title, event.artist),
            name="automix-capture",
        )

    async def _capture_tail_later(
        self, delay: float, tail: float, title: str, artist: str
    ) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            path = await self.audio.capture_firefox_tail(tail)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("Automix: tail capture failed")
            return
        if path is None:
            return
        self._tail_path = path
        self._tail_meta = (title.casefold(), artist.casefold())
        self._tail_at = time.monotonic()

    def _cancel_tail(self) -> None:
        task = self._tail_task
        self._tail_task = None
        if task is not None and not task.done():
            task.cancel()
        self._tail_path = None
        self._tail_meta = None
        self._tail_next = None

    def _cancel_mix(self) -> None:
        task = self._mix_task
        self._mix_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _take_tail(self, event: MprisEvent) -> Path | None:
        task = self._tail_task
        if task is not None and not task.done():
            # The capture usually ends exactly at the track boundary; give it
            # a moment to flush instead of losing the mix to scheduling jitter.
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
            except TimeoutError:
                task.cancel()
            except asyncio.CancelledError:
                pass
            except Exception:
                LOGGER.exception("Automix: tail task failed")
        self._tail_task = None

        path = self._tail_path
        meta = self._tail_meta
        captured_at = self._tail_at
        expected = self._tail_next
        self._tail_next = None
        self._tail_path = None
        self._tail_meta = None
        if path is None or meta is None:
            return None
        if time.monotonic() - captured_at > 30:
            return None
        previous = self.previous_track
        if previous is None:
            return None
        if previous[0].casefold() != meta[0] or previous[1].casefold() != meta[1]:
            return None
        if expected is None or expected[0] != event.title.strip().casefold():
            return None
        if expected[1] and expected[1] != event.artist.strip().casefold():
            return None
        return path

    def _start_mix(self, path: Path) -> None:
        self._cancel_mix()
        self._mix_task = asyncio.create_task(
            self._broadcast_mix(path), name="automix-blend"
        )

    async def _broadcast_mix(self, path: Path) -> None:
        try:
            await self.audio.broadcast_mix_tail(
                path,
                level_percent=self.settings.automix_level_percent,
                lowpass_hz=self.settings.automix_lowpass_hz,
                overlap_seconds=self.settings.automix_overlap_seconds,
                silence_trim=self.settings.automix_silence_trim,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("Automix: blend failed")

    async def aclose(self) -> None:
        self._cancel_tail()
        self._cancel_mix()
        try:
            await self._yt_playback.stop()
        except Exception:
            pass

    async def run(self, events: asyncio.Queue[MprisEvent]) -> None:
        while True:
            event = await events.get()
            try:
                await self._handle_event(event)
            finally:
                events.task_done()

    async def _handle_event(self, event: MprisEvent) -> None:
        self._log_event(event)

        if not self.enabled:
            return

        if event.event_type is EventType.TRACK_STARTED:
            self._cancel_mix()
            self.bridge.current_track = (event.title, event.artist)
            self._bridge_source = event.source or ""

            suggestion_pending = self._pop_pending_suggestion(event)
            if suggestion_pending:
                try:
                    await self._suggestion_verdict(event, suggestion_pending)
                except Exception:
                    LOGGER.exception("Suggestion verdict failed")

            track_key = (event.title.strip().casefold(), event.artist.strip().casefold())
            if self.auto_fx and not self.announcement_due and self.previous_track != (event.title, event.artist):
                await self._play_auto_fx(["rewind", "needle_drop", "scratch"], volume=0.55)
            if self.auto_tempo_match:
                tempo_key = f"{track_key[0]}|{track_key[1]}"
                if tempo_key and tempo_key != self._tempo_match_last_key:
                    self._tempo_match_last_key = tempo_key
                    try:
                        await self._match_tempo_to_next(
                            starting_title=event.title,
                            starting_artist=event.artist,
                        )
                    except Exception:
                        LOGGER.exception("Automatic tempo match failed")
            blend = await self._take_tail(event)
            if self.announcement_due:
                blend = None  # the spoken intro is the transition
                up_next = await self.bridge.get_up_next(event.title, event.artist)
                LOGGER.info(
                    "No outro announcement caught; using start-of-track intro"
                )
                await self._announce("intro", event, up_next)
                self.announcement_due = False
                await self.bridge.clear()
            elif blend is None:
                now = time.monotonic()
                quick_skip = (
                    self.settings.taste_judgments
                    and self.previous_track is not None
                    and self.previous_track[0].casefold() != event.title.casefold()
                    and now - self.last_track_started_at <= 12.0
                    and self.last_track_started_at > 0
                )
                if quick_skip:
                    await self._announce(
                        "skip", event, None,
                        previous_title=self.previous_track[0],
                        previous_artist=self.previous_track[1],
                    )
                else:
                    await self._maybe_judge_taste(event)
                self.last_track_started_at = now

            if blend is not None:
                LOGGER.info(
                    "Automix: blending the previous tail into %s — %s",
                    event.title or "Unknown title",
                    event.artist or "Unknown artist",
                )
                self._start_mix(blend)

            self.track_count += 1
            if self.track_count % self.settings.announce_every_n_tracks == 0:
                self.announcement_due = True
                LOGGER.info(
                    "Announcement due after track %d; waiting for the outro",
                    self.track_count,
                )
            if (
                self.suggestion_mode
                and not suggestion_pending
                and self._pending_suggestion is None
                and (event.title or "").strip()
            ):
                try:
                    await self.suggest_next()
                except Exception:
                    LOGGER.exception("Automatic suggestion failed")
            self.previous_track = (event.title, event.artist)

        elif event.event_type is EventType.TRACK_OUTRO:
            if (
                self.settings.automix_enabled
                and not self.announcement_due
                and event.remaining
                and event.remaining > 0
            ):
                await self._maybe_schedule_tail(event)
            if not self.announcement_due:
                return
            up_next = await self.bridge.get_up_next(event.title, event.artist)
            if up_next is None:
                LOGGER.info(
                    "Outro reached with no up-next metadata; deferring to next track"
                )
                return
            await self._announce("outro", event, up_next)
            self.announcement_due = False
            await self.bridge.clear()

        elif event.event_type is EventType.PLAYBACK_PAUSED:
            await self._handle_pause_debounced(event)

        elif event.event_type is EventType.PLAYBACK_RESUMED:
            await self._handle_resume(event)

    async def _handle_pause_debounced(self, event: MprisEvent) -> None:
        """Only react to a real pause; ignore one-poll flapping."""
        self._cancel_pause_pending()
        self._pause_pending = asyncio.create_task(self._pause_after_delay(event))

    async def _pause_after_delay(self, event: MprisEvent) -> None:
        delay = max(0.0, self.settings.pause_resume_debounce_seconds)
        try:
            if delay:
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise
        # A quick resume cancels this task; reaching here means paused.
        if not self._pause_resume_cooldown_ok():
            return
        # Ignore track-boundary paused flaps shortly after a track start.
        if time.monotonic() - self.last_track_started_at < 4.0:
            return
        # Re-check currently reported state; don't react to a stale pause.
        try:
            telemetry = await self.bridge.get_playback_state()
        except Exception:
            telemetry = None
        if telemetry is not None and telemetry.is_playing is True:
            return
        self._pause_announced = True
        await self._announce("pause", event, None)

    async def _handle_resume(self, event: MprisEvent) -> None:
        was_pending = self._pause_pending is not None and not self._pause_pending.done()
        self._cancel_pause_pending()
        # Spurious pause→resume flaps don't speak at all.
        if not (self._pause_announced or was_pending):
            return
        if was_pending and not self._pause_announced:
            return
        self._pause_announced = False
        if self._pause_resume_cooldown_ok():
            await self._announce("resume", event, None)
            self._cancel_tail()  # no outro blend after a pause/resume break

    def _cancel_pause_pending(self) -> None:
        task = self._pause_pending
        self._pause_pending = None
        if task is not None and not task.done():
            task.cancel()

    def _pause_resume_cooldown_ok(self) -> bool:
        now = time.monotonic()
        if now - self.last_pause_resume_at < 4.0:
            return False
        self.last_pause_resume_at = now
        return True

    async def _maybe_judge_taste(self, event: MprisEvent) -> None:
        if not self.settings.taste_judgments:
            return
        previous = self.previous_track
        if previous is None or not previous[0]:
            return
        if (
            previous[0].casefold() == event.title.casefold()
            and previous[1].casefold() == event.artist.casefold()
        ):
            return
        now = time.monotonic()
        if now - self.last_taste_at < self.settings.taste_cooldown_seconds:
            LOGGER.info("Taste judgment skipped; cooldown active")
            return
        self.last_taste_at = now
        LOGGER.info(
            "Judging taste: %s — %s to %s — %s",
            previous[0] or "Unknown title",
            previous[1] or "Unknown artist",
            event.title or "Unknown title",
            event.artist or "Unknown artist",
        )
        await self._announce(
            "taste",
            event,
            None,
            previous_title=previous[0],
            previous_artist=previous[1],
        )

    async def _announce(
        self,
        event_type: str,
        event: MprisEvent,
        up_next: UpNext | None,
        previous_title: str = "",
        previous_artist: str = "",
    ) -> None:
        next_title = up_next.title if up_next else ""
        next_artist = up_next.artist if up_next else ""

        # Feature 7 — Vocal-Aware DJ Cue Detection: shift voiceover window.
        try:
            from .vocal_windows import vocal_aware_intro_delay, vocal_aware_outro_adjust
            if event_type == "intro":
                sample = os.environ.get("VOCAL_AWARE_SAMPLE", "1") != "0"
                delay = await vocal_aware_intro_delay(
                    position=event.position, duration=event.length, sample=sample)
                if delay > 0:
                    LOGGER.info("Vocal-aware intro shift +%.2fs", delay)
                    await asyncio.sleep(min(delay, 4.0))
            elif event_type == "outro":
                pad = await vocal_aware_outro_adjust(event.remaining)
                if pad > 0:
                    await asyncio.sleep(min(pad, 1.0))
        except Exception:
            LOGGER.debug("vocal-aware window check failed", exc_info=True)

        # Feature 9 — occasional dual-DJ co-host station breaks.
        if event_type == "intro":
            self._dual_dj_intro_count = int(getattr(self, "_dual_dj_intro_count", 0) or 0) + 1
            if self._dual_dj_intro_count % 6 == 0:
                try:
                    await self.dual_dj_break({
                        "context_track": event.title,
                        "context_artist": event.artist,
                        "next_title": next_title,
                        "next_artist": next_artist,
                    })
                    return
                except Exception:
                    LOGGER.exception("Dual-DJ break failed; falling back to solo intro")

        try:
            info = await song_info(
                self.brain.url,
                self.brain.model,
                event.title,
                event.artist,
                self.settings.bpm_api_url,
            )
            script = await self.brain.generate(
                event_type=event_type,
                current_title=event.title,
                current_artist=event.artist,
                next_title=next_title,
                next_artist=next_artist,
                previous_title=previous_title,
                previous_artist=previous_artist,
                vulgarity=self.settings.vulgarity,
                lightness=self.settings.lightness,
                roast_intensity=self.settings.roast_intensity,
                affection=self.settings.affection,
                mood=self.mood,
                station_name=self.settings.station_name,
                weather="",
                time_weather=self.settings.time_weather,
                allow_ollama=True,
                user_name=self.settings.user_name,
                fact=info.fact,
                bpm=info.bpm,
            )
        except Exception:
            LOGGER.exception("DJ brain failed unexpectedly")
            return

        if self.dry_run:
            LOGGER.info("[DRY RUN] %s script: %s", event_type, script)
            return

        # Freshness: don't speak a stale line if the song already changed,
        # and don't let a backlog delay a new track.
        if event_type in {"intro", "taste", "skip", "pause", "resume", "outro"}:
            current = self.bridge.current_track
            scheduled = (event.title.strip().casefold(), event.artist.strip().casefold())
            actual = (
                (current[0] or "").strip().casefold(),
                (current[1] or "").strip().casefold(),
            )
            if scheduled[0] and actual[0] and scheduled != actual:
                LOGGER.info(
                    "Dropping stale %s; track already changed to %s — %s",
                    event_type, current[0], current[1],
                )
                return

        LOGGER.info("DJ Ruby says (%s): %s", event_type, script)
        self._record_last_line(event_type.upper(), script)
        try:
            await self._play_auto_fx(self._pre_fx_choices(event_type), volume=0.68)
            await self.audio.broadcast_announcement(
                apply_pronunciation(
                    script, event.title, event.artist, next_title, next_artist,
                ),
                use_transition_fx=(event_type == "outro"),
                display_text=script,
            )
            await self._play_auto_fx(self._post_fx_choices(event_type), volume=0.72)
        except AudioEngineError as exc:
            LOGGER.error("Announcement failed: %s", exc)
        except Exception:
            LOGGER.exception("Announcement failed unexpectedly")

    @staticmethod
    def _log_event(event: MprisEvent) -> None:
        if event.event_type is EventType.TRACK_STARTED:
            LOGGER.info(
                "TRACK_STARTED [%s]: %s — %s%s",
                event.source,
                event.title or "Unknown title",
                event.artist or "Unknown artist",
                f" [{event.album}]" if event.album else "",
            )
        elif event.event_type is EventType.TRACK_OUTRO:
            LOGGER.info(
                "TRACK_OUTRO [%s]: %s — %s (%.1fs remaining)",
                event.source,
                event.title or "Unknown title",
                event.artist or "Unknown artist",
                event.remaining or 0.0,
            )
        elif event.event_type is EventType.PLAYBACK_PAUSED:
            LOGGER.info("PLAYBACK_PAUSED [%s]", event.source)
        else:
            LOGGER.info("PLAYBACK_RESUMED [%s]", event.source)


async def _watch_into_queue(
    watcher: MprisWatcher, queue: asyncio.Queue[MprisEvent]
) -> None:
    async for event in watcher.events():
        await queue.put(event)


def _install_signal_handlers(
    audio: AudioEngine, stop_event: asyncio.Event
) -> None:
    loop = asyncio.get_running_loop()

    def handle_signal(signum: int) -> None:
        LOGGER.info("Received %s; restoring Firefox volume", signal.Signals(signum).name)
        audio.restore_now_sync()
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, handle_signal, sig)
        except (NotImplementedError, RuntimeError):
            signal.signal(sig, lambda *_: handle_signal(sig))


async def _run_test_voice(
    brain: DJBrain, audio: AudioEngine, stop_event: asyncio.Event
) -> int:
    script = await brain.generate(
        event_type="intro",
        current_title="the current track",
        current_artist="the artist",
        next_title="the next track",
        next_artist="the next artist",
    )
    LOGGER.info("Test DJ script: %s", script)
    task = asyncio.create_task(audio.broadcast_announcement(script))
    stop_task = asyncio.create_task(stop_event.wait())
    done, pending = await asyncio.wait(
        {task, stop_task}, return_when=asyncio.FIRST_COMPLETED
    )
    if stop_task in done and not task.done():
        task.cancel()
    for pending_task in pending:
        pending_task.cancel()
    results = await asyncio.gather(task, stop_task, return_exceptions=True)
    for result in results:
        if isinstance(result, Exception) and not isinstance(
            result, asyncio.CancelledError
        ):
            if isinstance(result, AudioEngineError):
                LOGGER.error("Test voice failed: %s", result)
            else:
                LOGGER.error("Test voice failed: %s", result)
            return 1
    return 0


async def _run_daemon(
    settings: Settings,
    brain: DJBrain,
    audio: AudioEngine,
    stop_event: asyncio.Event,
    dry_run: bool,
) -> int:
    bridge = BrowserBridge(settings.ws_host, settings.ws_port)
    watcher = MprisWatcher(
        outro_trigger_seconds=settings.outro_trigger_seconds,
        telemetry_provider=bridge.get_playback_state,
    )
    orchestrator = DJOrchestrator(settings, bridge, brain, audio, dry_run)
    orchestrator.watcher = watcher
    orchestrator._load_persisted_controls()
    bridge.set_control_handler(orchestrator.handle_control)
    bridge.set_on_today_provider(orchestrator.peek_on_today)

    from src.levels import LevelSource
    levels = LevelSource()
    bridge.set_level_source(
        levels,
        lambda: bool(getattr(audio, "_ducked_sink_ids", [])),
    )
    await levels.start()
    events: asyncio.Queue[MprisEvent] = asyncio.Queue(maxsize=100)

    bridge_task = asyncio.create_task(bridge.serve(), name="browser-bridge")
    watch_task = asyncio.create_task(
        _watch_into_queue(watcher, events), name="mpris-watcher"
    )
    orchestrator_task = asyncio.create_task(
        orchestrator.run(events), name="dj-orchestrator"
    )
    stop_task = asyncio.create_task(stop_event.wait(), name="stop-wait")

    # Feature: On Today — listening telemetry + morning scheduler
    try:
        from .listening import ListeningTracker
        from .listening_scan import scan_loop
        listening_db = settings.state_dir / "listening.db"
        tracker = ListeningTracker(listening_db)
        listening_task = asyncio.create_task(
            scan_loop(bridge, tracker, stop_event), name="listening-scan"
        )
    except Exception:
        LOGGER.exception("Listening telemetry failed to start")
        listening_task = None
    try:
        from .on_today_sched import on_today_scheduler
        mix_task = asyncio.create_task(
            on_today_scheduler(settings, orchestrator, stop_event),
            name="on-today-scheduler",
        )
    except Exception:
        LOGGER.exception("On Today scheduler failed to start")
        mix_task = None

    LOGGER.info(
        "DJ Ruby is live. Announcing every %d tracks; outro trigger %.0fs.",
        settings.announce_every_n_tracks,
        settings.outro_trigger_seconds,
    )
    if settings.automix_enabled:
        LOGGER.info(
            "Automix on: %.0fs tail blended over %.0fs of the next track.",
            settings.automix_tail_seconds,
            settings.automix_overlap_seconds,
        )
    if not orchestrator.enabled:
        LOGGER.info("DJ Ruby is currently switched OFF (persisted state).")
    if dry_run:
        LOGGER.info("Dry run: no Piper synthesis, ducking, or playback will occur.")
    else:
        try:
            await orchestrator._maybe_first_run_intro()
        except Exception:
            LOGGER.exception("First-run introduction failed; will retry next start")

    tasks = {bridge_task, watch_task, orchestrator_task, stop_task}
    if listening_task is not None:
        tasks.add(listening_task)
    if mix_task is not None:
        tasks.add(mix_task)
    try:
        done, pending = await asyncio.wait(
            tasks, return_when=asyncio.FIRST_COMPLETED
        )
        if stop_task not in done:
            for task in done:
                try:
                    task.result()
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    LOGGER.error("Task %s stopped: %s", task.get_name(), exc)
        stop_event.set()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await levels.stop()
        await orchestrator.aclose()
        audio.restore_now_sync()
    return 0


async def async_main(
    settings: Settings,
    *,
    dry_run: bool,
    test_voice: bool,
) -> int:
    brain = DJBrain(settings)
    audio = AudioEngine(settings)
    stop_event = asyncio.Event()
    _install_signal_handlers(audio, stop_event)

    try:
        if test_voice:
            return await _run_test_voice(brain, audio, stop_event)
        return await _run_daemon(settings, brain, audio, stop_event, dry_run)
    finally:
        audio.restore_now_sync()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dj-cara",
        description="Local-first DJ Ruby radio host for the Ruby assistant.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Log MPRIS events and DJ copy without TTS or audio ducking.",
    )
    mode.add_argument(
        "--test-voice",
        action="store_true",
        help="Immediately synthesize and play one test announcement.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        LOGGER.error("Configuration error: %s", exc)
        return 1

    LOGGER.info(
        "DJ Ruby starting (model=%s, bridge=ws://%s:%d)",
        settings.ollama_model,
        settings.ws_host,
        settings.ws_port,
    )
    try:
        return asyncio.run(
            async_main(
                settings,
                dry_run=args.dry_run,
                test_voice=args.test_voice,
            )
        )
    except KeyboardInterrupt:
        return 130


def network_connected() -> bool:
    """Best-effort check for any non-loopback connectivity (Wi-Fi/Ethernet)."""
    try:
        import socket

        if shutil.which("nmcli"):
            proc = subprocess.run(
                ["nmcli", "-t", "-f", "STATE", "general"],
                capture_output=True, text=True, timeout=2, check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip().split(":")[-1].lower().startswith("connected")
        # Fallback: can we reach a public DNS IP? (no DNS lookup of names)
        with socket.create_connection(("1.1.1.1", 53), timeout=1.5):
            return True
    except Exception:
        return False

def weather_text() -> str:
    """Best-effort local weather string from Omarchy, else empty."""
    if not network_connected():
        return ""
    try:
        if shutil.which("omarchy-weather-status"):
            proc = subprocess.run(
                ["omarchy-weather-status"], capture_output=True, text=True, timeout=3, check=False,
            )
            if proc.returncode == 0:
                # Keep weather itself; do not repeatedly reveal city/state.
                raw = " ".join(proc.stdout.split())
                parts = raw.split("·", 1)
                return (parts[1] if len(parts) == 2 else raw).strip()[:160]
    except Exception:
        pass
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
