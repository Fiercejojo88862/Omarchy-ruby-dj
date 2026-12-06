# DJ Ruby

![DJ Ruby](assets/ruby-assistant-djversion.png)

Local-first Apple Music radio host for Firefox. A Piper voice, an optional
Ollama brain, and a synthesized stinger announce every N tracks, roast your
music taste, and blend songs together like Apple Music Automix. Nothing needs
the internet; nothing leaves your machine.

## Setup

```bash
./setup.sh        # checks deps (never uses sudo), creates .venv, installs dj-cara.service
# install userscript/apple_music_bridge.user.js in Violentmonkey, reload Apple Music
systemctl --user enable --now dj-cara.service
```

Without systemd, `./run_dj.sh` runs the daemon in the foreground (and appends
to `~/.local/state/dj-cara/dj-cara.log`).

## The Omarchy bar toggle

Plugin `local.dj-ruby` (in `~/.config/omarchy/plugins/local.dj-ruby/`)
adds her face as a toggle icon next to the screen-recording / stay-awake indicators in **centerBegin**:

```bash
omarchy plugin enable local.dj-ruby right
omarchy bar put local.dj-ruby --section centerBegin --index 1
```

- Left click **off**: DJ Ruby synthesizes a dramatic sign-off with a
  tape-stop/power-down effect (her **easter egg**), ducking the music around it,
  then goes idle. Nothing is announced while off; volume is left untouched.
- Left click **on**: DJ Ruby re-enters the building and auditions again.
- If the daemon isn't running, the click starts `dj-cara.service`.
- Hover shows the current track.

The off/on choice persists across restarts in
`~/.local/state/dj-cara/enabled`.

## Local HTTP control API (loopback `127.0.0.1:8765`)

Same port that serves the WebSocket (`/`, `/ws`) and `POST /state`:

```bash
curl -s http://127.0.0.1:8765/status                 # enabled, track, timing, up-next
curl -s http://127.0.0.1:8765/health                 # telemetry diagnostics
curl -s -X POST -H 'Content-Type: application/json' \
     -d '{"enabled": false}' http://127.0.0.1:8765/control
```

The `enabled` flag in `/status` and `/health` matches the bar icon.

## What she says

- **Intro** every `ANNOUNCE_EVERY_N_TRACKS`, preferring a scheduled `TRACK_OUTRO`
  in the final `OUTRO_TRIGGER_SECONDS`, else a start-of-track intro.
- **Taste judgments** (`TASTE_JUDGMENTS=true`): on a song change she reacts to
  the jump from the previous track, cheeky and warm, after
  `TASTE_COOLDOWN_SECONDS`.
- One or two short sentences, under 30 words, plain spoken English.
- Ollama first (`OLLAMA_URL`, `OLLAMA_MODEL`, default `Inkling-2-Mini`), then a
  pre-written fallback pool. **Every fallback prints a stdout warning** with the
  HTTP status or Ollama error. Set `OLLAMA_MODEL` to a model you pulled.
- A `chime.wav` stinger plus FM mastering; Firefox is ducked to
  `DUCK_VOLUME_PERCENT` and always restored (also on SIGINT/SIGTERM).
- Every line she speaks fires a desktop notification (app `DJ Ruby`, title
  `DJ Ruby`, her exact words, her face `assets/dj-ruby.png`, 8 s;
  `NOTIFICATIONS_ENABLED=false` to silence; failures never break audio). The
  sign-off easter egg posts `DJ Ruby signs off`.

## Automix

`AUTOMIX_ENABLED=true` (default). At the end of every track she records the
last `AUTOMIX_TAIL_SECONDS` (6 s) of the outgoing audio from Firefox's sink,
and when the next track starts she layers it over the first
`AUTOMIX_OVERLAP_SECONDS` (5 s), filtered (`AUTOMIX_LOWPASS_HZ`) and faded,
at `AUTOMIX_LEVEL_PERCENT`. Combined with the natural gapless transition this
sounds like Automix; scheduled spoken intros/outros take priority over the
music blend. Needs `pw-record` + `ffmpeg`. A blend is skipped silently if the
tail can't be captured or the next track isn't the one we predicted.

```bash
AUTOMIX_ENABLED=false systemctl --user restart dj-cara.service   # hard cuts
```

## Config (`.env`)

Everything is optional; see `.env.example`. Highlights:
`ANNOUNCE_EVERY_N_TRACKS`, `OUTRO_TRIGGER_SECONDS`, `TASTE_JUDGMENTS`,
`TASTE_COOLDOWN_SECONDS`, `AUTOMIX_*`, `DUCK_VOLUME_PERCENT`,
`NORMAL_VOLUME_PERCENT`, `NOTIFICATIONS_ENABLED`, `WS_HOST`/`WS_PORT`, `PIPER_BIN`, `PIPER_MODEL`.

## Ollama brain

Currently `OLLAMA_MODEL=Inkling-2-Mini`, which isn't pulled, so she runs on
fallback copy. A small local model makes her roasts sharper:

```bash
ollama pull llama3.2:3b        # ~2 GB, CPU-friendly on 32 GB RAM
# in .env: OLLAMA_MODEL=llama3.2:3b
systemctl --user restart dj-cara.service
```

`ollama pull` needs your say-so; setup never pulls anything.

## Troubleshooting

```bash
systemctl --user status dj-cara.service
journalctl --user -u dj-cara.service -f
tail -f ~/.local/state/dj-cara/dj-cara.log
curl -s http://127.0.0.1:8765/health        # telemetry? title/artist/position/duration
./run_dj.sh --dry-run                        # events + copy, no audio
./run_dj.sh --test-voice                     # one announcement, duck + restore
```

- Only ever `kill -9` stale `src.main` processes; systemd restarts are cleaner.
- Firefox stuck quiet? `pactl set-sink-input-volume <id> 100%`, or restart the service.


## Art
 — her DJ image; app icon .
