#!/usr/bin/env bash
# setup.sh — prepare DJ Ruby. Never installs system packages automatically.
set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

RED=$'\033[31m'
GREEN=$'\033[32m'
YELLOW=$'\033[33m'
BOLD=$'\033[1m'
RESET=$'\033[0m'

info() { printf '%s\n' "${GREEN}[DJ Ruby]${RESET} $*"; }
warn() { printf '%s\n' "${YELLOW}[DJ Ruby]${RESET} $*"; }
fail() { printf '%s\n' "${RED}[DJ Ruby]${RESET} $*" >&2; }

printf '%s\n' "${BOLD}DJ Ruby setup${RESET}"
printf '%s\n\n' "Project: $DIR"

env_value() {
    local file="$1" key="$2"
    [[ -f "$file" ]] || return 0
    sed -n "s/^${key}=//p" "$file" | tail -n 1
}

expand_home() {
    local path="$1"
    printf '%s' "${path/#\~/$HOME}"
}

# --- Hard dependency checks -------------------------------------------------
missing=()
for command_name in playerctl ffmpeg pactl pw-play python3; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        missing+=("$command_name")
    fi
done

# pw-record enables Automix; not fatal when missing.
if ! command -v pw-record >/dev/null 2>&1; then
    warn "pw-record not found; Automix transitions will be skipped."
    printf '  sudo pacman -S pipewire\n'
fi

# Piper: verify each candidate actually runs. /usr/bin/piper is broken on this
# machine, so a bare `command -v piper` or a hard-coded system path is unsafe.
PIPER_BIN_WORKING=""
piper_candidates=()
if [[ -n "${PIPER_BIN:-}" ]]; then
    piper_candidates+=("$(expand_home "$PIPER_BIN")")
fi
piper_candidates+=(
    "$HOME/.local/bin/piper"
    "$(command -v piper 2>/dev/null || true)"
    "/usr/bin/piper"
)
for candidate in "${piper_candidates[@]}"; do
    [[ -n "$candidate" && -x "$candidate" ]] || continue
    if timeout 5 "$candidate" --help >/dev/null 2>&1; then
        PIPER_BIN_WORKING="$candidate"
        break
    fi
done
if [[ -z "$PIPER_BIN_WORKING" ]]; then
    missing+=("piper")
fi

# Voice model: prefer a valid path already in .env, then the known Cori voice,
# then any .onnx in the local Piper directory.
PIPER_MODEL_WORKING=""
model_candidates=()
existing_model="$(env_value ".env" "PIPER_MODEL")"
if [[ -n "$existing_model" && "$existing_model" != "/path/to/voice.onnx" ]]; then
    model_candidates+=("$(expand_home "$existing_model")")
fi
model_candidates+=("$HOME/.local/share/piper/en_GB-cori-high.onnx")
if [[ -d "$HOME/.local/share/piper" ]]; then
    found_model="$(find "$HOME/.local/share/piper" -maxdepth 1 -type f -name '*.onnx' -print -quit 2>/dev/null || true)"
    [[ -n "$found_model" ]] && model_candidates+=("$found_model")
fi
for candidate in "${model_candidates[@]}"; do
    [[ -n "$candidate" && -f "$candidate" ]] || continue
    PIPER_MODEL_WORKING="$candidate"
    break
done
if [[ -z "$PIPER_MODEL_WORKING" ]]; then
    missing+=("piper-voice-model")
fi

if ((${#missing[@]} > 0)); then
    fail "Missing required dependencies: ${missing[*]}"
    printf '\nInstall the missing packages, then re-run ./setup.sh:\n'
    for item in "${missing[@]}"; do
        case "$item" in
            playerctl) printf '  sudo pacman -S playerctl\n' ;;
            ffmpeg) printf '  sudo pacman -S ffmpeg\n' ;;
            pactl) printf '  sudo pacman -S libpulse\n' ;;
            pw-play) printf '  sudo pacman -S pipewire\n' ;;
            python3) printf '  sudo pacman -S python\n' ;;
            piper) printf '  Install a working Piper CLI (for example pipx install piper-tts),\n  or point PIPER_BIN at a working local binary.\n' ;;
            piper-voice-model) printf '  Place a Piper .onnx voice and matching .onnx.json in ~/.local/share/piper/,\n  or set PIPER_MODEL in .env.\n' ;;
        esac
    done
    exit 1
fi

if [[ -n "$PIPER_MODEL_WORKING" && ! -f "${PIPER_MODEL_WORKING}.json" ]]; then
    warn "No matching ${PIPER_MODEL_WORKING##*/}.json found; Piper may not load the model."
fi

info "Piper binary: $PIPER_BIN_WORKING"
info "Piper voice:  $PIPER_MODEL_WORKING"

# EasyEffects and Ollama are optional; report their state without installing.
if command -v easyeffects >/dev/null 2>&1; then
    info "EasyEffects found: $(command -v easyeffects)"
else
    warn "EasyEffects not found; transition presets will be skipped."
fi

# --- Python environment -----------------------------------------------------
if [[ ! -x ".venv/bin/python" ]]; then
    info "Creating Python virtual environment in .venv"
    if ! python3 -m venv .venv; then
        fail "Could not create .venv. Install the python package (venv support) and retry."
        exit 1
    fi
fi

info "Installing Python dependencies"
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.txt

# --- .env -------------------------------------------------------------------
if [[ ! -f ".env" ]]; then
    cp .env.example .env
    info "Created .env from .env.example"
else
    info "Keeping existing .env (paths will be refreshed below)"
fi

python3 - "$DIR/.env" "$PIPER_BIN_WORKING" "$PIPER_MODEL_WORKING" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
piper_bin, piper_model = sys.argv[2], sys.argv[3]
updates = {"PIPER_BIN": piper_bin, "PIPER_MODEL": piper_model}
lines = path.read_text(encoding="utf-8").splitlines()
seen = set()
output = []
for line in lines:
    key = line.split("=", 1)[0].strip() if "=" in line else ""
    if key in updates:
        output.append(f"{key}={updates[key]}")
        seen.add(key)
    else:
        output.append(line)
for key, value in updates.items():
    if key not in seen:
        output.append(f"{key}={value}")
path.write_text("\n".join(output) + "\n", encoding="utf-8")
PY
info "Updated PIPER_BIN and PIPER_MODEL in .env"

for script in setup.sh run_dj.sh; do
    chmod +x "$script" 2>/dev/null || true
done

# --- systemd user service ----------------------------------------------------
if command -v systemctl >/dev/null 2>&1; then
    UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_DIR/dj-cara.service" <<UNIT
[Unit]
Description=DJ Ruby — Apple Music radio host
After=pipewire.service wireplumber.service graphical-session.target
Wants=pipewire.service

[Service]
Type=simple
WorkingDirectory=$DIR
# systemd user services start with PATH=/usr/local/bin:/usr/bin, which hides
# ~/.local/bin/edge-tts and forces the Piper fallback voice. Keep it visible.
Environment=PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin
ExecStart=$DIR/run_dj.sh
Restart=on-failure
RestartSec=3
KillMode=mixed
TimeoutStopSec=10

[Install]
WantedBy=default.target
UNIT
    if systemctl --user daemon-reload >/dev/null 2>&1; then
        info "Installed dj-cara.service"
        info "Start it with: systemctl --user enable --now dj-cara.service"
    else
        warn "Could not reload user units; run: systemctl --user daemon-reload"
    fi
fi

# --- Synthetic stinger ------------------------------------------------------
mkdir -p assets/stingers
if [[ ! -s "assets/stingers/chime.wav" ]]; then
    info "Generating synthetic test chime"
    if ffmpeg -hide_banner -loglevel error -y \
        -f lavfi -i "sine=frequency=880:sample_rate=48000:duration=0.30" \
        -f lavfi -i "sine=frequency=1318.5:sample_rate=48000:duration=0.55" \
        -filter_complex "[0:a]afade=t=out:st=0.22:d=0.08[a];[1:a]adelay=260,afade=t=in:st=0:d=0.02,afade=t=out:st=0.38:d=0.17[b];[a][b]amix=inputs=2:duration=longest:normalize=0,volume=2.5,alimiter=limit=0.9[out]" \
        -map "[out]" -ar 48000 -ac 2 -c:a pcm_s16le \
        assets/stingers/chime.wav; then
        info "Created assets/stingers/chime.wav"
    else
        warn "Could not generate chime.wav; DJ Ruby will run without a stinger."
    fi
else
    info "Keeping existing assets/stingers/chime.wav"
fi

# --- Optional Ollama status -------------------------------------------------
OLLAMA_URL_VALUE="$(env_value ".env" "OLLAMA_URL")"
OLLAMA_MODEL_VALUE="$(env_value ".env" "OLLAMA_MODEL")"
if command -v curl >/dev/null 2>&1 && [[ -n "$OLLAMA_URL_VALUE" ]]; then
    TAGS_URL="${OLLAMA_URL_VALUE%/api/generate}/api/tags"
    if tags_json="$(curl -fsS --max-time 3 "$TAGS_URL" 2>/dev/null)"; then
        if [[ -n "$OLLAMA_MODEL_VALUE" ]] && grep -Fq "\"$OLLAMA_MODEL_VALUE\"" <<<"$tags_json"; then
            info "Ollama is reachable and $OLLAMA_MODEL_VALUE is installed."
        else
            warn "Ollama is reachable, but '$OLLAMA_MODEL_VALUE' is not in its model list."
            warn "DJ Ruby will use its pre-written fallback lines until the model is pulled."
        fi
    else
        warn "Ollama is not reachable at $OLLAMA_URL_VALUE; fallback lines will be used."
    fi
fi

# --- First-run introduction (printed now, spoken by DJ Ruby on first switch-on)
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/dj-cara"
if [[ ! -f "$STATE_DIR/first_run_done" ]]; then
    printf '\n%s\n' "${BOLD}Meet DJ Ruby — first-run introduction${RESET}"
    printf '%s\n' "DJ Ruby will also speak this introduction the first time the station is switched on."
    if [[ -x ".venv/bin/python" ]]; then
        .venv/bin/python -m src.first_run --print || warn "Could not print the introduction."
    elif command -v python3 >/dev/null 2>&1; then
        python3 -m src.first_run --print || warn "Could not print the introduction."
    fi
fi

printf '\n%s\n' "${BOLD}Setup complete.${RESET}"
printf '%s\n' "1. Install userscript/apple_music_bridge.user.js in Violentmonkey or Tampermonkey."
printf '%s\n' "2. Open https://music.apple.com/ and start a song in Firefox."
printf '%s\n' "3. Run ./run_dj.sh --dry-run to verify MPRIS and queue detection."
printf '%s\n' "4. Run ./run_dj.sh --test-voice when music is playing (it will duck Firefox)."
printf '%s\n' "5. Run ./run_dj.sh for the live daemon."
