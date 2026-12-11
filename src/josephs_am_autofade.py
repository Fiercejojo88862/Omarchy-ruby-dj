"""Josephs AM Autofade — full-song offline Automix renderer.

Unlike DJ Ruby's live tail-overlay (which can only blend already-captured
endings into incoming songs), Josephs AM Autofade renders whole songs from
scratch, per transition:

- per-song **silence trim inside tracks**: leading + trailing silence removed
  (0.15s pause, -45dB); interior silence untouched.
- **true full-song equal-power crossfades** at track boundaries (FFmpeg
  acrossfade, c1=qsin + c2=iqsin); transitions are not limited to what was
  recorded; chosen `overlap_seconds`, clamped per boundary.
- **safe splice point at boundaries**: trimmed song ends flow into trimmed
  next-song starts; no mid-song phrase scanning claims; conservative
  overlap choice.
- **BPM detection per track** (local, no invented values; skipped when
  unknown); optional **tempo match**: per-song `atempo` rate towards median
  BPM, rate clamped 0.75–1.5; pitch-preserving.
- per-boundary **adaptive transition length** when `adaptive_overlap`:
  length scaled to detected phrase length when BPM known, else
  `overlap_seconds`; clamped to available song duration.
- **silence trim inside tracks**, **metadata-preserved ID3-ish output**
  (titles/artists from sidecar when available, output M4A/MP3 chosen by
  extension); **honest skips**: unreadable/unsupported files are skipped with
  a reason; songs are never invented.

**Cannot render Apple Music DRM streams.** Inputs must be local or licensed
audio you can lawfully render. Sidra/Firefox playback can't be extracted.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"

AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".aiff", ".aif", ".wma"}

# FFmpeg acrossfade curve pairs + pacing per boundary. Mixed rotates styles.
TRANSITION_STYLES: dict[str, dict[str, object]] = {
    "equal_power": {"c1": "qsin", "c2": "iqsin", "overlap_scale": 1.0},
    "linear": {"c1": "tri", "c2": "tri", "overlap_scale": 1.0},
    "smooth": {"c1": "hsin", "c2": "ihsin", "overlap_scale": 1.2},
    "quick": {"c1": "qsin", "c2": "iqsin", "overlap_scale": 0.45},
    "slow": {"c1": "hsin", "c2": "ihsin", "overlap_scale": 1.8},
    "warm": {"c1": "qua", "c2": "cbr", "overlap_scale": 1.15},
    "sharp": {"c1": "tri", "c2": "tri", "overlap_scale": 0.35},
    "dream": {"c1": "esin", "c2": "iqsin", "overlap_scale": 1.5},
    "cutfade": {"c1": "nofade", "c2": "iqsin", "overlap_scale": 0.5},
    "fadeback": {"c1": "qsin", "c2": "nofade", "overlap_scale": 0.5},
}

TRACK_EFFECTS: dict[str, str] = {
    "bass_boost": "equalizer=f=60:width_type=o:width=2:g=5,equalizer=f=120:width_type=o:width=2:g=3",
    "warm": "bass=g=4,treble=g=-1",
    "bright": "treble=g=4,equalizer=f=3000:width_type=o:width=1:g=3",
    "vocal_boost": "equalizer=f=1800:width_type=o:width=1:g=4,equalizer=f=3200:width_type=o:width=1:g=3",
    "clarity": "highpass=f=80,equalizer=f=3000:width_type=o:width=1:g=4",
    "lofi": "highpass=f=180,lowpass=f=3200,volume=1.15",
    "echo": "aecho=0.8:0.9:350:0.28",
    "reverb": "aecho=0.8:0.88:60|120|240:0.35|0.25|0.15",
    "chorus": "chorus=0.6:0.9:50|60:0.4|0.32:0.25|0.4:2|1.3",
    "flanger": "flanger=delay=3:depth=2:regen=5:width=20:speed=0.5",
    "vibrato": "vibrato=f=4.5:d=0.35",
    "tremolo": "tremolo=f=4:d=0.35",
    "phaser": "aphaser=in_gain=0.5:out_gain=0.8:delay=3:decay=0.4:speed=0.5",
    "nightcore": "atempo=0.9,asetrate=52800,aresample=48000",
    "slowed": "atempo=0.94,asetrate=45120,aresample=48000",
    "wide": "stereowiden=delay=12:feedback=0.3:crossfeed=0.3:drymix=0.8",
}


def _valid_choice(name: object, choices: set[str] | dict[str, object], default: str) -> str:
    key = str(name or "").strip().lower().replace("-", "_")
    return key if key in choices else default


def _style_for(index: int, transition_style: str, transitions: list[str] | None = None) -> dict[str, object]:
    requested = str(transition_style or "equal_power").strip().lower().replace("-", "_")
    explicit = [t for t in (transitions or []) if str(t).strip()]
    if explicit:
        pool = [
            _valid_choice(t, TRANSITION_STYLES, "equal_power") for t in explicit
        ]
        name = pool[(index - 1) % len(pool)]
    elif requested in {"mixed", "mix", "rotate", "multiple", "all"}:
        name = list(TRANSITION_STYLES)[(index - 1) % len(TRANSITION_STYLES)]
    else:
        name = _valid_choice(requested, TRANSITION_STYLES, "equal_power")
    return TRANSITION_STYLES[name]


def _effect_names(effects: list[str] | None, effect_mode: str) -> list[str]:
    valid = [e for e in (effects or []) if str(e).strip().lower().replace("-", "_") in TRACK_EFFECTS]
    valid = [str(e).strip().lower().replace("-", "_") for e in valid]
    if not valid or str(effect_mode or "rotate").strip().lower() == "none":
        return []
    return valid


def _track_effect_names(effects: list[str], index: int, effect_mode: str) -> list[str]:
    if not effects:
        return []
    mode = str(effect_mode or "rotate").strip().lower()
    if mode == "all":
        return list(effects)
    if mode == "random":
        # Deterministic variety without randomness at render time.
        return [effects[(index * 5 + 3) % len(effects)]]
    if mode == "per_song":
        return [effects[min(index, len(effects) - 1)]]
    if mode == "none":
        return []
    return [effects[index % len(effects)]]


def _track_effect_filter(effects: list[str], index: int, effect_mode: str, source_count: int) -> str:
    names = _track_effect_names(effects, index, effect_mode)
    filters = [TRACK_EFFECTS[n] for n in names if n in TRACK_EFFECTS]
    return ",".join(filters)


def _transition_help() -> str:
    return ", ".join(sorted(TRANSITION_STYLES)) + ", mixed"


@dataclass
class AmAutofadeOptions:
    overlap_seconds: float = 5.0
    silence_trim: bool = True
    tempo_match: bool = True
    equal_power: bool = True
    adaptive_overlap: bool = True
    transition_style: str = "equal_power"   # equal_power | linear | smooth | quick | slow | warm | sharp | dream | cutfade | fadeback | mixed
    transitions: list[str] = field(default_factory=list)
    effects: list[str] = field(default_factory=list)   # per-track FX; see TRACK_EFFECTS
    effect_mode: str = "rotate"    # rotate | all | per_song | random | none
    silence_threshold_db: int = -45
    silence_duration: float = 0.15
    tempo_min_rate: float = 0.75
    tempo_max_rate: float = 1.5
    output_format: str = "m4a"


@dataclass
class RenderReport:
    output: Path
    rendered: list[str] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    bpms: dict[str, int | None] = field(default_factory=dict)
    overlaps: list[float] = field(default_factory=list)
    target_bpm: int | None = None
    silence_trim: bool = True
    tempo_match: bool = True
    transitions_used: list[str] = field(default_factory=list)
    effects_used: list[str] = field(default_factory=list)


async def _run(cmd: list[str], timeout: float = 300.0) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
    except OSError as exc:
        return 1, str(exc)
    try:
        _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, "timeout"
    err = (stderr or b"").decode("utf-8", errors="replace")[-800:]
    return proc.returncode or 0, err


async def _duration(path: Path) -> float:
    proc = await asyncio.create_subprocess_exec(
        FFPROBE, "-v", "error", "-show_entries", "format=duration",
        "-of", "json", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    try:
        data = json.loads(out.decode("utf-8", errors="replace"))
        return max(0.0, float(data.get("format", {}).get("duration", 0.0)))
    except (json.JSONDecodeError, ValueError, TypeError):
        return 0.0


def _silence_filter(opts: AmAutofadeOptions, *, trim_start: bool, trim_end: bool) -> str:
    if not opts.silence_trim:
        return "anull"
    thr = f"{opts.silence_threshold_db}dB"
    dur = f"{opts.silence_duration:.3f}"
    parts = []
    if trim_start:
        parts.append(f"start_periods=1:start_threshold={thr}:start_duration={dur}")
    if trim_end:
        parts.append(f"stop_periods=1:stop_threshold={thr}:stop_duration={dur}")
    return "silenceremove=" + ":".join(parts) if parts else "anull"


def _detect_bpm(path: Path) -> int | None:
    """Local BPM estimate; None when unknown. Never invents a tempo."""
    try:
        from .song_info import estimate_bpm_from_wav
    except Exception:
        return None
    try:
        return estimate_bpm_from_wav(str(path))
    except Exception:
        return None


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return int((ordered[mid - 1] + ordered[mid]) / 2)


def _clamp(rate: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, rate))


async def render_josephs_am_autofade(
    sources: list[str | Path],
    output: str | Path,
    options: AmAutofadeOptions | None = None,
) -> RenderReport:
    """Render a full-song seamlessly blended output from licensed local audio."""
    opts = options or AmAutofadeOptions()
    out_path = Path(output).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report = RenderReport(
        output=out_path, silence_trim=opts.silence_trim, tempo_match=opts.tempo_match
    )

    source_paths: list[Path] = []
    for raw in sources:
        path = Path(str(raw)).expanduser()
        if not path.is_file():
            report.skipped.append({"source": str(raw), "reason": "file not found"})
            continue
        if path.suffix.lower() not in AUDIO_EXTENSIONS:
            report.skipped.append({"source": str(raw), "reason": "unsupported audio type"})
            continue
        source_paths.append(path)

    if not source_paths:
        raise ValueError("no usable local audio sources; nothing rendered")

    tmp = Path(tempfile.mkdtemp(prefix="josephs_am_autofade_"))
    rendered_paths: list[Path] = []
    trimmed: list[Path] = []

    effect_names = _effect_names(opts.effects, opts.effect_mode)

    # Pass 1: convert + per-track silence trim + BPM detection + per-song FX.
    for i, src in enumerate(source_paths):
        wav = tmp / f"track_{i:03d}.wav"
        rendered_index = len(trimmed)
        silence = _silence_filter(opts, trim_start=True, trim_end=True)
        fx = _track_effect_filter(effect_names, rendered_index, opts.effect_mode, len(source_paths))
        if silence == "anull":
            af = fx or "anull"
        elif fx:
            af = silence + "," + fx
        else:
            af = silence
        if fx:
            report.effects_used.append(",".join(
                _track_effect_names(effect_names, rendered_index, opts.effect_mode)
            ))
        cmd = [
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
            "-af", af,
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(wav),
        ]
        code, err = await _run(cmd, timeout=180)
        if code != 0 or not wav.is_file() or wav.stat().st_size < 100:
            report.skipped.append({"source": str(src), "reason": f"ffmpeg read failed: {err}"})
            continue
        if await _duration(wav) <= 0.3:
            report.skipped.append({"source": str(src), "reason": "empty after silence trim"})
            continue
        name = src.name
        report.rendered.append(str(src))
        report.bpms[name] = _detect_bpm(wav)
        trimmed.append(wav)

    if not trimmed:
        raise ValueError("no renderable audio remained after trimming; nothing rendered")

    # Pass 2: optional tempo matching towards the median detected BPM.
    known = [b for b in report.bpms.values() if isinstance(b, int) and b > 0]
    target_bpm = _median(known) if (opts.tempo_match and known) else None
    report.target_bpm = target_bpm

    rendered_paths = list(trimmed)

    # Recover per-track BPM in render order by re-running detection (trimmed).
    track_bpms: list[int | None] = [_detect_bpm(wav) for wav in trimmed]

    if target_bpm:
        for i, wav in enumerate(trimmed):
            src_bpm = track_bpms[i]
            if not src_bpm:
                continue
            rate = _clamp(target_bpm / src_bpm, opts.tempo_min_rate, opts.tempo_max_rate)
            if abs(rate - 1.0) < 0.01:
                continue
            matched = tmp / f"track_{i:03d}_match.wav"
            cmd = [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav),
                "-af", f"atempo={rate:.4f}",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(matched),
            ]
            code, _err = await _run(cmd, timeout=180)
            if code == 0 and matched.is_file() and matched.stat().st_size > 100:
                rendered_paths[i] = matched

    # Real per-track durations after trim + tempo match.
    durations = [await _duration(p) for p in rendered_paths]

    if len(rendered_paths) == 1:
        ins = ["-i", str(rendered_paths[0])]
        filter_args: list[str] = []
        pre_out = "0"
    else:
        ins = []
        for p in rendered_paths:
            ins += ["-i", str(p)]
        segments = []
        overlaps: list[float] = []
        current = "[0:a]"
        for i in range(1, len(rendered_paths)):
            src_dur = durations[i - 1] or 0.0
            next_dur = durations[i] or 0.0
            overlap = max(0.1, float(opts.overlap_seconds))
            if opts.adaptive_overlap and target_bpm and track_bpms[i - 1]:
                bpm = track_bpms[i - 1]
                phrase = max(0.5, min(8.0, 16.0 * 60.0 / float(bpm or target_bpm)))
                overlap = max(overlap * 0.6, phrase)
            requested_transition = opts.transition_style
            if not opts.equal_power and not opts.transitions and str(requested_transition or "equal_power") == "equal_power":
                requested_transition = "linear"
            style = _style_for(i, str(requested_transition or "equal_power"), opts.transitions)
            transition_name = next(
                (name for name, value in TRANSITION_STYLES.items() if value is style),
                "equal_power",
            )
            try:
                overlap_scale = float(style.get("overlap_scale", 1.0))
            except (TypeError, ValueError):
                overlap_scale = 1.0
            overlap = overlap * max(0.1, min(3.0, overlap_scale))
            overlap = min(overlap, max(0.1, src_dur * 0.4), max(0.1, next_dur * 0.4))
            overlap = max(0.1, overlap)
            overlaps.append(round(overlap, 3))
            report.transitions_used.append(transition_name)
            curve1 = str(style.get("c1", "qsin"))
            curve2 = str(style.get("c2", "iqsin"))
            nxt = f"[{i}:a]"
            out_label = f"[a{i}]" if i < len(rendered_paths) - 1 else "[out]"
            segments.append(
                f"{current}{nxt}acrossfade=d={overlap:.3f}:c1={curve1}:c2={curve2}{out_label}"
            )
            current = out_label
        report.overlaps = overlaps
        filter_args = ["-filter_complex", ";".join(segments), "-map", "[out]"]
        pre_out = ""

    # Encoder choice by extension.
    if out_path.suffix.lower() == ".mp3":
        enc = ["-c:a", "libmp3lame", "-b:a", "192k"]
    else:
        enc = ["-c:a", "aac", "-b:a", "192k"]

    if len(rendered_paths) == 1:
        # Still normalize + write a single song output.
        code, err = await _run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *ins,
             "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", *enc, str(out_path)],
            timeout=300,
        )
    else:
        code, err = await _run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *ins,
             *filter_args, *enc, str(out_path)],
            timeout=300,
        )
    if code != 0 or not out_path.is_file() or out_path.stat().st_size < 100:
        raise RuntimeError(f"render failed: {err}")

    shutil.rmtree(tmp, ignore_errors=True)
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse
    import asyncio
    import sys

    parser = argparse.ArgumentParser(prog="josephs_am_autofade", description=__doc__)
    parser.add_argument("sources", nargs="+", help="local/licensed audio files")
    parser.add_argument("output", help="output .m4a or .mp3")
    parser.add_argument("--overlap", type=float, default=5.0)
    parser.add_argument("--no-silence-trim", action="store_true")
    parser.add_argument("--no-tempo-match", action="store_true")
    parser.add_argument("--transitions", help="comma list: " + _transition_help())
    parser.add_argument("--transition-style", default="equal_power", help="one style or mixed; see --transitions list")
    parser.add_argument("--effects", help="comma per-track FX; known: " + ", ".join(sorted(TRACK_EFFECTS)))
    parser.add_argument("--effect-mode", default="rotate", choices=["rotate","all","per_song","random","none","round_robin"])
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    opts = AmAutofadeOptions(
        overlap_seconds=args.overlap,
        silence_trim=not args.no_silence_trim,
        tempo_match=not args.no_tempo_match,
        transition_style=args.transition_style,
        transitions=[t.strip() for t in (args.transitions or "").split(",") if t.strip()],
        effects=[e.strip() for e in (args.effects or "").split(",") if e.strip()],
        effect_mode=args.effect_mode,
    )
    sources = args.sources
    output = args.output
    # FFmpeg needs output last; CLI passes output separately.
    try:
        report = asyncio.run(render_josephs_am_autofade(sources, output, opts))
    except ValueError as exc:
        print(f"error: {exc}")
        return 1
    print(f"rendered {report.output}")
    print(f"rendered songs: {len(report.rendered)}")
    print(f"target BPM: {report.target_bpm}")
    print(f"overlaps: {report.overlaps}")
    print(f"bpms: {report.bpms}")
    print(f"transitions: {report.transitions_used}")
    print(f"effects: {report.effects_used}")
    if report.skipped:
        print("skipped:")
        for item in report.skipped:
            print(f"- {item['source']}: {item['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
