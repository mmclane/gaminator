"""Zingers: everyone answers the same prompt, and the group votes for the funniest answer."""

from __future__ import annotations

import logging

from ...config import Settings
from ...core.db import Database
from ...core.registry import GameSpec
from .context import KEY, ZingersContext
from .repo import ZingersRepo
from .services.prompts import load_prompts

log = logging.getLogger(__name__)


def make_context(db: Database, settings: Settings) -> ZingersContext:
    prompts = load_prompts(settings.zingers_prompts_file)
    adult = sum(p.nsfw for p in prompts)
    log.info("zingers: loaded %d clean and %d NSFW prompts", len(prompts) - adult, adult)
    return ZingersContext(repo=ZingersRepo(db), prompts=prompts)


SPEC = GameSpec(
    key=KEY,
    title="Zingers",
    emoji="⚡",
    summary=(
        "Everyone gets the same prompt and writes the funniest answer they can. The answers "
        "are shown without names, and everyone votes for the best."
    ),
    start_hint="Anyone runs `/gaminator zingers create`.",
    players="3 to 12; about 5 minutes a round",
    extensions=(
        "gaminator.games.zingers.commands",
        "gaminator.games.zingers.events",
    ),
    make_context=make_context,
    listed=True,
)
