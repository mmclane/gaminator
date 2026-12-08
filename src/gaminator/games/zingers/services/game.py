"""Zingers text and the game flow that touches Discord."""

from __future__ import annotations

import logging
import random
from datetime import timedelta

import discord

from ....core.messaging import NETWORK_ERRORS, NO_MENTIONS, announce, display_name
from ....core.repo import AlreadyJoined
from ....core.util import GameError, is_game_admin, now, now_iso, parse_iso, signup_text
from ..context import context
from .prompts import pick_prompt
from .rules import (
    ABANDONED_TO_STOP,
    ANSWER_LIMIT,
    ANSWER_OVER,
    BAD_PICK,
    DEFAULT_ROUNDS,
    EMPTY_ANSWER,
    GAME_OVER,
    MAX_ROUNDS,
    MIN_PLAYERS,
    OWN_ANSWER,
    VOTE_OVER,
    ScoredAnswer,
    Standing,
    answer_problem,
    clean_text,
    game_points,
    game_winners,
    idle_reason,
    leaderboard_rows,
    min_players,
    next_host,
    owed_line,
    standings,
    too_few_to_continue,
    top_zinger,
    vote_problem,
)

log = logging.getLogger(__name__)
RNG = random.SystemRandom()
DEFAULT_GAME = {"status": "open", "max_rounds": DEFAULT_ROUNDS}
NAME_LIMIT = 32
OPTION_LIMIT = 100
PICK_DIGITS = 18
GAP = "_ _\n"
STALL_GRACE_SECONDS = 30
CHANNEL_NOTE = "I couldn't post in the game channel"
MESSAGE_BUDGET = 1900
ENDED_LINE = "The game ended."
SKIPPED_LINE = "This round was skipped: I couldn't post the next step."
NEXT_ROUND_REPLY = "You're in from the next round."
BACK_IN = "You're back in."
ANSWER_STEP = "step 1 of 2, answer"
VOTE_STEP = "step 2 of 2, vote"
CLEAN_MIX = "Prompts: clean only."
ADULT_MIX = "Prompts: mixed, some are NSFW."
BALLOT_TEXT = "Pick the funniest answer. Your own answer isn't on this list."
LEADERBOARD_HINT = "All-time standings: `/gaminator zingers leaderboard`"
NO_ANSWERS_LINE = "Nobody answered, so round {number} is over."
ONE_ANSWER_LINE = (
    "Only one answer came in, so there's no vote and no points this round. Here it is:"
)


class ChannelGone(Exception):
    """The game channel was deleted, or the bot can no longer see or post in it."""


def required_players(bot) -> int:
    return min_players(bot.settings.min_players)


def answer_seconds(bot) -> int:
    return bot.settings.zingers_answer_seconds


def vote_seconds(bot) -> int:
    return bot.settings.zingers_vote_seconds


def title(game) -> str:
    return f"Zingers game **{discord.utils.escape_markdown(game['name'])}**"


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def duration_text(seconds: int) -> str:
    if seconds % 60 == 0:
        return plural(seconds // 60, "minute")
    return plural(seconds, "second")


def safe(name: str) -> str:
    """A display name cut to a sane length, with its markdown made harmless."""
    return discord.utils.escape_markdown(name[:NAME_LIMIT])


def closes(stamp: str | None) -> str:
    deadline = parse_iso(stamp)
    return f"Closes <t:{int(deadline.timestamp()) if deadline else 0}:R>."


def name_list(names: list[str]) -> str:
    bold = [f"**{n}**" for n in names]
    if len(bold) <= 1:
        return "".join(bold)
    return ", ".join(bold[:-1]) + " and " + bold[-1]


def points_list(points: list[tuple[int, int]], names: dict[int, str]) -> str:
    return ", ".join(
        f"{safe(names.get(uid, '?'))} {plural(total, 'point')}" for uid, total in points
    )


def cut(text: str, limit: int) -> str:
    """Text shortened to ``limit`` characters, ending in an ellipsis when something was cut."""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def prompt_mix(game) -> str | None:
    """Which prompts a started game deals. None while it is still a lobby."""
    if game["status"] == "open":
        return None
    return CLEAN_MIX if game["clean_only"] else ADULT_MIX


def how_it_works(game, answer_s: int = 90, vote_s: int = 60, need: int = MIN_PLAYERS) -> str:
    if game["status"] == "open":
        length = (
            f"A game is {plural(DEFAULT_ROUNDS, 'round')} unless the host picks 1 to "
            f"{MAX_ROUNDS} with `/gaminator zingers start rounds:`."
        )
    else:
        length = f"This game runs {plural(game['max_rounds'], 'round')}."
    mix = prompt_mix(game)
    return (
        "• Everyone gets the same prompt.\n"
        "• Step 1: press **Answer** and write the funniest answer you can, up to "
        f"{ANSWER_LIMIT} characters. You can change it until the step closes.\n"
        "• Step 2: the answers are listed without names. Press **Vote** and pick the "
        "funniest one that isn't yours.\n"
        "• Each vote is 1 point for whoever wrote the answer.\n"
        f"• Answering takes up to {duration_text(answer_s)}, the vote "
        f"{duration_text(vote_s)}. Each closes early once everyone is done.\n"
        f"• {length} The most points wins.\n"
        + (f"• {mix}\n" if mix else "")
        + "• Join or leave at any time. Joiners are in from the next round.\n"
        "• The game ends early after a round with no answers or no votes, after two rounds "
        f"in a row with only one answer, or with fewer than {need} players left."
    )


def rules_text(game, answer_s: int = 90, vote_s: int = 60, need: int = MIN_PLAYERS) -> str:
    return "## ⚡ How Zingers works\n" + how_it_works(game, answer_s, vote_s, need)


def lobby_embed(
    game, names: list[str], host_name: str, need: int, answer_s: int = 90, vote_s: int = 60
):
    """The lobby card: state, host, player count, and the players in join order."""
    count = len(names)
    host = safe(host_name)
    if game["status"] == "open":
        state, colour = "sign-ups open", discord.Colour.blurple()
        more = need - count
        progress = f"{more} more needed to start." if more > 0 else "Enough to start!"
        lines = [f"Host: **{host}**", f"{plural(count, 'player')}. {progress}"]
    elif game["status"] == "active":
        state, colour = "in progress", discord.Colour.green()
        lines = [f"Host: **{host}**", f"{plural(count, 'player')}."]
    else:
        state = "finished" if game["started_at"] else "cancelled"
        colour = discord.Colour.light_grey()
        lines = [f"{plural(count, 'player')} at the end."]
    icon = "🏁" if game["status"] == "finished" else "⚡"
    roster = [f"{n}. {safe(name)}" for n, name in enumerate(names, start=1)]
    embed = discord.Embed(
        title=f"{icon} {discord.utils.escape_markdown(game['name'])}: {state}"[:256],
        description="\n".join(lines + [""] + roster).strip(),
        colour=colour,
    )
    embed.add_field(
        name="How it works", value=how_it_works(game, answer_s, vote_s, need), inline=False
    )
    return embed


def step_line(game, rnd, step: str) -> str:
    """The first line of a step message. ``step`` is ANSWER_STEP or VOTE_STEP."""
    return f"⚡ **Round {rnd['number']} of {game['max_rounds']}: {step}**"


def prompt_heading(rnd) -> str:
    return f"## {discord.utils.escape_markdown(rnd['prompt'])}"


def answer_text(game, rnd, answered: int, expected: int) -> str:
    return (
        f"{GAP}{step_line(game, rnd, ANSWER_STEP)}\n"
        f"{prompt_heading(rnd)}\n"
        "Press **Answer** and write the funniest answer you can to this prompt, up to "
        f"{ANSWER_LIMIT} characters. Everyone gets the same prompt. You can change your answer "
        "until this step closes.\n"
        "Next, in step 2, all answers are shown without names and everyone votes for the "
        "funniest.\n"
        f"{answered}/{expected} answered. {closes(rnd['answer_deadline_at'])}"
    )


def answer_closed_text(game, rnd, why: str, answered: int = 0) -> str:
    """The answer message once its step is over. ``why`` is "done", "ended" or "skipped"."""
    tail = {
        "done": f"Answering is closed: {plural(answered, 'answer')} in.",
        "ended": ENDED_LINE,
        "skipped": SKIPPED_LINE,
    }[why]
    return f"{GAP}{step_line(game, rnd, ANSWER_STEP)}\n{prompt_heading(rnd)}\n{tail}"


def skipped_list_text() -> str:
    """What a posted list of answers is replaced with when its round is abandoned."""
    return f"{GAP}{SKIPPED_LINE}"


def empty_round_text(game, rnd, outcome: str, answer: str | None = None) -> str:
    """The channel line for a round that ends with no vote. ``outcome`` is the round's."""
    if outcome == "one_answer":
        return f"{GAP}⏭️ {ONE_ANSWER_LINE}\n> {discord.utils.escape_markdown(answer or '')}"
    return f"{GAP}⏭️ {NO_ANSWERS_LINE.format(number=rnd['number'])}"


def pack(head: str, lines: list[str]) -> list[str]:
    """Whole lines packed into messages of at most MESSAGE_BUDGET, each starting with GAP.

    ``head`` opens the first message and already starts with GAP.
    """
    parts = []
    current = head
    for line in lines:
        if len(current) + 1 + len(line) > MESSAGE_BUDGET:
            parts.append(current)
            current = GAP + line
        else:
            current += "\n" + line
    return [*parts, current]


def list_messages(game, rnd, options) -> list[str]:
    """The numbered answers, with no names, as one or more messages of whole lines.

    ``options`` holds the repo's vote_options rows.
    """
    lines = [f"`{o['position']}.` {discord.utils.escape_markdown(o['answer'])}" for o in options]
    return pack(f"{GAP}{step_line(game, rnd, VOTE_STEP)}\n{prompt_heading(rnd)}", lines)


def vote_text(game, rnd, voted: int, eligible: int) -> str:
    return (
        f"{GAP}{step_line(game, rnd, VOTE_STEP)}\n"
        "Press **Vote** and pick the funniest answer above. Your own answer isn't on your "
        "list. Votes and names stay hidden until the results, and you can change your vote "
        "until it closes.\n"
        f"{voted}/{eligible} voted. {closes(rnd['vote_deadline_at'])}"
    )


def vote_closed_text(game, rnd) -> str:
    return f"{GAP}{step_line(game, rnd, VOTE_STEP)}\nVoting is closed."


def vote_option(answer_id: int, position: int, answer: str):
    """One entry of a private vote menu. Discord shows its text as typed, so nothing is escaped."""
    return discord.SelectOption(
        label=cut(f"{position}. {answer}", OPTION_LIMIT), value=str(answer_id)
    )


def result_messages(
    game,
    rnd,
    rows: list[ScoredAnswer],
    names: dict[int, str],
    totals: list[tuple[int, int]] | None = None,
) -> list[str]:
    """The round's result, most votes first, as one or more messages of whole lines.

    ``totals`` adds the running totals and the next round's start, so pass it only while rounds
    remain.
    """
    lines = [
        f"`{row.position}.` {discord.utils.escape_markdown(row.answer)}: "
        f"**{safe(names.get(row.author_id, '?'))}**, {plural(row.votes, 'vote')}"
        for row in sorted(rows, key=lambda r: (-r.votes, r.position))
    ]
    if totals is not None:
        lines.append("Totals: " + points_list(totals, names))
        lines.append(f"Round {rnd['number'] + 1} starts now.")
    head = (
        f"{GAP}## 🏆 Round {rnd['number']} of {game['max_rounds']}: the results\n"
        f"**{discord.utils.escape_markdown(rnd['prompt'])}**"
    )
    return pack(head, lines)


def outcome_lines(
    game, points: list[tuple[int, int]], names: dict[int, str], rounds: int, note: str = ""
) -> list[str]:
    """The over line and the winner, tie or nobody line. They hold no prompt and no answer."""
    head = f"{GAP}🏁 {title(game)} is over after {plural(rounds, 'round')}"
    lines = [head + (f" ({note})." if note else ".")]
    winners = game_winners(points)
    if not winners:
        lines.append("Nobody scored.")
        return lines
    best = points[0][1]
    winner_names = [safe(names.get(i, "?")) for i in winners]
    if len(winners) == 1:
        lines.append(f"🏆 **{winner_names[0]}** wins with {plural(best, 'point')}!")
    else:
        lines.append(f"🏆 {name_list(winner_names)} tie with {plural(best, 'point')} each!")
    return lines


def recap_text(
    game,
    points: list[tuple[int, int]],
    names: dict[int, str],
    rounds: int,
    top: ScoredAnswer | None,
    note: str = "",
) -> str:
    """The end-of-game message for the game channel."""
    lines = outcome_lines(game, points, names, rounds, note)
    winners = game_winners(points)
    rest = [(i, n) for i, n in points if i not in winners]
    if winners and rest:
        lines.append("Also: " + points_list(rest, names))
    if top is not None:
        lines.append(
            f'⚡ Top zinger: "{discord.utils.escape_markdown(top.answer)}" by '
            f"**{safe(names.get(top.author_id, '?'))}** ({plural(top.votes, 'vote')}), "
            f'for "{discord.utils.escape_markdown(top.prompt)}"'
        )
    lines.append(LEADERBOARD_HINT)
    return "\n".join(lines)


def standing_text(standing: Standing) -> str:
    return (
        f"{plural(standing.games_won, 'game')} won, {plural(standing.points, 'point')}, "
        f"{standing.games_played} played"
    )


def leaderboard_text(rows: list[tuple[int, Standing]], names: dict[int, str]) -> str:
    if not rows:
        return "No finished Zingers games yet. Start one with `/gaminator zingers create`."
    lines = [f"{GAP}## 🏆 Zingers: all-time standings"]
    previous = 0
    for rank, standing in rows:
        if rank != previous + 1:
            lines.append("")
        name = safe(names.get(standing.user_id, "?"))
        lines.append(f"`{rank}.` **{name}**: {standing_text(standing)}")
        previous = rank
    return "\n".join(lines)


def member_text(name: str, standing: Standing | None) -> str:
    if standing is None:
        return f"**{safe(name)}** hasn't played a finished game yet."
    return f"**{safe(name)}**: {standing_text(standing)}"


def announce_text(
    game, points: list[tuple[int, int]], names: dict[int, str], rounds: int, note: str = ""
) -> str:
    """The end-of-game copy for the server's announce channel: no prompt and no answer."""
    return "\n".join(outcome_lines(game, points, names, rounds, note))


def prompt_block(prompt: str) -> str:
    """The text at the top of the answer pop-up."""
    return (
        "**The prompt**\n"
        f"{discord.utils.escape_markdown(prompt)}\n"
        "Write the funniest answer you can. Nobody sees who wrote what until the results."
    )


def answer_saved_text(answer: str) -> str:
    return (
        f'Saved. Your answer: "{discord.utils.escape_markdown(answer)}". '
        "You can change it until answering closes."
    )


def vote_saved_text(position: int) -> str:
    return f"Your vote is on answer **{position}**. You can change it until voting closes."


def status_lines(
    game,
    rnd,
    step: str | None,
    progress: tuple[int, int] = (0, 0),
    deadline: str | None = None,
    owed: str | None = None,
) -> list[str]:
    """Where a running game stands, plus what the caller still owes. No game content.

    ``step`` is "answering" or "voting", or None between rounds.
    """
    lines = [mix] if (mix := prompt_mix(game)) else []
    if rnd is None or step is None:
        return [*lines, "The next round is on its way."]
    place = f"Round {rnd['number']} of {game['max_rounds']}"
    done, expected = progress
    if step == "answering":
        lines.append(f"{place}: answering. {done}/{expected} answered. {closes(deadline)}")
    else:
        lines.append(f"{place}: voting. {done}/{expected} voted. {closes(deadline)}")
    if owed:
        lines.append(owed)
    return lines


def join_line(name: str, game, count: int, need: int, mid_round: bool = False) -> str:
    if game["status"] == "open":
        return f"{GAP}🙋 **{safe(name)}** joined {title(game)}. {signup_text(count, need)}"
    if mid_round:
        return f"{GAP}🙋 **{safe(name)}** joined and is in from the next round."
    return f"{GAP}🙋 **{safe(name)}** joined."


def leave_line(name: str, game, count: int, need: int) -> str:
    if game["status"] == "open":
        return f"{GAP}🚪 **{safe(name)}** left {title(game)}. {signup_text(count, need)}"
    remain = f"{plural(count, 'player')} remain{'s' if count == 1 else ''}"
    return f"{GAP}🚪 **{safe(name)}** left. {remain}."


def host_line(name: str) -> str:
    return f"{GAP}👑 **{safe(name)}** is now the host."


def cancelled_text(game, note: str) -> str:
    return f"{GAP}🚫 {title(game)} was cancelled ({note})."


async def game_channel(bot, game):
    """The game channel, None on a passing error. Raises ChannelGone when it is out of reach."""
    channel = bot.get_channel(game["channel_id"])
    if channel is None:
        try:
            channel = await bot.fetch_channel(game["channel_id"])
        except (discord.Forbidden, discord.NotFound) as e:
            raise ChannelGone() from e
        except NETWORK_ERRORS:
            return None
    return channel


async def post(bot, game, text: str, *, suppress_embeds: bool = False, fallback: bool = True):
    """Post in the game channel. None when it could not be posted there.

    When the game channel is out of reach the text goes to the shared announce channel, unless
    ``fallback`` is False. Text that holds a prompt or an answer is posted with it False, so it
    never leaves the game channel.
    """
    try:
        channel = await game_channel(bot, game)
    except ChannelGone:
        channel = None
    if channel is None:
        if fallback:
            await announce(bot, game["guild_id"], text)
        return None
    try:
        return await channel.send(
            text, allowed_mentions=NO_MENTIONS, suppress_embeds=suppress_embeds
        )
    except NETWORK_ERRORS as e:
        log.warning("zingers game %s: could not post in %s: %s", game["id"], channel.id, e)
        return None


async def post_with_view(
    bot, game, text: str, view, *, suppress_embeds: bool = False
) -> discord.Message | None:
    """Post a step message, retrying once. Raises ChannelGone when the channel is lost.

    ``view`` holds the step's button, or is None for a message without one.
    """
    for attempt in (1, 2):
        try:
            channel = await game_channel(bot, game)
            if channel is not None:
                return await channel.send(
                    text, view=view, allowed_mentions=NO_MENTIONS, suppress_embeds=suppress_embeds
                )
        except (discord.Forbidden, discord.NotFound) as e:
            raise ChannelGone() from e
        except NETWORK_ERRORS as e:
            log.warning(
                "zingers game %s: could not post a step (attempt %d): %s", game["id"], attempt, e
            )
    return None


async def names_by_user(bot, game, user_ids) -> dict[int, str]:
    return {uid: await display_name(bot, game["guild_id"], uid) for uid in user_ids}


async def require_host_or_admin(interaction: discord.Interaction, game) -> None:
    """Pass for the game's host or a game admin. Raises NotGameAdmin for anyone else."""
    if interaction.user.id == game["host_id"]:
        return
    await is_game_admin(interaction)


async def fetch_message(bot, channel_id: int | None, message_id: int | None):
    if not channel_id or not message_id:
        return None
    channel = bot.get_channel(channel_id)
    try:
        if channel is None:
            channel = await bot.fetch_channel(channel_id)
        return await channel.fetch_message(message_id)
    except NETWORK_ERRORS:
        return None


async def edit_message(bot, game, message_id: int | None, text: str) -> None:
    """Replace a game message's text and take its button away. Network errors are ignored."""
    message = await fetch_message(bot, game["channel_id"], message_id)
    if message is None:
        return
    try:
        await message.edit(content=text, view=None, allowed_mentions=NO_MENTIONS)
    except NETWORK_ERRORS:
        pass


def deadline_in(seconds: int) -> str:
    return (now() + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def step_of(rnd) -> str | None:
    """The open step of a round: "answering" or "voting". None when it is closed."""
    if rnd is None or rnd["closed_at"]:
        return None
    if not rnd["answer_closed_at"]:
        return "answering"
    return "voting"


async def start_round(bot, game) -> bool:
    """Deal the next round and post its answer step. False when no round is left open by it.

    A round whose message can't be posted is abandoned, and the sweep starts the next one after
    the stall grace period, so a short outage costs one round and not the game.
    """
    from ..forms import answer_view

    ctx = context(bot)
    repo = ctx.repo
    prompt = pick_prompt(
        ctx.prompts, RNG, await repo.used_prompts(game["id"]), bool(game["clean_only"])
    )
    rnd = await repo.begin_round(game["id"], prompt, deadline_in(answer_seconds(bot)))
    if rnd is None:
        return False
    log.info("zingers game %s: round %s started", game["id"], rnd["id"])
    answered, expected = await repo.answer_progress(rnd["id"])
    try:
        message = await post_with_view(
            bot, game, answer_text(game, rnd, answered, expected), answer_view(rnd["id"])
        )
    except ChannelGone:
        log.warning("zingers game %s: game channel is gone, ending the game", game["id"])
        await repo.abandon_round(rnd["id"])
        await finish(bot, game, note=CHANNEL_NOTE)
        return False
    if message is None:
        await abandon_unposted(bot, game, rnd, "answer step")
        return False
    await repo.set_answer_message(rnd["id"], message.id)
    await close_if_round_closed(
        bot, game, rnd["id"], message.id, answer_closed_text(game, rnd, "ended")
    )
    return True


async def abandon_unposted(bot, game, rnd, what: str) -> bool:
    """Abandon a round whose next message could not be posted. False when it had closed."""
    log.warning("zingers game %s: could not post the %s of round %s", game["id"], what, rnd["id"])
    if not await context(bot).repo.abandon_round(rnd["id"]):
        return False
    log.info("zingers game %s: round %s closed (abandoned)", game["id"], rnd["id"])
    return True


async def close_if_round_closed(bot, game, round_id: int, message_id: int, text: str) -> bool:
    """Close a step message that went up while its round was being closed. True when it did.

    An ``end``, or a leave below the minimum, can run while a post is in flight. The message is
    then edited to ``text`` with no button, so nothing live sits under the recap.
    """
    rnd = await context(bot).repo.get_round(round_id)
    if rnd is not None and not rnd["closed_at"]:
        return False
    await edit_message(bot, game, message_id, text)
    return True


async def idle_note(bot, game) -> str | None:
    """Why a game nobody is playing should stop, or None.

    Read from what was stored when the last rounds closed, never from who is in the game now.
    Abandoned rounds count for nothing.
    """
    return idle_reason(await context(bot).repo.recent_round_activity(game["id"]))


async def advance(bot, game) -> None:
    """Take the game's next step: start a round, or finish. Nothing while a step is open."""
    repo = context(bot).repo
    game = await repo.get_game(game["id"])
    if game is None or game["status"] != "active":
        return
    if step_of(await repo.get_current_round(game["id"])) is not None:
        return
    if await repo.abandoned_streak(game["id"]) >= ABANDONED_TO_STOP:
        await finish(bot, game, note=CHANNEL_NOTE)
    elif await repo.rounds_played(game["id"]) >= game["max_rounds"]:
        await finish(bot, game)
    elif note := await idle_note(bot, game):
        await finish(bot, game, note=note)
    else:
        await start_round(bot, game)


async def submit_answer(bot, round_id: int, user_id: int, raw: str) -> str:
    """Save or change a player's answer. Returns the reply for them."""
    repo = context(bot).repo
    ctx = await repo.round_context(round_id, user_id)
    problem = answer_problem(ctx)
    if problem:
        return problem
    text = clean_text(raw, ANSWER_LIMIT)
    if text is None:
        return EMPTY_ANSWER
    if not await repo.save_answer(round_id, ctx["player_id"], text):
        return answer_problem(await repo.round_context(round_id, user_id)) or ANSWER_OVER
    if ctx["answer"] is None:
        await refresh_open_step(bot, await repo.get_game(ctx["game_id"]), round_id)
    return answer_saved_text(text)


async def ballot_for(bot, round_id: int, user_id: int) -> tuple[str, list]:
    """One player's private vote menu: the text and the answers they may vote for.

    An empty list means the text is a refusal and no menu goes with it.
    """
    repo = context(bot).repo
    ctx = await repo.round_context(round_id, user_id)
    problem = vote_problem(ctx)
    if problem:
        return problem, []
    options = [o for o in await repo.vote_options(round_id) if o["player_id"] != ctx["player_id"]]
    return BALLOT_TEXT, options


async def submit_vote(bot, round_id: int, user_id: int, value: str) -> str:
    """Save or change a player's vote. ``value`` is the picked menu entry. Returns their reply.

    A player's menu leaves their own answer out, and a pick of it is still refused here.
    """
    repo = context(bot).repo
    ctx = await repo.round_context(round_id, user_id)
    problem = vote_problem(ctx)
    if problem:
        return problem
    if not (value.isascii() and value.isdecimal() and len(value) <= PICK_DIGITS):
        return BAD_PICK
    answer = await repo.get_answer(int(value))
    if answer is None or answer["round_id"] != round_id or answer["position"] is None:
        return BAD_PICK
    if answer["player_id"] == ctx["player_id"]:
        return OWN_ANSWER
    if not await repo.cast_vote(round_id, ctx["player_id"], answer["id"]):
        return vote_problem(await repo.round_context(round_id, user_id)) or VOTE_OVER
    if ctx["my_vote"] is None:
        await refresh_open_step(bot, await repo.get_game(ctx["game_id"]), round_id)
    return vote_saved_text(answer["position"])


async def close_step_if_done(bot, round_id: int, cause: str | None = None) -> bool:
    """Close the open step once everyone still in has done their part. True when it closed.

    Called after a pop-up or a vote has been answered, so posting never delays a reply.
    """
    repo = context(bot).repo
    rnd = await repo.get_round(round_id)
    step = step_of(rnd)
    if step is None:
        return False
    game = await repo.get_game(rnd["game_id"])
    if game is None or game["status"] != "active":
        return False
    if step == "answering":
        done, expected = await repo.answer_progress(round_id)
        return done >= expected and await close_answering(
            bot, game, rnd, cause or "everyone answered"
        )
    done, expected = await repo.vote_progress(round_id)
    return done >= expected and await close_voting(bot, game, rnd, cause or "everyone voted")


async def refresh_open_step(bot, game, round_id: int) -> None:
    """Update the progress line of the open step's message.

    Only the text is edited, so the message keeps its button.
    """
    repo = context(bot).repo
    rnd = await repo.get_round(round_id)
    step = step_of(rnd)
    if step == "answering":
        message_id = rnd["answer_message_id"]
        text = answer_text(game, rnd, *await repo.answer_progress(round_id))
    elif step == "voting":
        message_id = rnd["vote_message_id"]
        text = vote_text(game, rnd, *await repo.vote_progress(round_id))
    else:
        return
    message = await fetch_message(bot, game["channel_id"], message_id)
    if message is None:
        return
    try:
        await message.edit(content=text, allowed_mentions=NO_MENTIONS)
    except NETWORK_ERRORS:
        pass


async def close_answering(bot, game, rnd, cause: str) -> bool:
    """Close answering, then post the vote step or the line for a round with no vote.

    Whatever is posted goes up before the answer message changes, and the answer message loses
    its button in every case. False when answering had already been closed.
    """
    repo = context(bot).repo
    count = await repo.close_answers(rnd["id"], RNG, deadline_in(vote_seconds(bot)))
    if count is None:
        return False
    log.info(
        "zingers game %s: answering closed for round %s (%s): %d answers",
        game["id"],
        rnd["id"],
        cause,
        count,
    )
    rnd = await repo.get_round(rnd["id"])
    options = await repo.vote_options(rnd["id"])
    if rnd["closed_at"]:
        log.info("zingers game %s: round %s closed (%s)", game["id"], rnd["id"], rnd["outcome"])
        answer = options[0]["answer"] if options else None
        await post(
            bot,
            game,
            empty_round_text(game, rnd, rnd["outcome"], answer),
            suppress_embeds=True,
            fallback=answer is None,
        )
        await edit_message(
            bot, game, rnd["answer_message_id"], answer_closed_text(game, rnd, "done", count)
        )
        await advance(bot, game)
        return True
    log.info(
        "zingers game %s: vote opened for round %s, %d may vote",
        game["id"],
        rnd["id"],
        rnd["eligible_voters"],
    )
    try:
        result = await post_vote_step(bot, game, rnd, options)
    except ChannelGone:
        log.warning("zingers game %s: game channel is gone, ending the game", game["id"])
        await finish(bot, game, note=CHANNEL_NOTE)
        await edit_message(
            bot, game, rnd["answer_message_id"], answer_closed_text(game, rnd, "ended", count)
        )
        return True
    if result == "closed":
        current = await repo.get_game(game["id"])
        result = "ended" if current is None or current["status"] == "finished" else "skipped"
    why = "done" if result == "posted" else result
    await edit_message(
        bot, game, rnd["answer_message_id"], answer_closed_text(game, rnd, why, count)
    )
    if result == "posted" and not await round_is_closed(bot, rnd["id"]):
        await close_step_if_done(bot, rnd["id"])
    return True


async def round_is_closed(bot, round_id: int) -> bool:
    rnd = await context(bot).repo.get_round(round_id)
    return rnd is None or bool(rnd["closed_at"])


async def stop_vote_step(bot, game, rnd, posted: list[int]) -> str:
    """Stop posting a vote step whose round has closed. Returns "skipped" or "closed".

    An abandoned round's list messages are edited to the skipped line. A round closed another
    way was closed by the end of the game, whose result goes with the list, so it stays.
    """
    current = await context(bot).repo.get_round(rnd["id"])
    log.info(
        "zingers game %s: vote step of round %s stopped, the round closed", game["id"], rnd["id"]
    )
    if current is not None and current["outcome"] == "abandoned":
        for message_id in posted:
            await edit_message(bot, game, message_id, skipped_list_text())
        return "skipped"
    return "closed"


async def post_vote_step(bot, game, rnd, options) -> str:
    """Post the numbered answers, then the vote message with its Vote button.

    Returns "posted", "skipped" when the round was abandoned, or "closed" when it was closed
    another way meanwhile. The round is read again before every post, so nothing goes up under
    a recap. The vote's timer starts once its message is up.
    """
    from ..vote import ballot_view

    repo = context(bot).repo
    posted: list[int] = []
    for text in list_messages(game, rnd, options):
        if await round_is_closed(bot, rnd["id"]):
            return await stop_vote_step(bot, game, rnd, posted)
        message = await post_with_view(bot, game, text, None, suppress_embeds=True)
        if message is None:
            await abandon_unposted(bot, game, rnd, "answer list")
            return await stop_vote_step(bot, game, rnd, posted)
        posted.append(message.id)
    if await round_is_closed(bot, rnd["id"]):
        return await stop_vote_step(bot, game, rnd, posted)
    voted, eligible = await repo.vote_progress(rnd["id"])
    message = await post_with_view(
        bot, game, vote_text(game, rnd, voted, eligible), ballot_view(rnd["id"])
    )
    if message is None:
        await abandon_unposted(bot, game, rnd, "vote")
        return await stop_vote_step(bot, game, rnd, posted)
    await repo.set_vote_message(rnd["id"], message.id, deadline_in(vote_seconds(bot)))
    if await close_if_round_closed(bot, game, rnd["id"], message.id, vote_closed_text(game, rnd)):
        return "closed"
    await refresh_open_step(bot, game, rnd["id"])
    return "posted"


async def close_voting(bot, game, rnd, cause: str, then_advance: bool = True) -> bool:
    """Close the vote and post the result, then the next step unless told not to.

    The result goes up before the vote message changes. False when the game is not running or
    the vote was already closed.
    """
    repo = context(bot).repo
    game = await repo.get_game(game["id"])
    if game is None or game["status"] != "active":
        return False
    if not await repo.close_vote(rnd["id"]):
        return False
    log.info("zingers game %s: vote closed for round %s (%s)", game["id"], rnd["id"], cause)
    log.info("zingers game %s: round %s closed (voted)", game["id"], rnd["id"])
    try:
        rnd = await repo.get_round(rnd["id"])
        rows = await repo.scored_answers(game["id"], rnd["id"])
        totals = None
        more = then_advance and await repo.rounds_played(game["id"]) < game["max_rounds"]
        if more and not await idle_note(bot, game):
            totals = game_points(
                await repo.scored_answers(game["id"]), await repo.game_user_ids(game["id"])
            )
        users = {row.author_id for row in rows}
        users.update(uid for uid, _ in totals or [])
        names = await names_by_user(bot, game, sorted(users))
        for text in result_messages(game, rnd, rows, names, totals):
            await post(bot, game, text, suppress_embeds=True, fallback=False)
        await edit_message(bot, game, rnd["vote_message_id"], vote_closed_text(game, rnd))
    except Exception:
        log.exception("zingers game %s: result of round %s failed", game["id"], rnd["id"])
    if then_advance:
        await advance(bot, game)
    return True


async def finish(bot, game, note: str = "") -> bool:
    """End the game and post the recap. False, posting no recap, when it had already ended.

    An open vote is closed first and its result posted, so the votes cast so far score. A round
    still being answered is abandoned and scores nothing.
    """
    repo = context(bot).repo
    rnd = await repo.get_current_round(game["id"])
    step = step_of(rnd)
    if step == "voting":
        await close_voting(bot, game, rnd, "game ended", then_advance=False)
    if not await repo.finish_game(game["id"]):
        return False
    log.info("zingers game %s: finished (%s)", game["id"], note or "all rounds played")
    if step == "answering":
        log.info("zingers game %s: round %s closed (abandoned)", game["id"], rnd["id"])
        await edit_message(
            bot, game, rnd["answer_message_id"], answer_closed_text(game, rnd, "ended")
        )
    answers = await repo.scored_answers(game["id"])
    points = game_points(answers, await repo.game_user_ids(game["id"]))
    names = await names_by_user(bot, game, [uid for uid, _ in points])
    rounds = await repo.rounds_played(game["id"])
    await post(
        bot,
        game,
        recap_text(game, points, names, rounds, top_zinger(answers), note),
        suppress_embeds=True,
        fallback=False,
    )
    if game["channel_id"] != await bot.guild_settings.get_announce_channel(game["guild_id"]):
        await announce(bot, game["guild_id"], announce_text(game, points, names, rounds, note))
    await post_standings(bot, game)
    await refresh_lobby(bot, game["id"])
    return True


async def post_standings(bot, game) -> None:
    """Post the all-time standings after a game. Skipped when nobody has a finished game."""
    repo = context(bot).repo
    guild_id = game["guild_id"]
    try:
        rows = standings(await repo.finished_answers(guild_id), await repo.games_played(guild_id))
        if not rows:
            return
        shown = leaderboard_rows(rows, 0)
        names = await names_by_user(bot, game, [s.user_id for _, s in shown])
        await post(bot, game, leaderboard_text(shown, names), fallback=False)
    except Exception:
        log.exception("zingers game %s: standings after the game failed", game["id"])


async def cancel_lobby(bot, game, note: str) -> bool:
    """Close a game that never started. False when it had already ended."""
    if not await context(bot).repo.finish_game(game["id"]):
        return False
    await post(bot, game, cancelled_text(game, note))
    await refresh_lobby(bot, game["id"])
    return True


async def refresh_lobby(bot, game_id: int) -> None:
    """Bring the lobby card up to date. Edits are serialized per game so the last one wins."""
    from ..lobby import lobby_view

    ctx = context(bot)
    async with ctx.lobby_locks[game_id]:
        game = await ctx.repo.get_game(game_id)
        if game is None or not game["lobby_message_id"]:
            return
        players = await ctx.repo.list_players(game_id, active_only=True)
        names = [await display_name(bot, game["guild_id"], p["user_id"]) for p in players]
        host_name = await display_name(bot, game["guild_id"], game["host_id"])
        message = await fetch_message(bot, game["channel_id"], game["lobby_message_id"])
        if message is None:
            log.info("zingers game %s: lobby card is gone, not updating it", game_id)
            return
        embed = lobby_embed(
            game,
            names,
            host_name,
            required_players(bot),
            answer_seconds(bot),
            vote_seconds(bot),
        )
        try:
            await message.edit(embed=embed, view=lobby_view(game), allowed_mentions=NO_MENTIONS)
        except NETWORK_ERRORS as e:
            log.info("zingers game %s: could not update the lobby card: %s", game_id, e)


async def begin_game(bot, game, rounds: int, clean: bool) -> str:
    repo = context(bot).repo
    if game["status"] != "open":
        raise GameError("The game has already started.")
    count = len(await repo.list_players(game["id"], active_only=True))
    need = required_players(bot)
    if count < need:
        raise GameError(f"Need at least {need} players to start; {count} joined so far.")
    if not await repo.start_game(game["id"], rounds, clean):
        raise GameError("The game has already started.")
    game = await repo.get_game(game["id"])
    log.info(
        "zingers game %s: started with %d players, %s prompts",
        game["id"],
        count,
        "clean" if clean else "mixed",
    )
    await start_round(bot, game)
    await refresh_lobby(bot, game["id"])
    return f"{title(game)} has started with {count} players and {plural(rounds, 'round')}."


async def join_game(bot, game, user_id: int) -> str:
    repo = context(bot).repo
    if game["status"] == "finished":
        raise GameError(GAME_OVER)
    try:
        await repo.join(game["id"], user_id)
    except AlreadyJoined:
        raise GameError("You're already in.") from None
    game = await repo.get_game(game["id"])
    count = len(await repo.list_players(game["id"], active_only=True))
    name = await display_name(bot, game["guild_id"], user_id)
    rnd = await repo.get_current_round(game["id"]) if game["status"] == "active" else None
    open_round = step_of(rnd) is not None
    ctx = await repo.round_context(rnd["id"], user_id) if open_round else None
    on_roster = ctx is not None and ctx["answer_id"] is not None
    mid_round = open_round and not on_roster
    await post(bot, game, join_line(name, game, count, required_players(bot), mid_round))
    await refresh_lobby(bot, game["id"])
    if mid_round:
        return NEXT_ROUND_REPLY
    if on_roster:
        await refresh_open_step(bot, game, rnd["id"])
        return BACK_IN
    return "You're in."


async def leave_game(bot, game, user_id: int) -> str:
    repo = context(bot).repo
    if game["status"] == "finished":
        raise GameError(GAME_OVER)
    player = await repo.get_player(game["id"], user_id)
    if player is None or not await repo.leave(player["id"]):
        raise GameError("You're not in this game.")
    await after_leave(bot, game, player)
    current = await repo.get_game(game["id"])
    if current is not None and current["status"] != "finished":
        await refresh_lobby(bot, game["id"])
    if game["status"] == "open":
        return "You've left the game."
    return "You've left. Your answers and votes so far still count."


async def after_leave(bot, game, player) -> None:
    """A player left: pass the host role on, then end the game or keep the open step moving."""
    repo = context(bot).repo
    game = await repo.get_game(game["id"])
    if game is None or game["status"] == "finished":
        return
    active = await repo.list_players(game["id"], active_only=True)
    name = await display_name(bot, game["guild_id"], player["user_id"])
    await post(bot, game, leave_line(name, game, len(active), required_players(bot)))
    if player["user_id"] == game["host_id"]:
        heir = next_host(active, player["id"])
        if heir is not None:
            await repo.set_host(game["id"], heir["user_id"])
            log.info("zingers game %s: host passed to %s", game["id"], heir["user_id"])
            await post(
                bot, game, host_line(await display_name(bot, game["guild_id"], heir["user_id"]))
            )
        elif game["status"] == "open":
            await cancel_lobby(bot, game, "everyone left")
            return
    if game["status"] == "open":
        return
    if too_few_to_continue(len(active), required_players(bot)):
        await finish(bot, game, note="too few players left")
        return
    rnd = await repo.get_current_round(game["id"])
    if step_of(rnd) is None:
        return
    if not await close_step_if_done(bot, rnd["id"], cause="a player left"):
        await refresh_open_step(bot, game, rnd["id"])


async def status_reply(bot, game, user_id: int) -> str:
    """The private status for one caller: the game, its players, the step, and what they owe.

    It never shows a prompt, an answer or a vote.
    """
    repo = context(bot).repo
    players = await repo.list_players(game["id"], active_only=True)
    names = await names_by_user(bot, game, [p["user_id"] for p in players])
    host = safe(await display_name(bot, game["guild_id"], game["host_id"]))
    roster = ", ".join(safe(names[p["user_id"]]) for p in players) or "nobody"
    lines = [f"{title(game)}, hosted by **{host}**.", f"**Players ({len(players)}):** {roster}"]
    if game["status"] == "open":
        lines.append(f"Sign-ups are open. It needs at least {required_players(bot)} to start.")
        return "\n".join(lines)
    rnd = await repo.get_current_round(game["id"])
    step = step_of(rnd)
    progress, deadline = (0, 0), None
    if step == "answering":
        progress, deadline = await repo.answer_progress(rnd["id"]), rnd["answer_deadline_at"]
    elif step == "voting":
        progress, deadline = await repo.vote_progress(rnd["id"]), rnd["vote_deadline_at"]
    owed = owed_line(await repo.round_context(rnd["id"], user_id)) if step else None
    return "\n".join(lines + status_lines(game, rnd, step, progress, deadline, owed))


async def close_overdue(bot) -> int:
    """Close every answer and vote step whose deadline has passed. Returns how many.

    A step whose message never went up (a crash between the database write and the post) is
    abandoned, so nobody is blamed for it and it is never read as idle. The round's answer
    message, when it has one, then shows the skipped line.
    """
    repo = context(bot).repo
    steps = (
        (repo.list_overdue_answering, "answer_message_id", close_answering),
        (repo.list_overdue_voting, "vote_message_id", close_voting),
    )
    closed = 0
    for list_overdue, message_column, close in steps:
        for rnd in await list_overdue(now_iso()):
            game = await repo.get_game(rnd["game_id"])
            if game is None:
                continue
            if rnd[message_column] is None:
                if await repo.abandon_round(rnd["id"]):
                    log.info("zingers game %s: round %s closed (abandoned)", game["id"], rnd["id"])
                    await edit_message(
                        bot,
                        game,
                        rnd["answer_message_id"],
                        answer_closed_text(game, rnd, "skipped"),
                    )
                    await advance(bot, game)
                    closed += 1
            elif await close(bot, game, rnd, "deadline"):
                closed += 1
    return closed


async def resume_stalled(bot, grace: int = STALL_GRACE_SECONDS) -> int:
    """Move on every running game that has had nothing to wait for during ``grace`` seconds."""
    repo = context(bot).repo
    before = (now() - timedelta(seconds=grace)).isoformat(timespec="seconds")
    resumed = 0
    for game in await repo.list_stalled_games(before):
        log.info("zingers game %s: nothing open, resuming", game["id"])
        await advance(bot, game)
        resumed += 1
    return resumed


async def leaderboard_reply(bot, guild_id: int, caller_id: int, member_id: int | None = None):
    """The all-time standings for a server, or one member's numbers."""
    repo = context(bot).repo
    rows = standings(await repo.finished_answers(guild_id), await repo.games_played(guild_id))
    if member_id is not None:
        name = await display_name(bot, guild_id, member_id)
        return member_text(name, next((s for s in rows if s.user_id == member_id), None))
    shown = leaderboard_rows(rows, caller_id)
    names = {s.user_id: await display_name(bot, guild_id, s.user_id) for _, s in shown}
    return leaderboard_text(shown, names)
