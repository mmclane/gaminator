"""The /gaminator zingers group and the context lookup."""

from __future__ import annotations

import discord
from discord import app_commands

from ..context import ZingersContext, context
from ..services.game import require_host_or_admin

__all__ = ["ctx", "require_host_or_admin", "zingers"]

zingers = app_commands.Group(
    name="zingers",
    description="Play Zingers: answer the prompt, then vote for the funniest answer",
)


def ctx(interaction: discord.Interaction) -> ZingersContext:
    return context(interaction.client)
