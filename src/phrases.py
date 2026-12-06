"""A persistent book of on-air phrases.

Picks a random line from a named list, remembers the last one used, and never
repeats it consecutively. The book lives in ``assets/phrases.json``; history is
persisted in ``<state_dir>/phrases-used.json`` so restarts don't reset you to
the same line.
"""

from __future__ import annotations

import json
import random
from pathlib import Path


class PhraseBook:
    def __init__(
        self,
        data_path: Path,
        state_path: Path,
        fallback: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self.data_path = data_path
        self.state_path = state_path
        self.fallback = fallback or {}
        self._lists: dict[str, list[str]] = {}

    def reload(self) -> None:
        lists: dict[str, list[str]] = {}
        try:
            raw = json.loads(self.data_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        if isinstance(raw, dict):
            for name, value in raw.items():
                if isinstance(value, list):
                    lines = [
                        line.strip()
                        for line in value
                        if isinstance(line, str) and line.strip()
                    ]
                    if lines:
                        lists[name] = lines
        for name, value in self.fallback.items():
            if name not in lists:
                lists[name] = [line for line in value if line.strip()]
        self._lists = lists

    def phrases(self, list_name: str) -> list[str]:
        if not self._lists:
            self.reload()
        return list(self._lists.get(list_name, []))

    def pick(self, list_name: str, rng: random.Random | None = None) -> str:
        phrases = self.phrases(list_name)
        if not phrases:
            return ""
        chooser = rng or random
        state = self._load_state()
        last = state.get(list_name)
        # Never say the same line twice in a row; reset when the book is spent.
        remaining = [line for line in phrases if line != last]
        pool = remaining or phrases
        choice = chooser.choice(pool)
        state[list_name] = choice
        self._save_state(state)
        return choice

    def _load_state(self) -> dict[str, str]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _save_state(self, state: dict[str, str]) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(
                json.dumps(state, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
