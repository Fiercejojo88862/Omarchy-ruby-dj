# ruby-dj

Separate Omarchy app for **Ruby DJ**'s controls. Talks to the `dj-cara.service`
daemon on loopback `127.0.0.1:8765`. Nothing leaves the machine.

Controls: master on/off (off plays her normal-voice sign-off easter egg),
Automix, taste judgments, desktop notifications, announce-every-N, plus live
now-playing / up-next. Keys: **Space** toggles, **Q** quits.

Build & install (Qt6 + qmake6 + make + a C++ compiler; nothing to download):

```sh
bin/build                 # build/ruby-dj
bin/install-local         # install to ~/.local/bin + launcher (no sudo)
bin/install               # makepkg -fsi  (needs a packaged tarball, see PKGBUILD)
```

Or run directly: `build/ruby-dj`. Requires `dj-cara.service` running
(`systemctl --user start dj-cara.service`).

## Builds with the current package

`dj-cara` already ships `ruby-dj-app`; building it needs no new packages. This
app **does not replace** the Omarchy bar widget `local.ruby-dj`; both talk to
the same daemon.

## Agent/CLI
The app is GUI-only. For scripting use the same HTTP API it uses:
`GET 127.0.0.1:8765/status`, `POST 127.0.0.1:8765/control` with
`{"enabled":bool,"automix":bool,"taste":bool,"notifications":bool,"announce_every_n_tracks":N}`.

## Disclaimer
DISCLAIMER: AI features work offline with a locally pulled Ollama model; only external BPM/trivia/weather need a network; nothing is downloaded automatically.

## Keep updated on `omarchy update`
- `hooks/ruby-dj-update.hook` (repo) → copy to
  `~/.config/omarchy/hooks/post-update.d/ruby-dj-update.hook`, `chmod +x`.
- On `omarchy update` it runs `bin/install-local`, checks the Python daemon,
  restarts `dj-cara.service`, reloads shell, and `fix-top-bar` only if bar drifted.
- Requires a local `dj_cara` checkout; **nothing new is downloaded**.
