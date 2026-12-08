"""Prompts: loading the deck and picking the prompt for a round."""

from __future__ import annotations

import logging
import random
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

import yaml

log = logging.getLogger(__name__)
PACKAGE = "gaminator.games.zingers"
PROMPT_LIMIT = 80
FALLBACK = (
    "A terrible name for a boat",
    "The worst thing to say at a job interview",
    "Something you should never do in an elevator",
)


@dataclass(frozen=True)
class Prompt:
    text: str
    nsfw: bool = False


def load_prompts(path: str | Path | None) -> list[Prompt]:
    """Load ``prompts:`` from a YAML file; fall back to the packaged deck, then a built-in few."""
    if path:
        candidate = Path(path)
        if candidate.exists():
            try:
                prompts = _parse(yaml.safe_load(candidate.read_text()), str(path))
            except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
                log.warning("zingers: could not read %s: %s", path, e)
                prompts = []
            if prompts:
                return prompts
    try:
        packaged = files(PACKAGE).joinpath("prompts.yaml").read_text()
    except (FileNotFoundError, OSError):
        return _fallback()
    return _parse(yaml.safe_load(packaged), "the packaged prompts") or _fallback()


def _fallback() -> list[Prompt]:
    return [Prompt(text) for text in FALLBACK]


def _entry(item) -> Prompt | None:
    """One deck entry as a prompt, or None when it is not valid."""
    nsfw = False
    if isinstance(item, dict):
        nsfw = item.get("nsfw", False)
        item = item.get("text")
    if not isinstance(item, str) or not isinstance(nsfw, bool):
        return None
    text = " ".join(item.split())
    if not 0 < len(text) <= PROMPT_LIMIT:
        return None
    return Prompt(text, nsfw)


def _parse(data, source: str) -> list[Prompt]:
    items = data.get("prompts") if isinstance(data, dict) else data
    seen: set[str] = set()
    out: list[Prompt] = []
    skipped = 0
    for item in items if isinstance(items, list) else []:
        prompt = _entry(item)
        if prompt is None:
            skipped += 1
            continue
        if prompt.text.lower() not in seen:
            seen.add(prompt.text.lower())
            out.append(prompt)
    if skipped:
        log.warning(
            "zingers: skipped %d invalid prompts in %s (each needs text of at most %d "
            "characters, and nsfw, when given, must be true or false)",
            skipped,
            source,
            PROMPT_LIMIT,
        )
    return out


def pick_prompt(
    prompts: Sequence[Prompt], rng: random.Random, used: set[str], clean_only: bool
) -> str:
    """The prompt for the next round: one this game has not seen when there is one.

    A clean game deals only clean prompts. When the deck has none for it, it deals from the
    built-in clean few, so there is always a prompt.
    """
    candidates = [p.text for p in prompts if not (clean_only and p.nsfw)]
    if not candidates:
        candidates = list(FALLBACK)
    fresh = [text for text in candidates if text not in used]
    return rng.choice(fresh or candidates)
