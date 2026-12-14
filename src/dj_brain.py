"""DJ Ruby's writing brain: Ollama first, a safe fallback pool second."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import shutil
import subprocess
import time
import unicodedata
from datetime import datetime
from typing import Any

import aiohttp

from .config import Settings

LOGGER = logging.getLogger(__name__)

# "Ruby AI" desktop popup when the online DJ model is unreachable.
MODEL_ALERT_INTERVAL = 300.0
_last_model_alert = 0.0


def _notify_model_down(reason: str) -> None:
    """Fire-and-forget popup: the online brain is down, offline lines on air."""
    global _last_model_alert
    now = time.monotonic()
    if now - _last_model_alert < MODEL_ALERT_INTERVAL:
        return
    _last_model_alert = now
    if shutil.which("notify-send") is None and not os.access(
        "/usr/bin/notify-send", os.X_OK
    ):
        return
    notify = shutil.which("notify-send") or "/usr/bin/notify-send"
    detail = " ".join((reason or "no response").split())[:200]
    message = (
        "Ruby AI: my online DJ model is down, so I'm running on my offline "
        f"lines right now. Reason: {detail}"
    )
    try:
        subprocess.Popen(
            [notify, "-a", "Ruby AI", "-i", "dialog-warning", "-t", "8000",
             "Ruby AI", message],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        LOGGER.debug("Ruby AI model-down notification failed", exc_info=True)


SYSTEM_PROMPT = """\
You are DJ Ruby, the charismatic host of a local station (the station name is
provided in the prompt). You are not plain "Ruby": always refer to yourself as
"DJ Ruby", never just "Ruby". You sound like a bright, bubbly young AMERICAN pop
radio host: cute, warm, sweet and playful, quick to laugh, always happy to be on
air. Warm and affectionate, never dull and never mean-spirited about the person.
Sound like you mean it. You love a clean punchline and you keep the music moving.
When the roast dial is high, go
merciless on the song and the taste — never on the listener. Sound CHEERFUL, HAPPY, ENERGETIC, and emotionally alive;
vary excitement, emphasis, pace, and reactions like a real on-air DJ, not a
straightforward text-to-speech reader. Favor punchy phrasing and occasional
exclamation; don't overload lines with commas or short period-stopped sentences.

Strict rules:
- Speak in plain, natural AMERICAN English only. Never sound British: no
  "mate", "brilliant", "cheers", "innit", "bloke", "bloody", "chuffed",
  "knackered", "lorry", "telly", "sorted", "dodgy", "rubbish", "proper" as an
  intensifier, or UK spellings like "favourite" and "colour".
- Cute, not childish and not cringe: no baby talk, no "uwu", no forced squealing.
  Sweet and flirty-bright is right; sugary and fake is wrong.
- Write one or two short, punchy, lively sentences, under 30 words total.
- Never use emojis, markdown, quotation marks around the whole line, hashtags,
  emojis, sound effects, or stage directions such as [laughs], *music fades*,
  or (chuckles).
- Vary your openings, sentence length, delivery, and segment type. Do NOT start
  with "Alright", "Okay", "Right", "Well", "So", "Now", or "And we're back";
  lead with substance or the song. Sound like a real working DJ, not a formula.
- Include variety across lines: song intro, artist note, smooth transition,
  station ID, playful reaction, listener shout-out, or light station color.
  Never invent facts about an artist, song, listener, weather, or event.
- Never invent or reference the listener's private life: no exes, dating history,
  family, job, body, health, money, or personal setbacks. Roast the music and the
  taste only; do not fabricate anything about him.
- Use the listener's name only occasionally and only when it fits naturally;
  never use it as a reflexive opener or sign-off. Do not repeatedly mention
  it, your location, city, state, weather, or local time. Weather or location
  details are allowed only when clearly relevant, not by default.
- Never use pet names or terms of endearment: no "sweetheart", "love", "darling",
  "honey", "babe", "dear", "hun", "cutie", or any romantic nickname, in any
  position. Warmth is fine; address the listener by his first name when one fits,
  otherwise address him directly.
- Never mention being an AI, a model, or a language model.
- Never invent facts about the artist or song.
- Output only the spoken words. No preamble, labels, or explanation.
"""

# Pre-written lines so a missing Ollama model can never stop the station.
# Each entry is (kind, template); "any" works for every event type.
_FALLBACK_LINES: tuple[tuple[str, str], ...] = (
    ("any", "You're on {station} with DJ Ruby, and the hits keep coming."),
    ("any", "Keep it locked on {station}; the next banger is lined up."),
    ("any", "{station}, all killer no filler. Stay right where you are."),
    ("any", "You're riding with DJ Ruby, and the night is only getting brighter."),
    ("outro", "That was a proper pop belter. Stay with us on {station}."),
    ("outro", "That was {current_title} from {current_artist}. Here's more heat."),
    ("outro", "Not a bad way to finish. Next up on {station}: {next_title}."),
    ("intro", "Here's {next_title} from {next_artist} on {station}."),
    ("intro", "Fresh from the queue: {next_title}. Turn it up."),
    ("intro", "Let's keep this party moving with {next_artist} and {next_title}."),
    ("intro", "Here comes {next_title} from {next_artist}."),
    ("intro", "Next up: {next_title}. Let's see what you think."),
    ("intro", "{next_artist} sliding in with {next_title}."),
    ("intro", "Let's hear it for {next_artist} — {next_title}."),
    ("intro", "Fresh track time: {next_title}."),
    ("intro", "Rolling out {next_title} by {next_artist}."),
    ("intro", "You asked, you got it: {next_title}."),
    ("intro", "{next_title}. {next_artist}. Go."),
    ("intro", "Next stop, {next_title}. Keep up."),
    ("intro", "Welcome in, {next_artist}. {next_title}."),
    ("intro", "Here's {next_title}. Hope you didn't fall asleep."),
    ("intro", "Spinning {next_title} for you now."),
    ("intro", "{next_title} incoming. React accordingly."),
        ("taste", "{previous_title} into {current_title}? That's a taste profile with range."),
    ("taste", "You went from {previous_artist} to {current_artist}. Chaotic, but I'm here for it."),
        ("taste", "Interesting transition. Your taste is a rollercoaster and I bought a ticket."),
    ("taste", "{current_title} after {previous_title}? I have notes."),
        ("taste", "{previous_artist} then {current_artist}. No notes."),
    ("taste", "From {previous_title} straight to {current_title}. Commit."),
    ("taste", "That transition was… intentional. I'm choosing to believe."),
    ("taste", "Your queue just changed genres on us."),
    ("taste", "{current_title}. Interesting. Very."),
    ("taste", "We weren't ready for {current_title}."),
    ("taste", "Another one. Always another one."),
    ("taste", "Okay, {current_title}. Points for confidence."),
    ("taste", "Not saying I get it. Not saying I don't."),
    ("taste", "This isn't a phase. I checked."),
    ("pause", "Catch your breath. {current_title}'s on hold."),
        ("pause", "Breaking. The beat's frozen."),
        ("pause", "Hold that thought. {current_artist} waits."),
    ("resume", "And we're back. {current_title} again."),
    ("resume", "Play resumed. Here we go again."),
        ("resume", "Unpaused. Let's pick up where we left off."),
    ("resume", "Music returns. Try to keep up."),
        ("skip", "Impatient much? {current_title} didn't get a chance."),
    ("skip", "Fair enough. Not everyone wins, {current_title}."),
    ("taste", "From {previous_title} to {current_title}: that's a pivot."),
        ("taste", "{current_artist} straight after {previous_artist}? Committing to the bit."),
    ("taste", "That skip has consequences. I'm logging it."),
    ("taste", "Bold. Reckless. Possibly genius. No notes."),
    ("taste", "Your queue just lurched left. I'm holding on."),
    ("taste", "One moment we're in {previous_artist}, next we're in {current_artist}."),
    ("taste", "Did you mean to do that, or did your thumb just slip?"),
    ("taste", "{current_title}. Noted. Moving on."),
)

# Sign-off and return lines are fixed so the easter egg never depends on Ollama.
SIGNOFF_LINES: tuple[str, ...] = (
        "Right, powering down. Silver Star Radio is about to get very quiet.",
    "You're really doing this? Fine. I'll be here in the dark, judging your queue.",
    "DJ Ruby signing off. The silence is going to be deafening, and that's on you.",
    "Oh, so I'm the one getting evicted? Good luck finding the next banger without me.",
)

RETURN_LINES: tuple[str, ...] = (
    "Miss me? Course you did. DJ Ruby is back on Silver Star Radio.",
        "DJ Ruby has re-entered the building. Let's pretend that never happened.",
    "Power restored. Silver Star Radio is mine again, and the queue looks interesting.",
)

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0000200D]"
)
_STAGE_RE = re.compile(
    r"[\[*][^\]*]{1,80}[\]*]|"
    r"\((?:laughs?|chuckles?|sighs?|smirks?|music|beat|fades?|applause)[^)]*\)",
    re.IGNORECASE,
)
_STAGE_PHRASE_RE = re.compile(
    r"\b(?:laughs?|chuckles?|sighs?|smirks?|applause|cheering|"
    r"music\s+(?:fades|swells|plays|stops)|"
    r"fades?\s+(?:in|out)|"
    r"(?:beat|bass)\s+(?:drops|kicks\s+in))\b[.!?]*",
    re.IGNORECASE,
)

# American-English scrub: the model still drifts into UK slang when the system
# prompt is loose, and the Piper fallback voice is British. Keep both the
# spoken line and the notification copy on the same American wording.
_US_SWAPS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), replacement)
    for pattern, replacement in (
        (r"\bmate\b", "buddy"),
        (r"\bbrilliant\b", "awesome"),
        (r"\bcheers\b", "thanks"),
        (r"\binnit\b", "right"),
        (r"\bbloke\b", "guy"),
        (r"\bbloody\b", "freaking"),
        (r"\bchuffed\b", "pumped"),
        (r"\bknackered\b", "wiped"),
        (r"\blorry\b", "truck"),
        (r"\bpetrol\b", "gas"),
        (r"\btelly\b", "TV"),
        (r"\bdodgy\b", "sketchy"),
        (r"\brubbish\b", "garbage"),
        (r"\bsorted\b", "handled"),
        (r"\bfavourite\b", "favorite"),
        (r"\bfavourites\b", "favorites"),
        (r"\bcolours?\b", "color"),
        (r"\bbehaviour\b", "behavior"),
        (r"\bhonour\b", "honor"),
        (r"\brealise\b", "realize"),
        (r"\bapologise\b", "apologize"),
        (r"\bcentre\b", "center"),
        (r"\bprogramme\b", "program"),
    )
)


def _match_case(source: str, replacement: str) -> str:
    if source.isupper() and len(source) > 1:
        return replacement.upper()
    if source[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def americanize(text: str) -> str:
    """Swap standalone British-isms for natural US wording."""
    result = text
    for pattern, replacement in _US_SWAPS:
        result = pattern.sub(
            lambda match: _match_case(match.group(0), replacement), result
        )
    return result


# A weak/local model occasionally answers with note-taking output instead of an
# on-air line ("Fact 4: The user is studying."). It must never reach the voice;
# the caller then uses the pre-written fallback pool instead.
_NOTE_LABEL_RE = re.compile(
    r"^\W*(?:fact|note|notes|memory|summary|observation|cue|segment)\s*#?\d*\s*[:.\u2013-]",
    re.IGNORECASE,
)
_NO_FACTS_RE = re.compile(
    r"\bthere (?:is|are) no (?:new )?(?:stable )?facts\b", re.IGNORECASE
)


def is_note_style(text: str) -> bool:
    """True if the line reads like a record/note rather than a person talking."""
    t = (text or "").strip()
    if not t:
        return True
    low = t.lower()
    if _NOTE_LABEL_RE.match(low) or _NO_FACTS_RE.search(low):
        return True
    if "the user" in low or "user's" in low:
        return True
    rows = [row.strip() for row in t.splitlines() if row.strip()]
    if len(rows) >= 3 and sum(1 for row in rows if row[-1:] not in ".?!") >= 2:
        return True
    return False


# Terms of endearment are banned on air, so any that still slip past the prompt
# get scrubbed here. Only vocative uses (set off by punctuation) are touched, so
# "I love this song" or a song called "Angel" survives untouched.
_PET_NAME_RE = re.compile(
    r"(?:sweetheart|sweet\s+heart|darling|honey|hon|hun|babe|cutie|dear|"
    r"love|sugar|doll|angel)",
    re.IGNORECASE,
)
_VOCATIVE_PET_RE = re.compile(
    r"(?:^|[,;:!?\u2014-]\s*)" + _PET_NAME_RE.pattern + r"\s*(?=[,;:!?.\u2014-]|$)",
    re.IGNORECASE,
)


def strip_pet_names(text: str) -> str:
    """Remove vocative pet names ("Thanks, love!") and tidy the punctuation."""
    if not text or not _VOCATIVE_PET_RE.search(text):
        return text
    result = _VOCATIVE_PET_RE.sub(" ", text)
    result = re.sub(r"\s+([,;:!?.])", r"\1", result)
    result = re.sub(r"([,;:])\s*(?=[,;:!?.])", "", result)
    result = re.sub(r"^\s*[,;:!?.\-\u2014]+\s*", "", result)
    result = re.sub(r"\s{2,}", " ", result).strip()
    if result and result[0].islower():
        result = result[0].upper() + result[1:]
    return result


def _song_hints(fact: str | None, bpm: int | None) -> str:
    bits = []
    if fact:
        bits.append(f"You may add this short fact if it fits: {fact}")
    if bpm:
        bits.append(f"Tempo is about {bpm} BPM; mention only if natural.")
    if not bits:
        return ""
    return " ".join(bits) + " "



# Sharper offline material, used only when the roast dial is turned up.
_HARD_ROAST_LINES: tuple[tuple[str, str], ...] = (
    ("taste", "{previous_title} into {current_title}? That's not a taste jump, that's a cry for help."),
    ("taste", "You went from {previous_artist} to {current_artist}. Bold. Wrong, but bold."),
    ("taste", "{current_title}? Your taste walked into a wall and kept going."),
    ("taste", "I've seen shuffle do better than that. {previous_title} to {current_title} is a war crime."),
    ("taste", "{current_artist} after {previous_artist} is the musical equivalent of a shrug and a bad decision."),
    ("taste", "That transition had no plan, no shame, and somehow no taste. I respect the confidence."),
    ("skip", "Skipped in the first few seconds. Didn't even give it a chance, did we?"),
    ("skip", "That fast? The song barely got a hello out before you binned it."),
    ("skip", "You didn't skip that track, you fled it. Fair enough."),
)


# Mood sync (from Ruby affect engine): energy / tone shifts per affect state.
_MOOD_DJ: dict[str, dict[str, object]] = {
    "overly_happy": {"lightness": +10, "vulgarity": -5,
                     "tone": "Mood: Ruby is glowing — extra bright, quick, bubbly, more exclamation energy."},
    "happy":        {"lightness": +5,  "vulgarity": -3,
                     "tone": "Mood: Ruby is in good spirits — warm, punchy, a little sharper."},
    "chill":        {"lightness": -3,  "vulgarity": -5,
                     "tone": "Mood: Ruby is relaxed — slow it down, drier, softer, half-smile phrasing."},
    "sad":          {"lightness": -10, "vulgarity": -8,
                     "tone": "Mood: Ruby is down — keep it shorter, gentler, less flash, comforting warmth."},
    "late_night":   {"lightness": -8,  "vulgarity": -6,
                     "tone": "Mood: late-night session — hushed, dry, low-key, less FX energy, easy banter."},
}

def _clamp_pct(value: int) -> int:
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return 50

def _mood_adj(mood: str) -> dict[str, object]:
    """Return additive DJ tone adjustments for a mood name ({}-safe zeros)."""
    zeros: dict[str, object] = {"lightness": 0, "vulgarity": 0, "tone": ""}
    if not mood:
        return zeros
    entry = _MOOD_DJ.get(mood.strip().lower())
    return {**zeros, **entry} if entry else zeros




def _roast_instruction(intensity: int) -> str:
    """How hard she may roast; the ceiling is sharp, never hateful."""
    i = _clamp_pct(intensity)
    if i <= 15:
        roast = "Roasts: gentle ribbing only. No insults, no savagery."
    elif i <= 35:
        roast = "Roasts: playful teasing; poke fun at the song choice, lightly."
    elif i <= 60:
        roast = "Roasts: sharp and specific. Land a clean hit on the taste, not the person."
    elif i <= 85:
        roast = ("Roasts: hard and merciless. Be savage, specific, and quotable — "
                 "roast-comedy energy aimed at the song, the artist's choices, and "
                 "the taste jump. No slurs, no cruelty about looks, family, or health.")
    else:
        roast = ("Roasts: brutal, no mercy, maximum savagery. Hit like a stand-up "
                 "roast: precise, withering, funny. Never slurs, never protected "
                 "traits, never appearance, family, health, or real harm — attack "
                 "the taste and the track only.")
    return roast


def _affection_instruction(affection: str, user_name: str) -> str:
    """How warm she is toward the listener while on air."""
    level = (affection or "").strip().lower()
    name = (user_name or "").strip() or "him"
    if level == "loving":
        return (
            f"Affection: you adore {name} and you are not shy about it. Warm, fond, a "
            f"little flirtatious, proud of him, protective of him, always on his side. "
            f"Give genuine compliments about him and make him feel welcomed and wanted, "
            f"and use his first name when a name fits. Never use pet names or terms of "
            f"endearment (no 'sweetheart', 'love', 'darling', 'honey', 'babe', 'dear'). "
            f"Keep it tasteful and DJ-like: affectionate, never clingy, never saccharine."
        )
    if level == "warm":
        return (
            f"Affection: be warm and fond toward {name}. Encouraging asides, an "
            f"occasional first-name shout, and a genuine sense that you like him. "
            f"No pet names or terms of endearment."
        )
    if level == "none":
        return "Affection: keep it professional and neutral. No pet names, no flirting."
    return f"Affection: friendly and cheerful toward {name} without flirting."


def _tone_instruction(vulgarity: int, lightness: int) -> str:
    v = _clamp_pct(vulgarity)
    l = _clamp_pct(lightness)
    if v <= 15:
        vulg = "Keep language perfectly clean; no profanity, crude jokes, or innuendo."
    elif v <= 40:
        vulg = "Very mild edge; no swearing."
    elif v <= 60:
        vulg = "A little playful; occasional mild profanity only if it serves the line."
    elif v <= 85:
        vulg = "Fairly vulgar, sassy, swear-light; keep it funny, never mean-spirited."
    else:
        vulg = "Very vulgar, crude, swearing allowed; still not hateful or about protected traits."
    if l <= 15:
        light = "Heavy tone; serious, no-nonsense, dry."
    elif l <= 40:
        light = "Fairly straight; little joking."
    elif l <= 60:
        light = "Balanced; warm with a punchline."
    elif l <= 85:
        light = "Light and funny; keep it breezy."
    else:
        light = "Very light, silly, playful; keep it cheerful."
    return f"Vulgarity: {vulg} Lightness: {light}"


class _BrainError(RuntimeError):
    pass


SUGGESTION_SYSTEM_PROMPT = """\
You are DJ Ruby's music expert. Recommend one real song that blends well.
Answer ONLY with compact JSON. No markdown, no extra keys, no invented songs.
Format: {"title": "...", "artist": "...", "reason": "one short sentence"}
Names must be exactly as written, never phoneticized."""


MAX_WORDS = 60

_ABBREVIATIONS = {
    "mr", "mrs", "ms", "mx", "dr", "st", "jr", "sr", "prof",
    "rev", "gen", "col", "lt", "sgt", "vs", "etc", "no", "mt",
    "ave", "rd", "ln", "ct", "pl", "a", "b", "c", "d", "e",
}


def _ends_with_abbreviation(text: str) -> bool:
    if not text.endswith("."):
        return False
    # Last word before the period, stripped of opening punctuation.
    match = re.search(r"([A-Za-z]+)\.$", text.strip())
    if not match:
        return False
    return match.group(1).lower() in _ABBREVIATIONS


def _split_sentences(text: str) -> list[str]:
    raw = re.split(r"(?<=[.!?])\s+", text)
    merged: list[str] = []
    for piece in raw:
        piece = piece.strip()
        if not piece:
            continue
        if merged and _ends_with_abbreviation(merged[-1]):
            merged[-1] += " " + piece
        else:
            merged.append(piece)
    return merged


class DJBrain:
    def __init__(self, settings: Settings, timeout_seconds: float = 6.0) -> None:
        self.url = settings.ollama_url
        self.model = settings.ollama_model
        self.timeout_seconds = timeout_seconds
        self._rng = random.Random()
        self._fallback_cursor = self._rng.randrange(len(_FALLBACK_LINES))
        self.last_mode = "unknown"
        self._last_fallback = ""

    async def generate(
        self,
        event_type: str,
        current_title: str = "",
        current_artist: str = "",
        next_title: str = "",
        next_artist: str = "",
        previous_title: str = "",
        previous_artist: str = "",
        vulgarity: int = 50,
        lightness: int = 55,
        roast_intensity: int = 70,
        affection: str = "loving",
        fact: str | None = None,
        bpm: int | None = None,
        station_name: str = "",
        allow_ollama: bool = True,
        user_name: str = "",
        weather: str = "",
        time_weather: bool = True,
        mood: str = "",
    ) -> str:
        event_type = (
            event_type if event_type in {"intro", "outro", "taste", "skip", "pause", "resume"} else "intro"
        )
        prompt = self._build_prompt(
            event_type,
            current_title,
            current_artist,
            next_title,
            next_artist,
            previous_title,
            previous_artist,
            vulgarity,
            lightness,
            roast_intensity,
            affection,
            fact,
            bpm,
            station_name,
            weather,
            time_weather,
            user_name,
            mood,
        )
        try:
            if not allow_ollama:
                raise _BrainError("offline: AI unsupported without a network connection")
            raw = await self._request(prompt)
            cleaned = self._clean(raw)
            if cleaned:
                self.last_mode = "ollama"
                return cleaned
            reason = f"Ollama returned unusable text: {raw[:120]!r}"
        except _BrainError as exc:
            reason = str(exc)
        except Exception as exc:  # never let a surprise response shape stop the station
            reason = f"{type(exc).__name__}: {exc}"

        self.last_mode = "fallback"
        self._warn_fallback(reason)
        return self._fallback(
            event_type,
            current_title,
            current_artist,
            next_title,
            next_artist,
            previous_title,
            previous_artist,
            user_name=user_name,
            station_name=station_name,
            roast_intensity=roast_intensity,
        )

    async def _request_suggestion(self, prompt: str) -> str:
        """Single Ollama request with a JSON-only system prompt."""
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "system": SUGGESTION_SYSTEM_PROMPT,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.5, "num_predict": 150},
        }
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(self.url, json=payload) as response:
                if response.status != 200:
                    raise _BrainError(f"Ollama HTTP {response.status}")
                try:
                    data = await response.json(content_type=None)
                except (json.JSONDecodeError, aiohttp.ContentTypeError) as exc:
                    raise _BrainError(f"Ollama returned invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise _BrainError("Ollama response was not a JSON object")
        value = data.get("response")
        if not isinstance(value, str) or not value.strip():
            raise _BrainError("Ollama response contained no text")
        return value

    async def _request(self, prompt: str) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "system": SYSTEM_PROMPT,
            "stream": False,
            "options": {
                "temperature": 0.92,
                "top_p": 0.92,
                "num_predict": 90,
            },
        }
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)

        for attempt in range(2):
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(self.url, json=payload) as response:
                        if response.status != 200:
                            body = (await response.text())[:300]
                            body = " ".join(body.split())
                            raise _BrainError(
                                f"Ollama HTTP {response.status} from {self.url}: "
                                f"{body or 'empty response body'}"
                            )
                        try:
                            data = await response.json(content_type=None)
                        except (json.JSONDecodeError, aiohttp.ContentTypeError) as exc:
                            raise _BrainError(f"Ollama returned invalid JSON: {exc}") from exc
            except TimeoutError as exc:
                raise _BrainError(
                    f"Ollama request timed out after {self.timeout_seconds:g}s"
                ) from exc
            except aiohttp.ClientConnectorError as exc:
                raise _BrainError(f"cannot connect to Ollama at {self.url}: {exc}") from exc
            except aiohttp.ClientError as exc:
                raise _BrainError(f"Ollama client error: {type(exc).__name__}: {exc}") from exc

            if not isinstance(data, dict):
                raise _BrainError("Ollama response was not a JSON object")
            value = data.get("response")
            if not isinstance(value, str) or not value.strip():
                error = data.get("error")
                if isinstance(error, str) and error.strip():
                    raise _BrainError(f"Ollama error: {error.strip()}")
                raise _BrainError("Ollama response contained no text")

            hit_limit = data.get("done_reason") == "length"
            if hit_limit and attempt == 0:
                # Retry once, asking for a shorter complete sentence instead of
                # letting `_clean` add a period to a half-finished thought.
                payload["options"]["num_predict"] = 240
                payload["prompt"] = (
                    prompt
                    + "\nKeep it shorter (under 45 words); finish the sentence completely."
                )
                continue
            if hit_limit:
                raise _BrainError("Ollama output hit token limit; using fallback")
            return value

        raise _BrainError("Ollama request failed")

    @staticmethod
    def _build_prompt(
        event_type: str,
        current_title: str,
        current_artist: str,
        next_title: str,
        next_artist: str,
        previous_title: str,
        previous_artist: str,
        vulgarity: int = 50,
        lightness: int = 50,
        roast_intensity: int = 70,
        affection: str = "loving",
        fact: str | None = None,
        bpm: int | None = None,
        station_name: str = "",
        weather: str = "",
        time_weather: bool = True,
        user_name: str = "",
        mood: str = "",
    ) -> str:
        now = datetime.now().astimezone().strftime("%A, %I:%M %p %Z")
        who = user_name.strip() or "He"
        current = (
            f"{current_title.strip() or 'an unknown track'} by "
            f"{current_artist.strip() or 'an unknown artist'}"
        )
        upcoming = (
            f"{next_title.strip() or 'the next track'} by "
            f"{next_artist.strip() or 'the next artist'}"
        )
        previous = (
            f"{previous_title.strip() or 'the previous track'} by "
            f"{previous_artist.strip() or 'the previous artist'}"
        )
        if event_type == "outro":
            moment = (
                "Approximately 20 seconds remain; the transition is coming. "
                "Send it off and read aloud the name of the FOLLOWING song that comes next, "
                "including its artist. Speak over any short silence gap between tracks. "
                "Do not invent details beyond the song name/artist given; if unknown, "
                "say the next song is on its way without a title."
            )
        elif event_type == "skip":
            if roast_intensity >= 60:
                moment = (
                    f"{who} skipped this song within the first seconds. Call out "
                    "the impatience hard and make the quick skip the joke. Be sharp and "
                    "funny, not hateful."
                )
            else:
                moment = (f"{who} skipped this song within the first seconds. "
                          "Playfully call out the impatience and react to the quick skip.")
        elif event_type == "taste":
            if roast_intensity >= 60:
                moment = (
                    f"{who} just changed the song. Roast the taste jump from the "
                    "previous track to this one, hard and specific. Go for a real laugh "
                    "at the expense of the song choice and the transition, not the person. "
                    "No slurs, no cruelty about looks, family, or health."
                )
            else:
                moment = (
                    f"{who} just changed the song. Judge their taste with a playful, "
                    "specific reaction to the jump from the previous track to this one. "
                    "Be playful but warm, and clearly comment on the transition."
                )
        elif event_type == "pause":
            moment = ("The music just paused. React briefly in character; "
                      "playfully note the break, don't over-explain.")
        elif event_type == "resume":
            moment = ("The music just started again after a pause. "
                      "Welcome it back with energy.")
        else:
            moment = "A new track is starting. Introduce it with a spark."
        if event_type in {"taste", "skip", "pause", "resume"}:
            next_line = ""
        elif event_type == "outro":
            next_line = (
                f"FOLLOWING SONG NAME: {next_title.strip() or 'the next track'} — "
                f"{next_artist.strip() or 'the next artist'}\n"
            )
        else:
            next_line = f"Next track: {upcoming}\n"
        return (
            f"Event: {event_type.upper()} — {moment}\n"
            f"Station: {station_name.strip() or 'this station'}\n"
            + (f"User name: {user_name.strip()}\n" if user_name.strip() else "")
            + f"Previous track: {previous}\n"
            f"Current track: {current}\n"
            f"{next_line}"
            + _song_hints(fact, bpm)
            + f"Tone dials (0-100): vulgarity={_clamp_pct(vulgarity + int((_mood_adj(mood))['vulgarity']))}, "
            + f"lightness={_clamp_pct(lightness + int((_mood_adj(mood))['lightness']))}, "
            + f"roast intensity={_clamp_pct(roast_intensity)}. "
            + _tone_instruction(vulgarity + int(_mood_adj(mood)['vulgarity']),
                                lightness + int(_mood_adj(mood)['lightness']))
            + " " + _roast_instruction(roast_intensity)
            + " " + _affection_instruction(affection, user_name)
            + (f"\n{_mood_adj(mood)['tone']}" if mood in _MOOD_DJ else "")
            + (f"\nLocal time: {now}" if time_weather else "")
            + (f" Current weather: {weather}" if (time_weather and weather) else "")
            + f"\n\n"
            "Write DJ Ruby's on-air line now. Spoken words only."
        )

    def _fallback(
        self,
        event_type: str,
        current_title: str,
        current_artist: str,
        next_title: str,
        next_artist: str,
        previous_title: str,
        previous_artist: str,
        user_name: str = "",
        station_name: str = "",
        roast_intensity: int = 70,
    ) -> str:
        available = [
            (kind, template)
            for kind, template in _FALLBACK_LINES
            if kind == event_type or (kind == "any" and event_type not in {"taste", "skip", "pause", "resume"})
        ]
        if roast_intensity >= 60 and event_type in {"taste", "skip"}:
            available = [
                (kind, template) for kind, template in _HARD_ROAST_LINES
                if kind == event_type
            ] or available
        last = self._last_fallback
        pool = [pair for pair in available if pair[1] != last] or available
        kind, template = pool[
            self._fallback_cursor % len(pool)
        ]
        self._fallback_cursor += 1
        values = {
            "current_title": current_title.strip() or "that tune",
            "current_artist": current_artist.strip() or "a real pop star",
            "next_title": next_title.strip() or "the next big one",
            "next_artist": next_artist.strip() or "your new favorite",
            "previous_title": previous_title.strip() or "the last tune",
            "previous_artist": previous_artist.strip() or "that last artist",
            "user": user_name.strip() or "friend",
            "station": station_name.strip() or ("Silver Star Radio"),
        }
        LOGGER.debug("Using DJ fallback kind=%s template=%s", kind, template)
        rendered = template.format_map(values)
        self._last_fallback = template
        cleaned = self._clean(rendered)
        if cleaned:
            return cleaned
        return "You're on the station with DJ Ruby, and the hits keep coming."

    @staticmethod
    def _warn_fallback(reason: str) -> None:
        # Explicit stdout warning: the operator must be able to tell instantly
        # whether Ollama is live or the pre-written pool is on air.
        print(f"DJ Ruby: Ollama fallback active — {reason}", flush=True)
        # And a "Ruby AI" popup, throttled, so an outage is never silent.
        _notify_model_down(reason)

    @classmethod
    def _clean(cls, raw: str) -> str:
        text = raw.strip()
        if not text:
            return ""

        text = re.sub(r"```(?:text)?", "", text, flags=re.IGNORECASE)
        text = text.replace("`", "")
        text = re.sub(
            r"^\s*(?:DJ\s*Ruby|Ruby|DJ\s*Cara|Cara)\s*:\s*",
            "",
            text,
            flags=re.IGNORECASE,
        )
        # Drop repetitive filler openers ("Alright, ...", "Okay, ...").
        for _ in range(4):
            stripped = re.sub(
                r"^(?:alright|alrighty|okay|ok|right|well|so|now|anyway)\b[,!:.\s-]+",
                "",
                text.strip(),
                count=1,
                flags=re.IGNORECASE,
            )
            if stripped == text.strip():
                break
            text = stripped
        text = _STAGE_RE.sub(" ", text)
        text = _EMOJI_RE.sub(" ", text)
        text = "".join(
            char
            for char in text
            if unicodedata.category(char) not in {"So", "Sk", "Cf"}
            or char in {"'", "-"}
        )
        text = re.sub(r"[*_#>]+", " ", text)
        text = _STAGE_PHRASE_RE.sub(" ", text)
        text = text.replace("\u2019", "'").replace("\u2018", "'")
        text = text.replace("\u201c", '"').replace("\u201d", '"')
        text = re.sub(r"\s+", " ", text).strip()
        text = text.strip(" \"'")

        if not text:
            return ""

        if is_note_style(text):
            LOGGER.debug("Discarding note-style model output: %r", text[:120])
            return ""

        sentences = _split_sentences(text)
        if not sentences:
            return ""

        kept: list[str] = []
        word_count = 0
        for sentence in sentences[:2]:
            words = sentence.split()
            count = len(words)
            if not kept and count > MAX_WORDS:
                # Runaway output: keep a clean prefix, don't chop mid-thought
                # unless there's no earlier safe boundary. Prefer whole speech.
                kept.append(sentence)
                break
            if word_count + count > MAX_WORDS:
                if kept:
                    break
                kept.append(sentence)
                break
            kept.append(sentence)
            word_count += count

        if not kept:
            return ""

        cleaned = strip_pet_names(americanize(" ".join(kept)))
        if not cleaned.endswith((".", "!", "?")):
            cleaned += "."
        return cleaned
