"""Per-bot state for Zingers: the repo, the prompt deck, and the lobby card locks."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field

import discord

from .repo import ZingersRepo
from .services.prompts import Prompt

KEY = "zingers"


@dataclass
class ZingersContext:
    repo: ZingersRepo
    prompts: list[Prompt]
    lobby_locks: defaultdict[int, asyncio.Lock] = field(
        default_factory=lambda: defaultdict(asyncio.Lock)
    )


def context(client: discord.Client) -> ZingersContext:
    return client.games[KEY]  # type: ignore[attr-defined]
