"""Configuration loading and validation for DJ Ruby."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"


class ConfigError(RuntimeError):
    """Raised when .env contains an unusable value."""


def _expand_path(value: str) -> Path:
    return Path(os.path.expanduser(value.strip()))


def _required_env(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None or not value.strip():
        raise ConfigError(f"{name} must be set in {ENV_FILE}")
    return value.strip()


def _int_env(name: str, default: int, minimum: int | None = None,
             maximum: int | None = None) -> int:
    raw = _required_env(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value}")
    return value


def _float_env(name: str, default: float, minimum: float | None = None) -> float:
    raw = _required_env(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _bool_env(name: str, default: bool) -> bool:
    raw = _required_env(name, "true" if default else "false").casefold()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


def _optional_env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _choice_env(name: str, default: str, allowed: set[str]) -> str:
    raw = (os.getenv(name) or default).strip().lower()
    if raw not in allowed:
        raise ConfigError(
            f"{name} must be one of {', '.join(sorted(allowed))}, got {raw!r}"
        )
    return raw


@dataclass(frozen=True, slots=True)
class Settings:
    ollama_url: str
    ollama_model: str
    piper_bin: Path
    piper_model: Path
    ws_host: str
    ws_port: int
    duck_volume_percent: int
    normal_volume_percent: int
    announce_every_n_tracks: int
    outro_trigger_seconds: float
    taste_judgments: bool
    pause_resume_debounce_seconds: float
    taste_cooldown_seconds: float
    automix_enabled: bool
    automix_tail_seconds: float
    automix_overlap_seconds: float
    automix_level_percent: int
    automix_lowpass_hz: int
    automix_silence_trim: bool
    notifications_enabled: bool
    vulgarity: int
    lightness: int
    roast_intensity: int
    affection: str
    suggestion_mode: bool
    bpm_api_url: str
    dj_voice_gain: float
    stinger_mode: str
    stinger_every_n: int
    station_name: str
    user_name: str
    persona: str
    time_weather: bool
    output_sink: str
    piper_length_scale: float
    piper_noise_scale: float
    piper_noise_w: float
    piper_sentence_silence: float
    easyeffects_transition_preset: str
    easyeffects_default_preset: str
    project_root: Path = PROJECT_ROOT

    @property
    def stingers_dir(self) -> Path:
        return self.project_root / "assets" / "stingers"

    @property
    def state_dir(self) -> Path:
        base = os.environ.get("XDG_STATE_HOME") or str(
            Path.home() / ".local" / "state"
        )
        return Path(base) / "dj-cara"

    @property
    def enabled_flag_path(self) -> Path:
        return self.state_dir / "enabled"

    @property
    def notification_icon(self) -> Path:
        return self.project_root / "assets" / "dj-ruby.png"

    def validate_tts_paths(self) -> None:
        """Validate lazily so --dry-run works before voice setup."""
        if not self.piper_bin.exists():
            raise ConfigError(
                f"PIPER_BIN does not exist: {self.piper_bin}. Run ./setup.sh."
            )
        if not os.access(self.piper_bin, os.X_OK):
            raise ConfigError(f"PIPER_BIN is not executable: {self.piper_bin}")
        if not self.piper_model.is_file():
            raise ConfigError(
                f"PIPER_MODEL does not exist: {self.piper_model}. Run ./setup.sh."
            )


def load_settings() -> Settings:
    """Load .env from the project root, regardless of the caller's cwd."""
    load_dotenv(ENV_FILE, override=False)

    settings = Settings(
        ollama_url=_required_env("OLLAMA_URL", "http://localhost:11434/api/generate"),
        ollama_model=_required_env("OLLAMA_MODEL", "Inkling-2-Mini"),
        piper_bin=_expand_path(_required_env("PIPER_BIN", "/usr/bin/piper")),
        piper_model=_expand_path(_required_env("PIPER_MODEL", "/path/to/voice.onnx")),
        ws_host=_required_env("WS_HOST", "127.0.0.1"),
        ws_port=_int_env("WS_PORT", 8765, minimum=1, maximum=65535),
        duck_volume_percent=_int_env("DUCK_VOLUME_PERCENT", 25, 0, 100),
        normal_volume_percent=_int_env("NORMAL_VOLUME_PERCENT", 100, 0, 100),
        announce_every_n_tracks=_int_env("ANNOUNCE_EVERY_N_TRACKS", 2, minimum=1),
        outro_trigger_seconds=_float_env("OUTRO_TRIGGER_SECONDS", 20.0, minimum=0.0),
        taste_judgments=_bool_env("TASTE_JUDGMENTS", True),
        taste_cooldown_seconds=_float_env(
            "TASTE_COOLDOWN_SECONDS", 60.0, minimum=0.0
        ),
        pause_resume_debounce_seconds=_float_env(
            "PAUSE_RESUME_DEBOUNCE_SECONDS", 3.0, minimum=0.0
        ),
        automix_enabled=_bool_env("AUTOMIX_ENABLED", True),
        automix_tail_seconds=_float_env(
            "AUTOMIX_TAIL_SECONDS", 6.0, minimum=1.0
        ),
        automix_overlap_seconds=_float_env(
            "AUTOMIX_OVERLAP_SECONDS", 5.0, minimum=0.5
        ),
        automix_level_percent=_int_env("AUTOMIX_LEVEL_PERCENT", 55, 0, 100),
        automix_lowpass_hz=_int_env("AUTOMIX_LOWPASS_HZ", 1200, 200, 20000),
        automix_silence_trim=_bool_env("AUTOMIX_SILENCE_TRIM", True),
        notifications_enabled=_bool_env("NOTIFICATIONS_ENABLED", True),
        vulgarity=_int_env("VULGARITY", 25, 0, 100),
        lightness=_int_env("LIGHTNESS", 70, 0, 100),
        roast_intensity=_int_env("ROAST_INTENSITY", 70, 0, 100),
        affection=_choice_env(
            "DJ_AFFECTION", "loving", {"none", "friendly", "warm", "loving"}
        ),
        suggestion_mode=_bool_env("DJ_SUGGESTION_MODE", False),
        bpm_api_url=_optional_env("BPM_API_URL"),
        dj_voice_gain=_float_env("DJ_VOICE_GAIN", 1.0, 0.0),
        stinger_mode=_optional_env("STINGER_MODE") or "every",
        stinger_every_n=_int_env("STINGER_EVERY_N", 1, minimum=1),
        station_name=(_optional_env("STATION_NAME") or "Silver Star Radio").replace("Joseph's Omarchy System", "Silver Star Radio"),
        user_name=_optional_env("USER_NAME") or "Joseph",
        persona=_optional_env("PERSONA") or "ruby-dj",
        time_weather=_bool_env("TIME_WEATHER", True),
        output_sink=_optional_env("OUTPUT_SINK"),
        piper_length_scale=_float_env("PIPER_LENGTH_SCALE", 0.78, 0.3),
        piper_noise_scale=_float_env("PIPER_NOISE_SCALE", 0.85, 0.0),
        piper_noise_w=_float_env("PIPER_NOISE_W", 0.95, 0.0),
        piper_sentence_silence=_float_env("PIPER_SENTENCE_SILENCE", 0.05, 0.0),
        easyeffects_transition_preset=_optional_env(
            "EASYEFFECTS_TRANSITION_PRESET"
        ),
        easyeffects_default_preset=_optional_env("EASYEFFECTS_DEFAULT_PRESET"),
    )
    return settings
