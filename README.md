# DJ Ruby

Local-first Apple Music radio host for Firefox. An online Edge voice with an
American Piper fallback, an optional
Ollama brain, and a synthesized stinger announce every N tracks, roast your
music taste, and blend songs together like Apple Music Automix. Nothing needs
the internet; nothing leaves your machine.

## Voice and outage notifications

- **Preferred voice is the online Edge voice** (`VOICE_ENGINE=edge` in
  `~/.config/voice-assistant/voice.conf`), default `en-US-EmmaMultilingualNeural`
  — native US English, bright and cute. DJ Ruby writes **American** English:
  the system prompt forbids UK slang and spellings, and `americanize()` in
  `src/dj_brain.py` swaps stray British-isms ("mate", "brilliant", "cheers",
  "innit", "bloody", "favourite", ...) in both the spoken line and the
  notification copy.
- **Edge binary resolution:** `DJ_EDGE_TTS_BIN` → `PATH` → `~/.local/bin/edge-tts`
  → `/usr/local/bin` / `/usr/bin` → `python -m edge_tts`. systemd user services
  start with `PATH=/usr/local/bin:/usr/bin`, which used to hide
  `~/.local/bin/edge-tts` and silently force the Piper fallback; `dj-cara.service`
  now sets `Environment=PATH=/home/josephs/.local/bin:/usr/local/bin:/usr/bin`.
- **Fallback Piper voice is American too:** `en_US-amy-medium`
  (`~/.local/share/piper/en_US-amy-medium.onnx`) replaces British Cori.
- **Popups, not silence:** if the online voice fails, a **Ruby AI** notification
  says the online voice is down and names the reason. If the Ollama model is
  unreachable (offline pre-written lines on air), a **Ruby AI** notification says
  the online DJ model is down. Both are throttled to once per 5 minutes. Logs:
  `~/.local/state/dj-cara/dj-cara.log`.

**Sidra supported too.** If you play Apple Music in
[Sidra](https://github.com/wimpysworld/sidra), DJ Ruby reads currently
playing title/artist/album + position/duration, reads the real **up-next**
track from Sidra's MPRIS track list, receives track/pause/resume/outro events,
and **ducks, restores, and Automix-records Sidra** instead of Firefox. No
userscript needed for Sidra. (Sidra exposes track metadata but not a lyrics
or full queue-facts API; unavailable data stays blank.)

## Setup

```bash
./setup.sh        # checks deps (never uses sudo), creates .venv, installs dj-cara.service
# install userscript/apple_music_bridge.user.js in Violentmonkey, reload Apple Music
systemctl --user enable --now dj-cara.service
```

Without systemd, `./run_dj.sh` runs the daemon in the foreground (and appends
to `~/.local/state/dj-cara/dj-cara.log`).

## The Omarchy bar toggle

Plugin `josephs.dj-ruby` (in `~/.config/omarchy/plugins/josephs.dj-ruby/`)
adds her face as a toggle icon next to the screen-recording / stay-awake indicators in **centerBegin**:

```bash
omarchy plugin enable josephs.dj-ruby right
omarchy bar put josephs.dj-ruby --section centerBegin --index 1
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
  the jump from the previous track after `TASTE_COOLDOWN_SECONDS`.
- **Roast intensity** (`ROAST_INTENSITY`, 0–100, default 70): 0 is gentle
  ribbing, 60+ turns taste/skip lines into real roasts, 86+ is brutal
  roast-comedy. Aimed at the song and the taste jump only — never the person,
  their looks, family, or health, and she never invents private details.
- **Affection** (`DJ_AFFECTION`: `none` | `friendly` | `warm` | `loving`,
  default `loving`): how warm she is toward you on air. `loving` adds pet
  names, compliments, and a clear "I adore you" energy without turning
  saccharine or clingy.
- **Names are never phoneticized on screen.** She says what she is about to
  say; the notification and the app keep the real spelling (`Si Antes Te
  Hubiera Conocido by Karol G`, not a respelling). A small set of
  hand-checked `PRONUNCIATION_OVERRIDES` (Despacito, Bésame Mucho, Shakira,
  Bad Bunny, …) affects speech only, and the song-info model is never asked
  for phonetics.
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

## Suggestion scorekeeper

**Suggestion mode** (`DJ_SUGGESTION_MODE`, default off; app dropdown
**Suggest a song** → "Only when I ask" / "After every track"; one-shot button
**Suggest Blend**; action `suggest_blend`):

- **On request (default):** she suggests only when you press **Suggest
  Blend**, or ask out loud — "Ruby, suggest a song", "what should I play",
  "recommend a track", "what would go well next". The voice path posts
  `{"action":"suggest"}` to the daemon's loopback `/control`, and she speaks
  the pick herself; `ruby-dj.py suggest` does the same from a terminal
  (`ruby-dj.py auto_suggest on|off` flips the mode).

- DJ Ruby picks **one specific real song that blends well** with the current
  track and says why. It never claims invented facts, never respells names,
  never suggests what is already playing. Writing uses the local Ollama
  model; when it can't give a confident pick, she falls back to a song from
  *your own listening history*; if there's nothing, she says so.
- On the **next song change** she checks what actually started. Song matching
  is loose on accents/punctuation, accepts extra credit ("feat.", extra
  artists), and rejects re-fires of the current track; pending suggestions
  expire after 15 minutes.
- **If you play what she picked:** she praises you. **If you don't:** she
  takes the opposite — a tease/sarcastic roast of the miss, sharper when
  **Roast intensity** is up. She never blames or insults *you*; the target
  is only whether her suggestion was heeded.
- With **After every track** selected, a new suggestion is made for the next
  track after each track change (and her verdict on the previous suggestion
  comes first). With **Only when I ask**, nothing is spoken until you press
  the button or ask her by voice.
- Live controls `suggestion_mode`; snapshot echo `suggestion_mode`.

## Josephs AM Autofade

**Full-song offline renderer** ("Apple-Music-style" but builds what the live
overlay can't). Render a complete seamlessly blended output from **local or
licensed audio**; nothing is invented; **Apple Music DRM can't be rendered**.

**Multiple transitions + effects**
- `TRANSITION_STYLES` per boundary: `equal_power`, `linear`, `smooth`,
  `quick`, `slow`, `warm`, `sharp`, `dream`, `cutfade`, `fadeback`;
  `transition_style="mixed"` rotates; explicit `transitions=[...]` cycles
  your chosen list; per-boundary `overlap_scale`; invalid styles fall back to
  `equal_power`. `equal_power=false` + no explicit styles selects `linear`.
- `TRACK_EFFECTS` per song: `warm`, `bright`, `bass_boost`, `vocal_boost`,
  `clarity`, `lofi`, `echo`, `reverb`, `chorus`, `flanger`, `vibrato`,
  `tremolo`, `phaser`, `wide`, `nightcore`, `slowed`; `effects=[...]`;
  `effect_mode`: `rotate`, `round_robin`, `all`, `per_song`, `random`,
  `none`; `effect_mode="all"` chains every chosen effect per track.
- **App `Josephs AM Autofade FX`:** renders Mix A + Mix B with
  `transitions` = equal_power/warm/quick/slow/dream/smooth,
  `effects` = warm/bass_boost/echo/vocal_boost/clarity/wide, `effect_mode`
  = rotate, output `~/Music/DJ Ruby/Autofade/josephs_am_autofade_fx.m4a`.
- App `Josephs AM Autofade` remains plain equal-power. CLI adds
  `--transitions`, `--transition-style`, `--effects`, `--effect-mode`.

- **CLI:** `python -m src.josephs_am_autofade a.m4a b.m4a c.m4a out.m4a`
  (`--overlap`, `--no-silence-trim`, `--no-tempo-match`; output `.m4a`/`.mp3`;
  unreadable + unsupported + empty files are **skipped with reasons**, never
  replaced).
- **API:** `render_josephs_am_autofade(sources, output, AmAutofadeOptions(...))`.
- **DJ app button `Josephs AM Autofade`:** renders `Mix A` + `Mix B` local
  files (accepts any mix of `AUDIO_EXTENSIONS`); control action
  `josephs_am_autofade` with `sources`, `output`, `overlap_seconds`,
  `silence_trim`, `tempo_match`, `equal_power`, `adaptive_overlap`,
  `transition_style`, `transitions`, `effects`, `effect_mode`.
- **What it adds over live Automix:**
  - per-track **leading + trailing silence trim** + live `automix_silence_trim`;
  - **true full-song equal-power crossfades** at boundaries
    (`acrossfade c1=qsin c2=iqsin`; `equal_power`); not limited to a
    pre-captured N-second tail;
  - **safe boundary splicing** at trimmed song edges; conservative overlap
    clamping to per-side duration; per-boundary **adaptive overlap**
    (BPM-derived phrase length when tempo known, else `overlap_seconds`;
    clamped; `overlap_seconds`, default 5).
  - **BPM detection per track** (local onset estimate; `None` when unknown;
    can misread rhythmless audio; no external invention); optional **tempo
    match** towards median BPM; `atempo`, pitch-preserving, rate clamped
    0.75–1.5; per-track skipped when BPM unknown.
- **Still not possible:** extracting DRM Apple Music audio; mid-song phrase
  scanning/splicing at lyric boundaries; choosing exact vocal-safe splice
  points without honest analysis; making a source louder without re-mixing;
  playing output back; true real-time blend inside Sidra. We do **not** call
  anything vocal-scanned; vocal-aware live mode only checks intro/outro
  energy windows. Underlying sources must already exist locally.

## Automix

DJ Ruby live-stream overlay: recorder tail + incoming + equal-power + trim.
(See `Josephs AM Autofade` above for full-song rendering.)

`AUTOMIX_ENABLED=true` (default). At the end of every track she records the
last `AUTOMIX_TAIL_SECONDS` (6 s) of the outgoing audio from Firefox's sink,
and checks that playback starts the track she saw in the queue. She fades the
captured tail out while bringing the incoming song up to normal volume over
`AUTOMIX_OVERLAP_SECONDS` (5 s). The outgoing tail uses
`AUTOMIX_LOWPASS_HZ` and `AUTOMIX_LEVEL_PERCENT`. Scheduled spoken transitions
take priority. AutoMix uses `pw-record`, `pw-play`, `ffmpeg`, and `pactl`.
If the tail capture fails or the queue changes, playback continues normally.

**Apple-Music-style polish**
- **Equal-power crossfade:** outgoing tail `qsin` fade-out + incoming
  sinusoidal volume ramp + rendered `iqsin` lead-in; 24-step smooth curve,
  symmetric with tail fade-out; level-adjusted + low-passed tail.
- **Silence trim** (`AUTOMIX_SILENCE_TRIM`, default on; app switch): drops
  trailing silence (0.15 s pause, -45 dB threshold) from the captured tail
  before the fade; applies only to DJ Ruby's injected blend, not your
  player's track boundaries.
- **Track matching:** verified current + up-next (Firefox, **Sidra** track
  list, Spotify/VLC/MPRIS), queue-end guard, verified `expected` next track,
  currently-playing check, re-fire check; scheduled DJ lines take priority.
- **Tempo match** (app / `match_tempo` / `set_tempo`, rate clamped 0.75–1.5
  pitch-preserving; needs player support + BPM; *Sidra* MPRIS has no tempo
  control) + **vocal-aware cue windows**; spoken transitions aren't talked
  over.

Apple Music/Sidra itself may have native Automix; DJ Ruby's blend is an
additional overlay. **Cannot** control track boundaries inside Sidra, pick
in-song splice points, or extract DRM streams; if the underlying player
already blends, DJ Ruby's overlay applies only at boundaries it sees.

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
