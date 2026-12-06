# DJ Cara stingers

Any short `.wav` file placed in this directory can be chosen at random and
prepended to a DJ announcement with a 0.2-second crossfade.

- Keep stingers short (roughly 0.3–2 seconds) so they do not delay speech.
- Mono or stereo is fine; the audio engine resamples everything to 48 kHz.
- `setup.sh` generates `chime.wav` here once for testing if no chime exists.
- Delete or replace `chime.wav` if you want a different station ident.
