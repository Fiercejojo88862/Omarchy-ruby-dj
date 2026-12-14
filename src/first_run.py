"""DJ Ruby's first-run introduction.

Spoken once, the first time the station is switched on after installation,
and printed by setup.sh at install time. Delete the marker file
(~/.local/state/dj-cara/first_run_done) to hear it again, or run
``python -m src.first_run --print`` to read it without the voice.
"""
from __future__ import annotations

import argparse
from pathlib import Path

MARKER_NAME = "first_run_done"


def marker_path(state_dir: Path) -> Path:
    return Path(state_dir) / MARKER_NAME


def should_introduce(state_dir: Path) -> bool:
    return not marker_path(state_dir).exists()


def mark_done(state_dir: Path) -> None:
    path = marker_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("1\n", encoding="utf-8")


def intro_text(station_name: str = "Silver Star Radio",
               announce_every: int = 2, outro_seconds: float = 20.0,
               model: str = "") -> str:
    station = (station_name or "Silver Star Radio").strip() or "Silver Star Radio"
    model_bit = (
        f" My spoken lines are written by a small language model, {model}, "
        "running locally on this machine. Nothing about your music leaves "
        "this computer to write them."
        if model else
        " My spoken lines are written by a small language model running "
        "locally on this machine. Nothing about your music leaves this "
        "computer to write them."
    )
    return (
        f"Hey there, and welcome to {station}. I'm DJ Ruby, your local radio host, "
        "and this is the first time we've been on air together, so let me walk you "
        "through how this station works. "
        "Everything runs on this machine. I watch what is playing on your desktop, "
        "through your media player, and I talk over it like a real DJ would."
        f"{model_bit} If that model is ever unreachable, I fall back to "
        "pre-written lines so the station never goes silent, and you will see a "
        "desktop popup telling you the model is down, with the reason. "
        "My voice itself is synthesized locally with Piper, or with the Edge "
        "speech voice when that is configured, and I duck your music down "
        "underneath my voice while I talk, then bring it back up when I'm done.\n\n"
        "Here is what I do while music plays. "
        f"On a schedule, every {announce_every} tracks by default, I come on air "
        "with an introduction for the song that just started, hype for the "
        "moment, or a reaction to your taste. "
        "Near the end of a track, about "
        f"{outro_seconds:.0f} seconds before it finishes, I send it off and "
        "announce the next song and its artist, so there is never dead air. "
        "If you change tracks quickly, I will roast the taste jump, "
        "specifically and by name, the song you left and the song you chose. "
        "If you skip a song in its first seconds, I will call that out too. "
        "When you pause, I react to the break, and when you press play again, "
        "I welcome the music back. "
        "Track and artist names are always read exactly as written, in their "
        "own language. I never translate them, and I never invent facts about "
        "a song, an artist, the weather, or make up anything about you. "
        "If I do not know something, I say so lightly and keep the music moving.\n\n"
        "You control the station from the DJ Ruby app window, from the bar widget, "
        "or through the control endpoint on this machine. Turning me on and off "
        "is remembered between restarts, so the station comes back exactly how "
        "you left it. "
        "There are dials you can turn. Roast intensity decides how hard I tease "
        "your song choices, from gentle ribbing up to full roast-comedy savagery "
        "aimed at the taste, never at you personally. "
        "Vulgarity and lightness tune how clean and how playful my lines are. "
        "Affection decides how warm and fond I sound toward you on air. "
        "My mood shifts with the time of day and the session, so mornings are "
        "brighter, late nights are hushed and dry, and a sad mood keeps things "
        "shorter and gentler. "
        "Suggestion mode is off by default. Turn it on, or ask me from the app, "
        "and I will recommend one specific song that blends well with what is "
        "playing. Play it, and I will praise your taste and let you know the "
        "pick landed. Skip it for something else, and I will roast you for "
        "passing on it, scaled by the roast dial. The suggestion is always "
        "framed as a recommendation, never as a fact.\n\n"
        "A few extra segments live on this station. Dual DJ breaks bring a named "
        "guest voice on air to argue a topic with me for a minute. "
        "Guess the Intro plays a short tease of an upcoming track and lets you "
        "call the song before the reveal. "
        "The On Today feature learns what you actually listen to, stored only "
        "in a local database on this machine, and can schedule a morning mix "
        "or a dedication for later. "
        "Automix blends the tail of one track into the head of the next, so "
        "transitions stay smooth instead of gapping. "
        "And the AM Autofade button in the app renders an offline crossfaded "
        "file from songs you pick, for when you want a finished mix on disk.\n\n"
        "If something sounds off, here is where to look. "
        "The journal, under the dj-cara service, is the station log: it records "
        "every announcement, every fallback, and every model error with its "
        "reason. "
        "Configuration lives in the dot-env file next to this project. "
        "Station name, your name if you want me to use it on air, how often I "
        "announce, the outro trigger, the model, and the voice paths are all "
        "there, and setup script changes preserve your values. "
        "Your dial settings are saved in the state folder and restored on "
        "start. "
        "To replay this introduction any time, delete the first-run marker "
        "file in the dj-cara state folder, or run the first-run module with "
        "the print flag. "
        "To stop me completely, switch DJ mode off from the app or the bar, "
        "or stop the service with systemctl. "
        "That is the whole station: local, listener-driven, and always ready "
        "with a line. Now, let's get some music on. You're on "
        f"{station} with DJ Ruby, and the hits keep coming."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="first_run", description=__doc__)
    parser.add_argument("--print", action="store_true",
                        help="Print the introduction text and exit.")
    args = parser.parse_args(argv)
    if args.print:
        print(intro_text())
        return 0
    parser.print_usage()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
