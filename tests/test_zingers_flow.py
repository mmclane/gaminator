"""Zingers game flow, driven through a fake bot and channel."""

import asyncio
import logging
import random
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from zingers_fakes import (
    CHANNEL_ID,
    PROMPTS,
    FakeChannel,
    add_card,
    answers_of,
    card_names,
    interaction_for,
    make_bot,
    play_to_voting,
    press_vote,
    reply_of,
    view_of,
)

from gaminator.core.messaging import NO_MENTIONS
from gaminator.core.util import GameError, NotGameAdmin, parse_iso
from gaminator.games.zingers.commands import player
from gaminator.games.zingers.commands.group import require_host_or_admin
from gaminator.games.zingers.events import ZingersEvents
from gaminator.games.zingers.forms import AnswerButton
from gaminator.games.zingers.services import game as flow
from gaminator.games.zingers.services.prompts import FALLBACK, Prompt, load_prompts
from gaminator.games.zingers.services.rules import (
    DEFAULT_ROUNDS,
    MAX_PLAYERS,
    OWES_ANSWER,
    OWES_VOTE,
    game_points,
)
from gaminator.games.zingers.vote import BallotButton

FOUR = (11, 12, 13, 14)
TWELVE = tuple(range(11, 23))
ANNOUNCE_ID = 777
EARLIER = "2000-01-01T00:00:00+00:00"
STAMPS = re.compile(r"<t:[0-9]+:R>")
STAMP = re.compile(r"<t:([0-9]+):R>")
DEALT = re.compile(r"(?:clean|nsfw) prompt [0-9]+")
LIST_LINE = re.compile(r"^`[0-9]+\.` ", re.MULTILINE)
RESULT_LINE = re.compile(r", [0-9]+ votes?$", re.MULTILINE)
SKIPPED = "This round was skipped: I couldn't post the next step."
ENDED = "The game ended."
RESULT = ": the results"
STANDINGS = "all-time standings"
WORST = "*" * 100


@pytest.fixture
async def bot(db):
    return make_bot(db)


def http_error(cls, status):
    return cls(SimpleNamespace(status=status, reason="x"), "x")


def unavailable(times=1):
    return [http_error(discord.HTTPException, 503) for _ in range(times)]


async def lobby(bot, users=(11, 12, 13)):
    game = await bot.repo.create_game(1, "Friday", users[0], CHANNEL_ID)
    for uid in users:
        await bot.repo.join(game["id"], uid)
    return game


async def running(bot, users=(11, 12, 13), rounds=2, clean=False):
    """A started game. Round 1 is open for answers."""
    game = await lobby(bot, users)
    await flow.begin_game(bot, game, rounds, clean)
    return await bot.repo.get_game(game["id"])


async def current(bot, game):
    return await bot.repo.get_current_round(game["id"])


async def rounds_of(bot, game):
    return await bot.repo._all(
        "SELECT * FROM zingers_rounds WHERE game_id = ? ORDER BY id", (game["id"],)
    )


async def status(bot, game):
    return (await bot.repo.get_game(game["id"]))["status"]


async def expire(bot, column):
    """Move the open round's deadline for a step into the past."""
    async with bot.repo.db.transaction() as conn:
        await conn.execute(
            f"UPDATE zingers_rounds SET {column} = ? WHERE closed_at IS NULL", (EARLIER,)
        )


def message_of(bot, message_id):
    return next(m for m in bot.channel.messages if m.id == message_id)


def with_text(bot, text):
    return [m for m in bot.channel.messages if text in (m.sent or "")]


def recaps(bot):
    return [t for t in bot.channel.texts if "is over after" in t]


def answer_posts(bot):
    return with_text(bot, flow.ANSWER_STEP)


def list_posts(bot):
    """The messages that list answers without names: every part of every round's list."""
    return [
        m
        for m in bot.channel.messages
        if LIST_LINE.search(m.sent or "")
        and not RESULT_LINE.search(m.sent or "")
        and STANDINGS not in (m.sent or "")
    ]


def vote_posts(bot):
    return with_text(bot, "Press **Vote**")


def results(bot):
    return [m.sent for m in bot.channel.messages if RESULT in (m.sent or "")]


def everything_public(bot):
    """Every text the channel has ever shown: sent messages, edits, and any menu entries."""
    seen = []
    for message in bot.channel.messages:
        seen += [message.sent or "", message.content or ""]
        seen += [edit.get("content") or "" for edit in message.edits]
        view = message.kwargs.get("view") if hasattr(message, "kwargs") else None
        for child in view.children if view is not None else []:
            for option in getattr(child.item, "options", []):
                seen += [option.label, option.description or ""]
    return STAMPS.sub("", "\n".join(seen))


async def vote(bot, rnd, voter, author):
    """Vote for the answer a user wrote, as the menu does: save, then close when all are in."""
    target = (await answers_of(bot, rnd))[author]
    reply = await flow.submit_vote(bot, rnd["id"], voter, str(target["id"]))
    await flow.close_step_if_done(bot, rnd["id"])
    return reply


async def play_round(bot, game, answers=None, votes=None):
    """Play the open round to its result. Returns the round as stored afterwards.

    By default everyone answers, and every voter picks the first answer that isn't their own.
    """
    rnd = await play_to_voting(bot, game, answers)
    rows = await answers_of(bot, rnd)
    if votes is None:
        authors = sorted(uid for uid, row in rows.items() if row["position"] is not None)
        voters = sorted(uid for uid, row in rows.items() if not row["left_at"])
        votes = {uid: next(a for a in authors if a != uid) for uid in voters}
    for voter, author in votes.items():
        reply = await vote(bot, rnd, voter, author)
        assert reply.startswith("Your vote is on answer"), reply
    return await bot.repo.get_round(rnd["id"])


def add_announce_channel(bot):
    """A second channel, set up as the server's announce channel elsewhere than the game."""
    other = FakeChannel(ANNOUNCE_ID)
    game_channel = bot.channel
    bot.get_channel = lambda cid: {CHANNEL_ID: game_channel, ANNOUNCE_ID: other}.get(cid)
    return other


def lose_game_channel(bot, other=None):
    """Make the game channel unreachable, as when it is deleted or the bot is removed from it."""
    bot.get_channel = lambda cid: other if other is not None and cid == other.id else None
    bot.fetch_channel = AsyncMock(side_effect=http_error(discord.Forbidden, 403))


async def test_begin_game_posts_answer_step(bot):
    game = await lobby(bot)
    card = await add_card(bot, game)
    reply = await flow.begin_game(bot, game, 3, False)
    assert reply == "Zingers game **Friday** has started with 3 players and 3 rounds."
    game = await bot.repo.get_game(game["id"])
    assert (game["status"], game["max_rounds"], game["clean_only"]) == ("active", 3, 0)
    rnd = await current(bot, game)
    (message,) = answer_posts(bot)
    assert rnd["answer_message_id"] == message.id and rnd["number"] == 1
    lines = message.sent.split("\n")
    assert lines[:3] == ["_ _", "⚡ **Round 1 of 3: step 1 of 2, answer**", f"## {rnd['prompt']}"]
    assert DEALT.fullmatch(rnd["prompt"])
    assert "0/3 answered. Closes <t:" in lines[-1]
    (button,) = message.view.children
    assert isinstance(button, AnswerButton) and button.round_id == rnd["id"]
    assert message.kwargs["allowed_mentions"] is NO_MENTIONS
    for uid in (11, 12, 13):
        assert f"U{uid}" not in message.sent and f"<@{uid}>" not in message.sent
    assert card.embed.title == "⚡ Friday: in progress"
    assert "Prompts: mixed, some are NSFW." in card.embed.fields[0].value
    assert [c.item.label for c in card.view.children] == ["Join", "Leave", "Rules"]
    assert sorted(await answers_of(bot, rnd)) == [11, 12, 13]


async def test_begin_game_refusals(bot):
    game = await lobby(bot, users=(11, 12))
    with pytest.raises(GameError, match="Need at least 3 players to start; 2 joined so far."):
        await flow.begin_game(bot, game, 5, False)
    assert await status(bot, game) == "open" and bot.channel.messages == []
    await bot.repo.join(game["id"], 13)
    await flow.begin_game(bot, game, 5, False)
    with pytest.raises(GameError, match="The game has already started."):
        await flow.begin_game(bot, game, 5, True)
    started = await bot.repo.get_game(game["id"])
    with pytest.raises(GameError, match="The game has already started."):
        await flow.begin_game(bot, started, 5, True)
    assert (await bot.repo.get_game(game["id"]))["clean_only"] == 0
    assert len(await rounds_of(bot, game)) == 1
    two = make_bot(bot.repo.db, min_players=2)
    await flow.finish(bot, started)
    again = await lobby(two, users=(11, 12))
    assert "2 players" in await flow.begin_game(two, again, 1, False)


async def test_double_start_one_round(bot):
    game = await lobby(bot)
    outcomes = await asyncio.gather(
        flow.begin_game(bot, game, 2, False),
        flow.begin_game(bot, game, 4, True),
        return_exceptions=True,
    )
    assert sum(isinstance(o, GameError) for o in outcomes) == 1
    assert sum(isinstance(o, str) for o in outcomes) == 1
    assert len(await rounds_of(bot, game)) == 1 and len(answer_posts(bot)) == 1


async def test_start_game_stores_clean(bot):
    game = await running(bot, clean=True)
    assert game["clean_only"] == 1
    assert (await current(bot, game))["prompt"].startswith("clean prompt")
    assert flow.prompt_mix(game) == "Prompts: clean only."


async def test_clean_game_deals_only_clean(bot):
    game = await running(bot, rounds=5, clean=True)
    for number in range(1, 6):
        if number == 3:
            channel = bot.channel
            bot = make_bot(bot.repo.db)
            bot.channel = channel
            bot.get_channel = lambda cid, channel=channel: channel if cid == CHANNEL_ID else None
        assert (await current(bot, game))["number"] == number
        await play_round(bot, game)
    rows = await rounds_of(bot, game)
    assert len(rows) == 5 and await status(bot, game) == "finished"
    assert all(r["prompt"].startswith("clean prompt") for r in rows)
    assert len({r["prompt"] for r in rows}) == 5
    assert "nsfw prompt" not in everything_public(bot)


async def test_mixed_game_deals_both_kinds(db):
    seen = set()
    for guild in range(1, 61):
        bot = make_bot(db)
        game = await bot.repo.create_game(guild, "Friday", 11, CHANNEL_ID)
        for uid in (11, 12, 13):
            await bot.repo.join(game["id"], uid)
        await flow.begin_game(bot, game, 1, False)
        seen.add((await current(bot, game))["prompt"].split()[0])
        if seen == {"clean", "nsfw"}:
            break
    assert seen == {"clean", "nsfw"}


async def test_clean_game_with_nsfw_only_deck_uses_fallback(db):
    bot = make_bot(db, prompts=[p for p in PROMPTS if p.nsfw])
    game = await running(bot, rounds=4, clean=True)
    for _ in range(4):
        await play_round(bot, game)
    prompts = [r["prompt"] for r in await rounds_of(bot, game)]
    assert len(prompts) == 4 and set(prompts) == set(FALLBACK)
    assert await status(bot, game) == "finished"


@pytest.mark.parametrize("clean", [False, True])
async def test_full_game_repeats_no_prompt(db, clean):
    deck = load_prompts(None)
    bot = make_bot(db, prompts=deck)
    game = await running(bot, rounds=10, clean=clean)
    for number in range(1, 11):
        if number in (2, 5):
            await bot.repo.abandon_round((await current(bot, game))["id"])
            await flow.advance(bot, game)
        await play_round(bot, game)
    rows = await rounds_of(bot, game)
    assert len(rows) == 12 and await status(bot, game) == "finished"
    assert len({r["prompt"] for r in rows}) == 12
    adult = {p.text for p in deck if p.nsfw}
    if clean:
        assert not adult & {r["prompt"] for r in rows}
    assert "after 10 rounds" in recaps(bot)[0]


async def test_progress_edits_keep_view(bot):
    game = await running(bot)
    rnd = await current(bot, game)
    answer_message = message_of(bot, rnd["answer_message_id"])
    (button,) = answer_message.view.children
    await flow.submit_answer(bot, rnd["id"], 11, "first")
    assert "1/3 answered." in answer_message.content
    assert answer_message.view.children == [button]
    assert answer_message.edits == [
        {"content": answer_message.content, "allowed_mentions": NO_MENTIONS}
    ]
    rnd = await play_to_voting(bot, game, {12: "second", 13: "third"})
    vote_message = message_of(bot, rnd["vote_message_id"])
    (ballot,) = vote_message.view.children
    before = len(vote_message.edits)
    await vote(bot, rnd, 11, 12)
    assert "1/3 voted." in vote_message.content
    assert vote_message.view.children == [ballot]
    assert len(vote_message.edits) == before + 1
    assert all("view" not in edit for edit in vote_message.edits)


async def test_all_answered_opens_vote(bot):
    game = await running(bot)
    rnd = await current(bot, game)
    answer_message = message_of(bot, rnd["answer_message_id"])
    seen = []

    async def on_send(message):
        seen.append(answer_message.view is not None and "closed" not in answer_message.content)

    bot.channel.on_send = on_send
    answers = {11: "Sir Sinks-a-Lot", 12: "The Unsinkable II", 13: "Boaty"}
    rnd = await play_to_voting(bot, game, answers)
    assert seen == [True, True]
    (listing,) = list_posts(bot)
    (vote_message,) = vote_posts(bot)
    assert bot.channel.messages.index(listing) < bot.channel.messages.index(vote_message)
    rows = await answers_of(bot, rnd)
    by_position = sorted(rows.values(), key=lambda r: r["position"])
    assert listing.sent.split("\n") == [
        "_ _",
        "⚡ **Round 1 of 2: step 2 of 2, vote**",
        f"## {rnd['prompt']}",
        *[f"`{r['position']}.` {r['answer']}" for r in by_position],
    ]
    assert listing.view is None and listing.kwargs["view"] is None
    for uid in (11, 12, 13):
        assert f"U{uid}" not in listing.sent + vote_message.sent
    (button,) = vote_message.view.children
    assert isinstance(button, BallotButton) and rnd["vote_message_id"] == vote_message.id
    assert "0/3 voted." in vote_message.content and rnd["prompt"] not in vote_message.sent
    assert answer_message.view is None
    assert answer_message.content.endswith("\nAnswering is closed: 3 answers in.")
    live = [m for m in bot.channel.messages if m.view is not None]
    assert live == [vote_message]
    assert rnd["eligible_voters"] == 3 and rnd["closed_at"] is None


async def test_list_packed_then_vote_message(bot):
    game = await running(bot, users=TWELVE, rounds=1)
    rnd = await play_to_voting(bot, game, dict.fromkeys(TWELVE, WORST))
    first, second = list_posts(bot)
    (vote_message,) = vote_posts(bot)
    order = [bot.channel.messages.index(m) for m in (first, second, vote_message)]
    assert order == sorted(order)
    assert len(first.sent) <= 1900 and len(second.sent) <= 1900
    assert "step 2 of 2, vote" in first.sent and "step 2 of 2" not in second.sent
    lines = [line for m in (first, second) for line in m.sent.split("\n") if line[0] == "`"]
    assert lines == [f"`{n}.` " + "\\*" * 100 for n in range(1, 13)]
    assert first.view is None and second.view is None and vote_message.view is not None
    assert rnd["vote_message_id"] == vote_message.id


async def test_vote_deadline_starts_when_posted(bot):
    game = await running(bot)
    rnd = await current(bot, game)
    seen = {}

    async def on_send(message):
        if "Press **Vote**" in (message.sent or ""):
            await expire(bot, "vote_deadline_at")
            stored = await bot.repo.get_round(rnd["id"])
            seen["before"] = stored["vote_deadline_at"]
            seen["id_before"] = stored["vote_message_id"]

    bot.channel.on_send = on_send
    rnd = await play_to_voting(bot, game)
    assert seen == {"before": EARLIER, "id_before": None}
    deadline = parse_iso(rnd["vote_deadline_at"])
    assert 50 <= (deadline - flow.now()).total_seconds() <= 61
    vote_message = message_of(bot, rnd["vote_message_id"])
    assert vote_message.edits == [
        {"content": vote_message.content, "allowed_mentions": NO_MENTIONS}
    ]
    assert STAMP.search(vote_message.content)[1] == str(int(deadline.timestamp()))
    assert STAMP.search(vote_message.sent)[1] != str(int(parse_iso(EARLIER).timestamp()))
    assert await flow.close_overdue(bot) == 0


async def test_vote_cast_before_message_id_is_counted(bot):
    game = await running(bot)
    rnd = await current(bot, game)

    async def on_send(message):
        if "Press **Vote**" in (message.sent or ""):
            rows = await answers_of(bot, rnd)
            await flow.submit_vote(bot, rnd["id"], 11, str(rows[12]["id"]))

    bot.channel.on_send = on_send
    rnd = await play_to_voting(bot, game)
    vote_message = message_of(bot, rnd["vote_message_id"])
    assert "0/3 voted." in vote_message.sent and "1/3 voted." in vote_message.content


async def test_list_post_fails_abandons_round(bot):
    game = await running(bot, users=TWELVE, rounds=2)
    rnd = await current(bot, game)

    async def on_send(message):
        if LIST_LINE.search(message.sent or ""):
            bot.channel.fail_with = unavailable(2)

    bot.channel.on_send = on_send
    rnd = await play_to_voting(bot, game, dict.fromkeys(TWELVE, WORST))
    assert (rnd["outcome"], rnd["vote_message_id"]) == ("abandoned", None)
    (first,) = list_posts(bot)
    assert first.content == "_ _\n" + SKIPPED and first.view is None
    assert vote_posts(bot) == []
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert answer_message.content.endswith("\n" + SKIPPED) and answer_message.view is None
    assert await status(bot, game) == "active" and recaps(bot) == []
    assert await bot.repo.scored_answers(game["id"]) == []


async def test_vote_post_fails_abandons_round(bot):
    game = await running(bot)

    async def on_send(message):
        if LIST_LINE.search(message.sent or ""):
            bot.channel.fail_with = unavailable(2)

    bot.channel.on_send = on_send
    rnd = await play_to_voting(bot, game)
    assert (rnd["outcome"], rnd["vote_message_id"]) == ("abandoned", None)
    (listing,) = list_posts(bot)
    assert listing.content == "_ _\n" + SKIPPED
    assert vote_posts(bot) == []
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert answer_message.content.endswith("\n" + SKIPPED) and answer_message.view is None
    assert await status(bot, game) == "active"
    bot.channel.on_send = None
    assert await flow.resume_stalled(bot, grace=0) == 1
    again = await current(bot, game)
    assert again["id"] != rnd["id"] and again["number"] == 1 and again["answer_message_id"]


async def test_no_answers_ends_game_idle(bot):
    game = await running(bot)
    rnd = await current(bot, game)
    await expire(bot, "answer_deadline_at")
    assert await flow.close_overdue(bot) == 1
    rnd = await bot.repo.get_round(rnd["id"])
    assert rnd["outcome"] == "no_answers"
    (line,) = with_text(bot, "Nobody answered")
    assert line.sent == "_ _\n⏭️ Nobody answered, so round 1 is over."
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert answer_message.content.endswith("\nAnswering is closed: 0 answers in.")
    assert answer_message.view is None
    assert bot.channel.messages.index(line) > bot.channel.messages.index(answer_message)
    (recap,) = recaps(bot)
    assert "is over after 1 round (nobody answered this round)." in recap
    assert "Nobody scored." in recap
    assert await status(bot, game) == "finished"
    assert list_posts(bot) == [] and vote_posts(bot) == []


async def test_one_answer_skips_vote(bot):
    game = await running(bot, rounds=3)
    rnd = await play_to_voting(bot, game, {12: "Sir Sinks-a-Lot"})
    assert rnd["outcome"] == "one_answer" and rnd["vote_deadline_at"] is None
    (line,) = with_text(bot, "Only one answer came in")
    assert line.sent == (
        "_ _\n⏭️ Only one answer came in, so there's no vote and no points this round. "
        "Here it is:\n> Sir Sinks-a-Lot"
    )
    assert "U12" not in everything_public(bot)
    assert list_posts(bot) == [] and vote_posts(bot) == [] and results(bot) == []
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert answer_message.content.endswith("\nAnswering is closed: 1 answer in.")
    assert answer_message.view is None
    assert await bot.repo.scored_answers(game["id"]) == []
    assert await bot.repo.rounds_played(game["id"]) == 1
    second = await current(bot, game)
    assert second["number"] == 2 and second["closed_at"] is None
    assert await status(bot, game) == "active" and len(answer_posts(bot)) == 2


async def test_two_one_answer_rounds_end_game_idle(bot):
    game = await running(bot, rounds=5)
    await play_to_voting(bot, game, {12: "first"})
    await play_to_voting(bot, game, {11: "second"})
    assert await status(bot, game) == "finished"
    (recap,) = recaps(bot)
    assert "is over after 2 rounds (only one answer came in two rounds in a row)." in recap
    assert "Nobody scored." in recap and len(await rounds_of(bot, game)) == 2


async def test_one_answer_then_voted_round_is_not_idle(bot):
    game = await running(bot, rounds=4)
    await play_to_voting(bot, game, {12: "first"})
    await play_round(bot, game)
    await play_to_voting(bot, game, {11: "third"})
    assert await status(bot, game) == "active"
    assert (await current(bot, game))["number"] == 4


async def test_empty_round_line_fails_game_moves_on(bot):
    game = await running(bot, rounds=3)
    rnd = await current(bot, game)
    await flow.submit_answer(bot, rnd["id"], 12, "alone")
    bot.channel.fail_with = unavailable(1)
    assert await flow.close_answering(bot, game, rnd, "deadline")
    assert with_text(bot, "Only one answer came in") == []
    rnd = await bot.repo.get_round(rnd["id"])
    assert rnd["outcome"] == "one_answer" and rnd["closed_at"]
    assert message_of(bot, rnd["answer_message_id"]).view is None
    second = await current(bot, game)
    assert second["number"] == 2 and second["answer_message_id"]
    assert await status(bot, game) == "active"


async def test_identical_answers_kept_apart(bot):
    game = await running(bot, rounds=1)
    rnd = await play_to_voting(bot, game, dict.fromkeys((11, 12, 13), "Boaty"))
    (listing,) = list_posts(bot)
    assert listing.sent.split("\n")[3:] == ["`1.` Boaty", "`2.` Boaty", "`3.` Boaty"]
    rows = await answers_of(bot, rnd)
    assert len({row["id"] for row in rows.values()}) == 3
    click = await press_vote(bot, 11, rnd["id"])
    (menu,) = view_of(click).children
    values = [o.value for o in menu.item.options]
    assert sorted(values) == sorted(str(rows[uid]["id"]) for uid in (12, 13))
    assert sorted(o.label for o in menu.item.options) == sorted(
        f"{rows[uid]['position']}. Boaty" for uid in (12, 13)
    )
    await vote(bot, rnd, 11, 12)
    await vote(bot, rnd, 13, 12)
    await vote(bot, rnd, 12, 13)
    (result,) = results(bot)
    lines = result.split("\n")[3:]
    assert lines == [
        f"`{rows[12]['position']}.` Boaty: **U12**, 2 votes",
        f"`{rows[13]['position']}.` Boaty: **U13**, 1 vote",
        f"`{rows[11]['position']}.` Boaty: **U11**, 0 votes",
    ]


async def test_votes_hidden_until_result(bot):
    game = await running(bot, rounds=1)
    rnd = await play_to_voting(bot, game)
    await vote(bot, rnd, 11, 12)
    await vote(bot, rnd, 12, 11)
    public = everything_public(bot)
    for uid in (11, 12, 13):
        assert f"U{uid}" not in public
    assert not RESULT_LINE.search(public) and "Your vote is on" not in public
    assert "2/3 voted." in public and results(bot) == []
    for message in bot.channel.messages:
        for child in message.view.children if message.view is not None else []:
            assert not hasattr(child.item, "options")
    await vote(bot, rnd, 13, 11)
    (result,) = results(bot)
    assert "**U11**, 2 votes" in result and "**U12**, 1 vote" in result


async def test_everyone_voted_posts_result(bot):
    game = await running(bot)
    rnd = await play_to_voting(bot, game)
    vote_message = message_of(bot, rnd["vote_message_id"])
    seen = []

    async def on_send(message):
        if RESULT in message.sent:
            seen.append(vote_message.view is not None)

    bot.channel.on_send = on_send
    await vote(bot, rnd, 11, 12)
    await vote(bot, rnd, 12, 11)
    assert results(bot) == []
    await vote(bot, rnd, 13, 11)
    assert seen == [True]
    assert vote_message.view is None
    assert vote_message.content == "_ _\n⚡ **Round 1 of 2: step 2 of 2, vote**\nVoting is closed."
    rnd = await bot.repo.get_round(rnd["id"])
    assert rnd["outcome"] == "voted" and rnd["closed_at"]
    (result,) = results(bot)
    assert result.split("\n")[1:3] == [
        "## 🏆 Round 1 of 2: the results",
        f"**{rnd['prompt']}**",
    ]
    assert (await current(bot, game))["number"] == 2


async def test_result_votes_match_rules(bot):
    game = await running(bot, users=FOUR, rounds=2)
    rnd = await play_round(bot, game, votes={11: 12, 12: 13, 13: 12, 14: 12})
    rows = await answers_of(bot, rnd)
    scored = await bot.repo.scored_answers(game["id"], rnd["id"])
    assert {a.author_id: a.votes for a in scored} == {11: 0, 12: 3, 13: 1, 14: 0}
    (result,) = results(bot)
    lines = result.split("\n")
    order = sorted((11, 14), key=lambda uid: rows[uid]["position"])
    assert lines[3:7] == [
        f"`{rows[12]['position']}.` answer of a12: **U12**, 3 votes",
        f"`{rows[13]['position']}.` answer of a13: **U13**, 1 vote",
        *[f"`{rows[uid]['position']}.` answer of a{uid}: **U{uid}**, 0 votes" for uid in order],
    ]
    assert lines[7:] == [
        "Totals: U12 3 points, U13 1 point, U11 0 points, U14 0 points",
        "Round 2 starts now.",
    ]
    assert game_points(scored, FOUR) == [(12, 3), (13, 1), (11, 0), (14, 0)]


async def test_vote_deadline_closes(bot):
    game = await running(bot)
    rnd = await play_to_voting(bot, game)
    await vote(bot, rnd, 11, 12)
    assert await flow.close_overdue(bot) == 0
    await expire(bot, "vote_deadline_at")
    assert await flow.close_overdue(bot) == 1
    assert (await bot.repo.get_round(rnd["id"]))["outcome"] == "voted"
    (result,) = results(bot)
    assert "**U12**, 1 vote" in result and "Totals: U12 1 point, U11 0 points" in result
    assert (await current(bot, game))["number"] == 2
    assert await status(bot, game) == "active"


async def test_no_votes_ends_game_idle(bot):
    game = await running(bot, rounds=3)
    rnd = await play_to_voting(bot, game)
    await expire(bot, "vote_deadline_at")
    assert await flow.close_overdue(bot) == 1
    (result,) = results(bot)
    assert "Totals" not in result and "starts now" not in result
    assert result.count(", 0 votes") == 3
    (recap,) = recaps(bot)
    assert "is over after 1 round (nobody voted this round)." in recap
    assert "Nobody scored." in recap and "Top zinger" not in recap
    assert await status(bot, game) == "finished"
    assert message_of(bot, rnd["vote_message_id"]).view is None


async def test_one_away_player_cannot_end_game(bot):
    game = await running(bot, rounds=2)
    for number in (1, 2):
        rnd = await current(bot, game)
        assert rnd["number"] == number
        for uid in (11, 12):
            await flow.submit_answer(bot, rnd["id"], uid, f"answer of a{uid}")
            assert not await flow.close_step_if_done(bot, rnd["id"])
        await expire(bot, "answer_deadline_at")
        assert await flow.close_overdue(bot) == 1
        rnd = await bot.repo.get_round(rnd["id"])
        assert rnd["eligible_voters"] == 3
        await vote(bot, rnd, 11, 12)
        if number == 1:
            await vote(bot, rnd, 12, 11)
        assert (await bot.repo.get_round(rnd["id"]))["closed_at"] is None
        await expire(bot, "vote_deadline_at")
        assert await flow.close_overdue(bot) == 1
    assert await status(bot, game) == "finished"
    (recap,) = recaps(bot)
    assert "is over after 2 rounds." in recap
    assert "🏆 **U12** wins with 2 points!" in recap and "Also: U11 1 point, U13 0 points" in recap
    assert await bot.repo.game_user_ids(game["id"]) == [11, 12, 13]


async def test_nobody_eligible_closes_at_once(db):
    bot = make_bot(db, min_players=2)
    game = await running(bot, rounds=2)
    rnd = await current(bot, game)
    await flow.join_game(bot, game, 14)
    await flow.join_game(bot, game, 15)
    await flow.submit_answer(bot, rnd["id"], 11, "one")
    await flow.submit_answer(bot, rnd["id"], 12, "two")
    await flow.leave_game(bot, game, 11)
    await flow.leave_game(bot, game, 12)
    assert (await bot.repo.get_round(rnd["id"]))["closed_at"] is None
    await flow.leave_game(bot, game, 13)
    rnd = await bot.repo.get_round(rnd["id"])
    assert (rnd["outcome"], rnd["eligible_voters"]) == ("voted", 0)
    (result,) = results(bot)
    assert "**U11**, 0 votes" in result and "**U12**, 0 votes" in result
    assert await status(bot, game) == "active"
    second = await current(bot, game)
    assert second["number"] == 2 and sorted(await answers_of(bot, second)) == [14, 15]


async def test_multi_round_game(bot):
    game = await running(bot, rounds=3)
    card = await add_card(bot, game)
    for number in (1, 2, 3):
        rnd = await play_round(bot, game)
        assert rnd["number"] == number and rnd["outcome"] == "voted"
    first, second, third = results(bot)
    assert "Totals: U11 2 points, U12 1 point, U13 0 points\nRound 2 starts now." in first
    assert "Totals: U11 4 points, U12 2 points, U13 0 points\nRound 3 starts now." in second
    assert "## 🏆 Round 3 of 3: the results" in third
    assert "Totals" not in third and "starts now" not in third
    (recap,) = recaps(bot)
    assert "is over after 3 rounds." in recap
    assert "🏆 **U11** wins with 6 points!" in recap
    assert "Also: U12 3 points, U13 0 points" in recap
    assert '⚡ Top zinger: "answer of a11" by **U11** (2 votes), for "' in recap
    assert (await rounds_of(bot, game))[0]["prompt"] in recap
    assert await status(bot, game) == "finished"
    assert card.embed.title == "🏁 Friday: finished" and card.view is None
    assert len(answer_posts(bot)) == 3 and len(vote_posts(bot)) == 3


async def test_default_game_is_five_rounds(bot):
    game = await lobby(bot)
    assert DEFAULT_ROUNDS == 5 and game["max_rounds"] == 5
    await flow.begin_game(bot, game, DEFAULT_ROUNDS, False)
    for _ in range(5):
        assert await status(bot, game) == "active"
        await play_round(bot, game)
    assert await status(bot, game) == "finished"
    assert "is over after 5 rounds." in recaps(bot)[0]
    assert len(await rounds_of(bot, game)) == 5


async def test_last_round_then_recap(bot):
    game = await running(bot, rounds=1)
    rnd = await play_round(bot, game)
    texts = bot.channel.texts
    (result,) = [i for i, t in enumerate(texts) if RESULT in t]
    (recap,) = [i for i, t in enumerate(texts) if "is over after" in t]
    assert result < recap
    assert message_of(bot, rnd["vote_message_id"]).content.endswith("Voting is closed.")
    assert all(m.view is None for m in bot.channel.messages)
    assert await flow.close_overdue(bot) == 0 and await flow.resume_stalled(bot, grace=0) == 0


async def test_previews_suppressed(bot):
    game = await running(bot, rounds=2)
    await play_round(bot, game, answers={11: "https://example.com/a", 12: "see example.com"})
    await play_to_voting(bot, game, {13: "https://example.com/b"})
    await flow.finish(bot, await bot.repo.get_game(game["id"]))
    shown = [*list_posts(bot), *with_text(bot, RESULT), *with_text(bot, "Only one answer")]
    shown += with_text(bot, "is over after")
    assert len(shown) == 4
    for message in shown:
        assert message.kwargs["suppress_embeds"] is True, message.sent
    for message in (*answer_posts(bot), *vote_posts(bot)):
        assert message.kwargs["suppress_embeds"] is False


async def test_announce_copy_has_no_answers(bot):
    other = add_announce_channel(bot)
    await bot.guild_settings.set_announce_channel(1, ANNOUNCE_ID)
    game = await running(bot, rounds=1)
    rnd = await play_round(bot, game)
    (recap,) = recaps(bot)
    assert "Top zinger" in recap and rnd["prompt"] in recap and "answer of a11" in recap
    (copy,) = other.texts
    assert copy.split("\n") == [
        "_ _",
        "🏁 Zingers game **Friday** is over after 1 round.",
        "🏆 **U11** wins with 2 points!",
    ]
    assert "Top zinger" not in copy and "answer of" not in copy and not DEALT.search(copy)
    same = make_bot(bot.repo.db)
    await same.guild_settings.set_announce_channel(1, CHANNEL_ID)
    again = await running(same, rounds=1)
    await play_round(same, again)
    assert len(recaps(same)) == 1


async def test_lost_game_channel_sends_no_answers_to_announce(bot):
    other = add_announce_channel(bot)
    await bot.guild_settings.set_announce_channel(1, ANNOUNCE_ID)
    game = await running(bot, rounds=3)
    await play_round(bot, game)
    rnd = await current(bot, game)
    await flow.submit_answer(bot, rnd["id"], 12, "a lonely answer")
    lose_game_channel(bot, other)
    assert await flow.close_answering(bot, game, rnd, "deadline")
    assert await status(bot, game) == "finished"
    (copy,) = other.texts
    assert "is over after 2 rounds (I couldn't post in the game channel)." in copy
    assert "🏆 **U11** wins with 2 points!" in copy
    assert "answer" not in copy and "Top zinger" not in copy and not DEALT.search(copy)


async def test_end_during_answering_abandons(bot):
    game = await running(bot)
    card = await add_card(bot, game)
    rnd = await current(bot, game)
    await flow.submit_answer(bot, rnd["id"], 11, "never to be seen")
    assert await flow.finish(bot, game, note="ended by U11")
    rnd = await bot.repo.get_round(rnd["id"])
    assert rnd["outcome"] == "abandoned"
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert answer_message.view is None and answer_message.content.endswith("\n" + ENDED)
    assert "never to be seen" not in everything_public(bot)
    assert list_posts(bot) == [] and vote_posts(bot) == [] and results(bot) == []
    (recap,) = recaps(bot)
    assert "is over after 0 rounds (ended by U11)." in recap and "Nobody scored." in recap
    assert card.embed.title == "🏁 Friday: finished"
    assert await flow.submit_answer(bot, rnd["id"], 12, "late") == "That game is over."


async def test_end_during_voting_posts_result_before_recap(bot):
    game = await running(bot, rounds=3)
    rnd = await play_to_voting(bot, game)
    await vote(bot, rnd, 11, 12)
    assert await flow.finish(bot, game, note="ended by U11")
    texts = bot.channel.texts
    (result,) = [i for i, t in enumerate(texts) if RESULT in t]
    (recap,) = [i for i, t in enumerate(texts) if "is over after" in t]
    assert result < recap
    assert "**U12**, 1 vote" in texts[result] and "Totals" not in texts[result]
    assert "is over after 1 round (ended by U11)." in texts[recap]
    assert "🏆 **U12** wins with 1 point!" in texts[recap]
    assert (await bot.repo.get_round(rnd["id"]))["outcome"] == "voted"
    vote_message = message_of(bot, rnd["vote_message_id"])
    assert vote_message.view is None and vote_message.content.endswith("Voting is closed.")
    assert len(await rounds_of(bot, game)) == 1


@pytest.mark.parametrize("during", ["answer", "list", "vote"])
async def test_end_racing_step_post_closes_message(bot, during):
    game = await lobby(bot, users=TWELVE)
    triggers = {
        "answer": lambda sent: flow.ANSWER_STEP in sent,
        "list": lambda sent: bool(LIST_LINE.search(sent)),
        "vote": lambda sent: "Press **Vote**" in sent,
    }
    fired = []

    async def on_send(message):
        if not fired and triggers[during](message.sent or ""):
            fired.append(len(bot.channel.messages))
            await flow.finish(bot, await bot.repo.get_game(game["id"]), note="ended by U11")

    bot.channel.on_send = on_send
    await flow.begin_game(bot, game, 3, False)
    if during != "answer":
        await play_to_voting(bot, game, dict.fromkeys(TWELVE, WORST))
    assert fired and await status(bot, game) == "finished"
    (recap,) = [m for m in bot.channel.messages if "is over after" in (m.sent or "")]
    after = bot.channel.messages[bot.channel.messages.index(recap) + 1 :]
    assert all(STANDINGS in m.sent for m in after) and len(after) <= 1
    assert all(m.view is None for m in bot.channel.messages)
    (answer_message,) = answer_posts(bot)
    assert answer_message.content.endswith("\n" + ENDED)
    (rnd,) = await rounds_of(bot, game)
    if during == "answer":
        assert rnd["outcome"] == "abandoned" and rnd["answer_message_id"] == answer_message.id
        assert list_posts(bot) == [] and results(bot) == []
    else:
        assert rnd["outcome"] == "voted" and len(results(bot)) >= 1
        assert len(list_posts(bot)) == (1 if during == "list" else 2)
    if during == "list":
        assert vote_posts(bot) == []
        assert list_posts(bot)[0].content == list_posts(bot)[0].sent
    if during == "vote":
        (vote_message,) = vote_posts(bot)
        assert vote_message.content.endswith("Voting is closed.")
    assert await flow.close_overdue(bot) == 0


async def test_leave_below_minimum_during_answering(bot):
    game = await running(bot)
    rnd = await current(bot, game)
    await flow.submit_answer(bot, rnd["id"], 11, "unseen")
    reply = await flow.leave_game(bot, game, 13)
    assert reply == "You've left. Your answers and votes so far still count."
    assert await status(bot, game) == "finished"
    (recap,) = recaps(bot)
    assert "is over after 0 rounds (too few players left)." in recap
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert answer_message.view is None and answer_message.content.endswith("\n" + ENDED)
    assert "unseen" not in everything_public(bot)
    assert "🚪 **U13** left. 2 players remain." in bot.channel.texts[-2]


async def test_leave_below_minimum_during_voting(bot):
    game = await running(bot, rounds=3)
    rnd = await play_to_voting(bot, game)
    await vote(bot, rnd, 13, 11)
    await flow.leave_game(bot, game, 13)
    texts = bot.channel.texts
    (result,) = [i for i, t in enumerate(texts) if RESULT in t]
    (recap,) = [i for i, t in enumerate(texts) if "is over after" in t]
    assert result < recap
    assert "**U11**, 1 vote" in texts[result]
    assert "is over after 1 round (too few players left)." in texts[recap]
    assert "🏆 **U11** wins with 1 point!" in texts[recap]
    assert message_of(bot, rnd["vote_message_id"]).view is None
    assert await status(bot, game) == "finished"


async def test_double_finish_one_recap(bot):
    game = await running(bot)
    await play_to_voting(bot, game)
    outcomes = await asyncio.gather(flow.finish(bot, game), flow.finish(bot, game))
    assert sorted(outcomes) == [False, True]
    assert len(recaps(bot)) == 1 and len(results(bot)) == 1
    assert not await flow.finish(bot, game)
    assert len(recaps(bot)) == 1


async def test_post_retries_once(bot, caplog):
    game = await lobby(bot)
    bot.channel.fail_with = unavailable(1)
    with caplog.at_level(logging.WARNING):
        await flow.begin_game(bot, game, 2, False)
    rnd = await current(bot, game)
    assert rnd["answer_message_id"] and rnd["closed_at"] is None
    assert len(answer_posts(bot)) == 1
    assert any("could not post a step (attempt 1)" in r.getMessage() for r in caplog.records)
    assert not DEALT.search("\n".join(r.getMessage() for r in caplog.records))


async def test_answer_post_fails_twice_abandons_round(bot):
    game = await lobby(bot)
    bot.channel.fail_with = unavailable(2)
    await flow.begin_game(bot, game, 2, False)
    (rnd,) = await rounds_of(bot, game)
    assert rnd["outcome"] == "abandoned" and rnd["answer_message_id"] is None
    assert await status(bot, game) == "active" and answer_posts(bot) == []
    assert await flow.resume_stalled(bot) == 0
    assert await flow.resume_stalled(bot, grace=0) == 1
    second = await current(bot, game)
    assert second["number"] == 1 and second["answer_message_id"]
    assert second["prompt"] != rnd["prompt"]


async def test_three_abandoned_rounds_end_game(bot):
    game = await lobby(bot)
    bot.channel.fail_with = unavailable(6)
    await flow.begin_game(bot, game, 2, False)
    for expected in (2, 3):
        assert await flow.resume_stalled(bot, grace=0) == 1
        assert len(await rounds_of(bot, game)) == expected
        assert await status(bot, game) == "active"
    assert bot.channel.fail_with == []
    assert await flow.resume_stalled(bot, grace=0) == 1
    rows = await rounds_of(bot, game)
    assert [r["outcome"] for r in rows] == ["abandoned"] * 3
    assert await status(bot, game) == "finished"
    (recap,) = recaps(bot)
    assert "is over after 0 rounds (I couldn't post in the game channel)." in recap
    assert answer_posts(bot) == []


async def test_abandoned_round_not_idle(bot):
    game = await running(bot, rounds=3)
    first = await current(bot, game)
    await bot.repo.abandon_round(first["id"])
    assert await flow.idle_note(bot, game) is None
    await flow.advance(bot, game)
    await play_round(bot, game)
    second = await current(bot, game)
    assert second["number"] == 2
    await bot.repo.abandon_round(second["id"])
    assert await flow.idle_note(bot, game) is None
    await flow.advance(bot, game)
    third = await current(bot, game)
    assert third["number"] == 2 and third["closed_at"] is None
    assert await status(bot, game) == "active" and recaps(bot) == []
    await flow.advance(bot, game)
    assert (await current(bot, game))["id"] == third["id"]


@pytest.mark.parametrize("during", ["answer", "list", "vote"])
async def test_channel_gone_ends_game(bot, during):
    game = await lobby(bot)
    gone = [http_error(discord.Forbidden if during != "list" else discord.NotFound, 403)]
    if during == "answer":
        bot.channel.fail_with = list(gone)
        await flow.begin_game(bot, game, 2, False)
    else:
        await flow.begin_game(bot, game, 2, False)
        if during == "vote":

            async def on_send(message):
                if LIST_LINE.search(message.sent or "") and gone:
                    bot.channel.fail_with = [gone.pop()]

            bot.channel.on_send = on_send
        rnd = await current(bot, game)
        for uid in (11, 12, 13):
            await flow.submit_answer(bot, rnd["id"], uid, f"answer of a{uid}")
        if during == "list":
            bot.channel.fail_with = list(gone)
        await flow.close_step_if_done(bot, rnd["id"])
    assert await status(bot, game) == "finished"
    (recap,) = recaps(bot)
    assert "(I couldn't post in the game channel)." in recap
    assert vote_posts(bot) == []
    assert all(m.view is None for m in bot.channel.messages)
    assert len(await rounds_of(bot, game)) == 1
    assert await flow.resume_stalled(bot, grace=0) == 0


async def test_unreachable_channel_ends_game(bot):
    game = await lobby(bot)
    lose_game_channel(bot)
    await flow.begin_game(bot, game, 2, False)
    assert await status(bot, game) == "finished"
    (rnd,) = await rounds_of(bot, game)
    assert rnd["outcome"] == "abandoned" and bot.channel.messages == []


async def test_close_overdue_each_step(bot):
    game = await running(bot)
    rnd = await current(bot, game)
    assert await flow.close_overdue(bot) == 0
    for uid in (11, 12):
        await flow.submit_answer(bot, rnd["id"], uid, f"answer of a{uid}")
    await expire(bot, "answer_deadline_at")
    assert await flow.close_overdue(bot) == 1
    rnd = await bot.repo.get_round(rnd["id"])
    assert rnd["answer_closed_at"] and rnd["vote_message_id"] and rnd["closed_at"] is None
    assert len(list_posts(bot)) == 1 and len(vote_posts(bot)) == 1
    assert await flow.close_overdue(bot) == 0
    await vote(bot, rnd, 13, 11)
    await expire(bot, "vote_deadline_at")
    assert await flow.close_overdue(bot) == 1
    assert (await bot.repo.get_round(rnd["id"]))["outcome"] == "voted"
    assert len(results(bot)) == 1 and (await current(bot, game))["number"] == 2
    assert await flow.close_overdue(bot) == 0


async def test_zero_second_timers_close_on_the_sweep(db):
    bot = make_bot(db, answer_seconds=0, vote_seconds=0)
    game = await running(bot, rounds=1)
    rnd = await current(bot, game)
    for uid in (11, 12):
        await flow.submit_answer(bot, rnd["id"], uid, f"answer of a{uid}")
    assert await flow.close_overdue(bot) == 2
    assert (await bot.repo.get_round(rnd["id"]))["outcome"] == "voted"
    assert await status(bot, game) == "finished"


async def test_overdue_without_message_is_abandoned(bot):
    game = await lobby(bot)
    await bot.repo.start_game(game["id"], 2, False)
    crashed = await bot.repo.begin_round(game["id"], "clean prompt 1", EARLIER)
    assert await flow.close_overdue(bot) == 1
    assert (await bot.repo.get_round(crashed["id"]))["outcome"] == "abandoned"
    rnd = await current(bot, game)
    assert rnd["id"] != crashed["id"] and rnd["number"] == 1 and rnd["answer_message_id"]
    assert await flow.idle_note(bot, game) is None

    for uid in (11, 12):
        await flow.submit_answer(bot, rnd["id"], uid, f"answer of a{uid}")
    assert await bot.repo.close_answers(rnd["id"], random.Random(1), EARLIER) == 2
    assert await flow.close_overdue(bot) == 1
    rnd = await bot.repo.get_round(rnd["id"])
    assert (rnd["outcome"], rnd["vote_message_id"]) == ("abandoned", None)
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert answer_message.view is None and answer_message.content.endswith("\n" + SKIPPED)
    assert list_posts(bot) == [] and vote_posts(bot) == [] and results(bot) == []
    assert "answer of" not in everything_public(bot)
    third = await current(bot, game)
    assert third["number"] == 1 and third["closed_at"] is None and third["answer_message_id"]
    assert await status(bot, game) == "active" and recaps(bot) == []


async def test_resume_stalled_after_crash_between_rounds(bot):
    game = await lobby(bot)
    await bot.repo.start_game(game["id"], 3, False)
    assert await flow.resume_stalled(bot) == 0
    assert await flow.resume_stalled(bot, grace=0) == 1
    rnd = await current(bot, game)
    assert rnd["number"] == 1 and rnd["answer_message_id"]
    assert await flow.resume_stalled(bot, grace=0) == 0
    rnd = await play_to_voting(bot, game)
    assert await flow.resume_stalled(bot, grace=0) == 0
    await vote(bot, rnd, 11, 12)
    assert await bot.repo.close_vote(rnd["id"])
    assert await flow.resume_stalled(bot) == 0
    assert await flow.resume_stalled(bot, grace=0) == 1
    second = await current(bot, game)
    assert second["number"] == 2 and second["answer_message_id"]


async def test_sweep_survives_errors(bot, monkeypatch, caplog):
    cog = SimpleNamespace(bot=bot)
    calls = []

    async def broken(bot):
        calls.append("overdue")
        raise RuntimeError("boom")

    monkeypatch.setattr("gaminator.games.zingers.events.close_overdue", broken)
    with caplog.at_level(logging.ERROR):
        await ZingersEvents.sweep.coro(cog)
    assert calls == ["overdue"]
    assert any("zingers sweep failed" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_late_joiner_in_from_next_round(bot):
    game = await running(bot, rounds=2)
    card = await add_card(bot, game)
    rnd = await current(bot, game)
    assert await flow.join_game(bot, game, 14) == "You're in from the next round."
    assert "🙋 **U14** joined and is in from the next round." in bot.channel.texts[-1]
    assert card_names(card) == ["U11", "U12", "U13", "U14"]
    assert await bot.repo.answer_progress(rnd["id"]) == (0, 3)
    assert "0/3 answered." in message_of(bot, rnd["answer_message_id"]).content
    assert await flow.submit_answer(bot, rnd["id"], 14, "early") == (
        "You joined during this round, so you're in from the next one."
    )
    rnd = await play_to_voting(bot, game)
    assert rnd["eligible_voters"] == 3
    text, options = await flow.ballot_for(bot, rnd["id"], 14)
    assert text == "You joined during this round, so you're in from the next one."
    assert options == []
    for voter, author in ((11, 12), (12, 11), (13, 11)):
        await vote(bot, rnd, voter, author)
    second = await current(bot, game)
    assert sorted(await answers_of(bot, second)) == [11, 12, 13, 14]
    assert "0/4 answered." in message_of(bot, second["answer_message_id"]).content
    assert (await flow.submit_answer(bot, second["id"], 14, "now")).startswith("Saved.")


async def test_rejoin_same_round_continues(bot):
    game = await running(bot, users=FOUR)
    rnd = await current(bot, game)
    await flow.submit_answer(bot, rnd["id"], 14, "before leaving")
    await flow.leave_game(bot, game, 14)
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert "0/3 answered." in answer_message.content
    assert await flow.join_game(bot, game, 14) == "You're back in."
    assert "🙋 **U14** joined." in bot.channel.texts[-1]
    assert "1/4 answered." in answer_message.content and answer_message.view is not None
    assert (await flow.submit_answer(bot, rnd["id"], 14, "changed")).startswith("Saved.")
    rnd = await play_to_voting(bot, game, {11: "a", 12: "b", 13: "c"})
    assert rnd["eligible_voters"] == 4
    assert (await vote(bot, rnd, 14, 11)).startswith("Your vote is on answer")


async def test_join_between_rounds(bot):
    game = await running(bot, rounds=2)
    first = await current(bot, game)
    await bot.repo.abandon_round(first["id"])
    assert await flow.join_game(bot, game, 14) == "You're in."
    assert bot.channel.texts[-1] == "_ _\n🙋 **U14** joined."
    await flow.advance(bot, game)
    assert sorted(await answers_of(bot, await current(bot, game))) == [11, 12, 13, 14]


async def test_join_refusals(bot):
    game = await lobby(bot, users=TWELVE)
    assert len(TWELVE) == MAX_PLAYERS
    with pytest.raises(GameError, match="You're already in."):
        await flow.join_game(bot, game, 11)
    with pytest.raises(GameError, match=r"The game is full \(12 players\)."):
        await flow.join_game(bot, game, 99)
    await flow.begin_game(bot, game, 1, False)
    started = await bot.repo.get_game(game["id"])
    with pytest.raises(GameError, match=r"The game is full \(12 players\)."):
        await flow.join_game(bot, started, 99)
    await flow.finish(bot, started)
    for stale in (game, started, await bot.repo.get_game(game["id"])):
        if stale["status"] == "finished":
            with pytest.raises(GameError, match="That game is over."):
                await flow.join_game(bot, stale, 99)
            with pytest.raises(GameError, match="That game is over."):
                await flow.leave_game(bot, stale, 11)
    with pytest.raises(GameError, match="You're not in this game."):
        await flow.leave_game(bot, started, 99)


async def test_lobby_join_and_leave_lines(bot):
    game = await lobby(bot, users=(11,))
    assert await flow.join_game(bot, game, 12) == "You're in."
    assert bot.channel.texts[-1] == (
        "_ _\n🙋 **U12** joined Zingers game **Friday**. "
        "2 of at least 3 players signed up, 1 more needed to start."
    )
    assert await flow.leave_game(bot, game, 12) == "You've left the game."
    assert "🚪 **U12** left Zingers game **Friday**." in bot.channel.texts[-1]


async def test_leave_during_answering_closes_when_rest_answered(bot):
    game = await running(bot, users=FOUR)
    rnd = await current(bot, game)
    for uid in (11, 12, 13):
        await flow.submit_answer(bot, rnd["id"], uid, f"answer of a{uid}")
        assert not await flow.close_step_if_done(bot, rnd["id"])
    await flow.leave_game(bot, game, 14)
    rnd = await bot.repo.get_round(rnd["id"])
    assert rnd["answer_closed_at"] and rnd["vote_message_id"] and rnd["eligible_voters"] == 3
    assert "0/3 voted." in message_of(bot, rnd["vote_message_id"]).content
    assert "🚪 **U14** left. 3 players remain." in "\n".join(bot.channel.texts)


async def test_leave_during_answering_updates_progress(bot):
    game = await running(bot, users=FOUR)
    rnd = await current(bot, game)
    await flow.submit_answer(bot, rnd["id"], 11, "one")
    await flow.leave_game(bot, game, 14)
    answer_message = message_of(bot, rnd["answer_message_id"])
    assert "1/3 answered." in answer_message.content and answer_message.view is not None
    assert (await bot.repo.get_round(rnd["id"]))["answer_closed_at"] is None


async def test_leavers_answer_still_scores(bot):
    game = await running(bot, users=FOUR, rounds=1)
    rnd = await current(bot, game)
    await flow.submit_answer(bot, rnd["id"], 14, "the leaver's line")
    await flow.leave_game(bot, game, 14)
    rnd = await play_to_voting(bot, game)
    assert rnd["eligible_voters"] == 3
    (listing,) = list_posts(bot)
    rows = await answers_of(bot, rnd)
    assert f"`{rows[14]['position']}.` the leaver's line" in listing.sent
    assert "U14" not in listing.sent
    text, options = await flow.ballot_for(bot, rnd["id"], 14)
    assert text == "You've left the game." and options == []
    assert await vote(bot, rnd, 14, 11) == "You've left the game."
    for voter in (11, 12, 13):
        await vote(bot, rnd, voter, 14)
    (result,) = results(bot)
    assert f"`{rows[14]['position']}.` the leaver's line: **U14**, 3 votes" in result.split("\n")[3]
    (recap,) = recaps(bot)
    assert "🏆 **U14** wins with 3 points!" in recap
    assert 'Top zinger: "the leaver\'s line" by **U14** (3 votes)' in recap


async def test_leave_during_voting_closes(bot):
    game = await running(bot, users=FOUR)
    rnd = await play_to_voting(bot, game)
    for voter, author in ((11, 12), (12, 11), (13, 11)):
        await vote(bot, rnd, voter, author)
    assert (await bot.repo.get_round(rnd["id"]))["closed_at"] is None
    vote_message = message_of(bot, rnd["vote_message_id"])
    assert "3/4 voted." in vote_message.content
    await flow.leave_game(bot, game, 14)
    assert (await bot.repo.get_round(rnd["id"]))["outcome"] == "voted"
    assert len(results(bot)) == 1 and vote_message.view is None
    assert (await current(bot, game))["number"] == 2
    assert sorted(await answers_of(bot, await current(bot, game))) == [11, 12, 13]


async def test_leavers_vote_still_counts(bot):
    game = await running(bot, users=FOUR, rounds=1)
    rnd = await play_to_voting(bot, game)
    await vote(bot, rnd, 14, 13)
    await flow.leave_game(bot, game, 14)
    vote_message = message_of(bot, rnd["vote_message_id"])
    assert "0/3 voted." in vote_message.content and vote_message.view is not None
    assert await vote(bot, rnd, 14, 12) == "You've left the game."
    for voter, author in ((11, 12), (12, 11), (13, 11)):
        await vote(bot, rnd, voter, author)
    (result,) = results(bot)
    assert "**U13**, 1 vote" in result and "**U11**, 2 votes" in result
    assert "Also: U12 1 point, U13 1 point, U14 0 points" in recaps(bot)[0]


async def test_leave_ends_game(bot):
    game = await lobby(bot, users=(11,))
    card = await add_card(bot, game)
    assert await flow.leave_game(bot, game, 11) == "You've left the game."
    assert await status(bot, game) == "finished"
    assert bot.channel.texts[-1] == "_ _\n🚫 Zingers game **Friday** was cancelled (everyone left)."
    assert card.embed.title == "🏁 Friday: cancelled" and card.view is None
    assert recaps(bot) == []
    two = make_bot(bot.repo.db, min_players=2)
    again = await running(two, users=(11, 12), rounds=2)
    await flow.leave_game(two, again, 12)
    assert await status(two, again) == "finished"
    assert "(too few players left)" in recaps(two)[0]


async def test_host_handover(bot):
    game = await lobby(bot)
    card = await add_card(bot, game)
    await flow.leave_game(bot, game, 11)
    assert (await bot.repo.get_game(game["id"]))["host_id"] == 12
    assert bot.channel.texts[-1] == "_ _\n👑 **U12** is now the host."
    assert "Host: **U12**" in card.embed.description
    await flow.join_game(bot, game, 11)
    await flow.begin_game(bot, await bot.repo.get_game(game["id"]), 2, False)
    await flow.leave_game(bot, await bot.repo.get_game(game["id"]), 12)
    assert (await bot.repo.get_game(game["id"]))["host_id"] == 11
    assert await status(bot, game) == "finished"


async def test_require_host_or_admin(bot):
    game = await lobby(bot)
    await require_host_or_admin(interaction_for(bot, 11), game)
    await require_host_or_admin(interaction_for(bot, 50, manage_guild=True), game)
    with pytest.raises(NotGameAdmin):
        await require_host_or_admin(interaction_for(bot, 12), game)
    await bot.guild_settings.set_admin_role(1, 900)
    member = interaction_for(bot, 12)
    member.user = MagicMock(spec=discord.Member)
    member.user.id = 12
    member.user.get_role = lambda role_id: object() if role_id == 900 else None
    await require_host_or_admin(member, game)


async def test_no_pings(bot):
    game = await lobby(bot, users=FOUR)
    await add_card(bot, game)
    await flow.join_game(bot, game, 15)
    await flow.begin_game(bot, game, 2, False)
    await play_round(bot, game, answers={11: "@everyone look", 12: "<@1> and <@&2>", 13: "@here"})
    await flow.leave_game(bot, game, 11)
    await play_to_voting(bot, game, {12: "only me @everyone"})
    await flow.finish(bot, await bot.repo.get_game(game["id"]), note="ended by <@1>")
    public = everything_public(bot)
    assert "@everyone look" in public and "<@1> and <@&2>" in public
    for message in bot.channel.messages[1:]:
        assert message.kwargs["allowed_mentions"] is NO_MENTIONS, message.sent
    edits = [edit for message in bot.channel.messages for edit in message.edits]
    assert len(edits) > 8
    assert all(edit["allowed_mentions"] is NO_MENTIONS for edit in edits)


async def status_of(bot, user_id):
    """Run ``/gaminator zingers status`` for a user. Returns the private reply's text."""
    interaction = interaction_for(bot, user_id)
    await player.status.callback(interaction)
    interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    (sent,) = interaction.followup.send.await_args_list
    assert sent.kwargs["ephemeral"] is True and sent.kwargs["allowed_mentions"] is NO_MENTIONS
    return STAMPS.sub("<t>", sent.args[0])


async def test_status_open_lobby(bot):
    game = await lobby(bot, users=(11, 12))
    assert await status_of(bot, 11) == (
        "Zingers game **Friday**, hosted by **U11**.\n"
        "**Players (2):** U11, U12\n"
        "Sign-ups are open. It needs at least 3 to start."
    )
    assert "Prompts" not in await status_of(bot, 99)
    await bot.repo.finish_game(game["id"])


async def test_status_answering(bot):
    game = await running(bot, rounds=3)
    rnd = await current(bot, game)
    await flow.join_game(bot, game, 14)
    await flow.submit_answer(bot, rnd["id"], 11, "a secret answer")
    head = (
        "Zingers game **Friday**, hosted by **U11**.\n"
        "**Players (4):** U11, U12, U13, U14\n"
        "Prompts: mixed, some are NSFW.\n"
        "Round 1 of 3: answering. 1/3 answered. Closes <t>."
    )
    assert await status_of(bot, 11) == head
    assert await status_of(bot, 12) == f"{head}\n{OWES_ANSWER}"
    assert await status_of(bot, 14) == head
    assert await status_of(bot, 99) == head
    await flow.leave_game(bot, game, 13)
    left = await status_of(bot, 13)
    assert OWES_ANSWER not in left and "1/2 answered." in left
    for uid in (11, 12, 13, 14, 99):
        text = await status_of(bot, uid)
        assert rnd["prompt"] not in text and "a secret answer" not in text


async def test_status_voting(bot):
    game = await running(bot, rounds=3)
    rnd = await play_to_voting(bot, game, {11: "secret one", 12: "secret two"})
    await vote(bot, rnd, 11, 12)
    head = (
        "Zingers game **Friday**, hosted by **U11**.\n"
        "**Players (3):** U11, U12, U13\n"
        "Prompts: mixed, some are NSFW.\n"
        "Round 1 of 3: voting. 1/3 voted. Closes <t>."
    )
    assert await status_of(bot, 11) == head
    assert await status_of(bot, 12) == f"{head}\n{OWES_VOTE}"
    assert await status_of(bot, 13) == f"{head}\n{OWES_VOTE}"
    assert await status_of(bot, 99) == head
    for uid in (11, 12, 13, 99):
        text = await status_of(bot, uid)
        assert rnd["prompt"] not in text and "secret" not in text
        assert "answer **" not in text


async def test_status_between_rounds(bot):
    game = await running(bot, rounds=3, clean=True)
    await bot.repo.abandon_round((await current(bot, game))["id"])
    assert await status_of(bot, 11) == (
        "Zingers game **Friday**, hosted by **U11**.\n"
        "**Players (3):** U11, U12, U13\n"
        "Prompts: clean only.\n"
        "The next round is on its way."
    )


async def test_status_clean_and_mixed(bot):
    game = await running(bot, clean=True)
    assert "\nPrompts: clean only.\n" in await status_of(bot, 12)
    await flow.finish(bot, game)
    await running(bot, clean=False)
    assert "\nPrompts: mixed, some are NSFW.\n" in await status_of(bot, 12)


async def test_rules_command_shows_the_mix(bot):
    click = interaction_for(bot, 99)
    await player.rules.callback(click)
    assert reply_of(click) == flow.rules_text(flow.DEFAULT_GAME, 90, 60, 3)
    assert click.response.send_message.await_args.kwargs["ephemeral"] is True
    game = await running(bot, clean=True)
    again = interaction_for(bot, 99)
    await player.rules.callback(again)
    assert reply_of(again) == flow.rules_text(game, 90, 60, 3)
    assert "• Prompts: clean only." in reply_of(again)


async def test_end_command(bot):
    game = await running(bot)
    refused = interaction_for(bot, 12)
    with pytest.raises(NotGameAdmin):
        await player.end.callback(refused)
    assert await status(bot, game) == "active"
    host = interaction_for(bot, 11)
    await player.end.callback(host)
    assert reply_of(host) == "Zingers game **Friday** has ended."
    assert "(ended by U11)" in recaps(bot)[0]
    open_game = await lobby(bot)
    admin = interaction_for(bot, 50, manage_guild=True)
    await player.end.callback(admin)
    assert await status(bot, open_game) == "finished"
    assert "was cancelled (ended by U50)." in bot.channel.texts[-1]


async def test_start_command_passes_rounds_and_clean(bot):
    game = await lobby(bot)
    refused = interaction_for(bot, 12)
    with pytest.raises(NotGameAdmin):
        await player.start.callback(refused, 3, True)
    host = interaction_for(bot, 11)
    await player.start.callback(host, 7, True)
    assert "has started with 3 players and 7 rounds." in reply_of(host)
    assert host.followup.send.await_args.kwargs["ephemeral"] is True
    game = await bot.repo.get_game(game["id"])
    assert (game["max_rounds"], game["clean_only"]) == (7, 1)


def text_channel():
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = CHANNEL_ID
    return channel


async def test_create_posts_card_and_host_note(bot):
    other = add_announce_channel(bot)
    await bot.guild_settings.set_announce_channel(1, ANNOUNCE_ID)
    interaction = interaction_for(bot, 11)
    interaction.channel = text_channel()

    async def original_response():
        return await bot.channel.send("card")

    interaction.original_response = original_response
    await player.create.callback(interaction, "Friday")
    game = await bot.repo.get_current_game(1)
    assert (game["name"], game["host_id"], game["channel_id"]) == ("Friday", 11, CHANNEL_ID)
    card_call, note_call = interaction.response.send_message.await_args_list
    embed = card_call.kwargs["embed"]
    assert embed.title == "⚡ Friday: sign-ups open" and "Prompts:" not in embed.fields[0].value
    assert "NSFW" not in embed.fields[0].value and "clean" not in embed.fields[0].value
    assert card_call.kwargs["allowed_mentions"] is NO_MENTIONS
    assert [c.item.label for c in card_call.kwargs["view"].children] == [
        "Join",
        "Leave",
        "Rules",
        "Start",
    ]
    assert note_call.kwargs["ephemeral"] is True
    note = note_call.args[0]
    assert note == player.host_note(3)
    assert (
        "Press **Start** for 5 rounds with mixed prompts, some NSFW, or run "
        "`/gaminator zingers start clean:true` for clean prompts only. `rounds:` picks 1 to 10."
    ) in note
    assert game["lobby_message_id"] == bot.channel.messages[0].id
    assert other.texts == [
        "⚡ A new Zingers game **Friday** is open in <#555>! Use `/gaminator zingers join` to play."
    ]
    again = interaction_for(bot, 12)
    again.channel = text_channel()
    with pytest.raises(GameError, match="There's already a Zingers game on this server."):
        await player.create.callback(again, None)
    dm = interaction_for(bot, 12)
    dm.channel = MagicMock(spec=discord.DMChannel)
    await bot.repo.finish_game(game["id"])
    with pytest.raises(GameError, match="Run this in a text channel or a thread."):
        await player.create.callback(dm, None)


async def test_join_and_leave_commands(bot):
    game = await lobby(bot, users=(11,))
    joined = interaction_for(bot, 12)
    await player.join.callback(joined)
    assert reply_of(joined) == "You're in."
    assert joined.followup.send.await_args.kwargs["ephemeral"] is True
    left = interaction_for(bot, 12)
    await player.leave.callback(left)
    assert reply_of(left) == "You've left the game."
    assert len(await bot.repo.list_players(game["id"], active_only=True)) == 1


def test_deck_for_tests_has_both_kinds():
    assert sum(p.nsfw for p in PROMPTS) == 40 and sum(not p.nsfw for p in PROMPTS) == 40
    assert PROMPTS[0] == Prompt("clean prompt 0")


async def play_finished_game(bot, guild_id=1):
    """A one-round game played to its recap: U11 gets 2 votes, U12 gets 1."""
    game = await bot.repo.create_game(guild_id, "Friday", 11, CHANNEL_ID)
    for uid in (11, 12, 13):
        await bot.repo.join(game["id"], uid)
    await flow.begin_game(bot, game, 1, False)
    await play_round(bot, game)
    assert await status(bot, game) == "finished"
    return game


async def test_leaderboard_reply(bot):
    assert await flow.leaderboard_reply(bot, 1, 11) == (
        "No finished Zingers games yet. Start one with `/gaminator zingers create`."
    )
    assert await flow.leaderboard_reply(bot, 1, 11, 12) == (
        "**U12** hasn't played a finished game yet."
    )
    await play_finished_game(bot)
    text = await flow.leaderboard_reply(bot, 1, 13)
    assert text.split("\n") == [
        "_ _",
        "## 🏆 Zingers: all-time standings",
        "`1.` **U11**: 1 game won, 2 points, 1 played",
        "`2.` **U12**: 0 games won, 1 point, 1 played",
        "`3.` **U13**: 0 games won, 0 points, 1 played",
    ]
    assert await flow.leaderboard_reply(bot, 1, 13, 11) == (
        "**U11**: 1 game won, 2 points, 1 played"
    )
    assert await flow.leaderboard_reply(bot, 1, 13, 99) == (
        "**U99** hasn't played a finished game yet."
    )
    assert "No finished Zingers games yet." in await flow.leaderboard_reply(bot, 2, 13)
    assert "answer of" not in text and not DEALT.search(text)


async def test_leaderboard_ignores_running_game(bot):
    game = await running(bot)
    await play_round(bot, game)
    assert await status(bot, game) == "active"
    assert "No finished Zingers games yet." in await flow.leaderboard_reply(bot, 1, 11)
    await play_round(bot, game)
    assert "**U11**: 1 game won, 4 points, 1 played" in await flow.leaderboard_reply(bot, 1, 11)


async def test_leaderboard_skips_unplayed_games(bot):
    game = await running(bot)
    await flow.finish(bot, game, note="ended by U11")
    assert "is over after 0 rounds" in bot.channel.texts[-1]
    assert "No finished Zingers games yet." in await flow.leaderboard_reply(bot, 1, 11)


async def test_recap_then_standings(bot, monkeypatch, caplog):
    await play_finished_game(bot)
    recap, standings = bot.channel.texts[-2:]
    assert "is over after 1 round." in recap and "wins with 2 points!" in recap
    assert recap.endswith("\nAll-time standings: `/gaminator zingers leaderboard`")
    assert standings.startswith(
        "_ _\n## 🏆 Zingers: all-time standings\n`1.` **U11**: 1 game won, 2 points, 1 played"
    )
    assert bot.channel.messages[-1].kwargs["allowed_mentions"] is NO_MENTIONS
    assert bot.channel.messages[-1].view is None

    async def broken(guild_id):
        raise RuntimeError("no standings today")

    monkeypatch.setattr(bot.repo, "finished_answers", broken)
    second = await bot.repo.create_game(1, "Saturday", 11, CHANNEL_ID)
    for uid in (11, 12, 13):
        await bot.repo.join(second["id"], uid)
    card = await add_card(bot, second)
    await flow.begin_game(bot, second, 1, False)
    with caplog.at_level(logging.ERROR):
        await play_round(bot, second)
    assert await status(bot, second) == "finished"
    assert "is over after 1 round." in bot.channel.texts[-1]
    assert any("standings after the game failed" in r.getMessage() for r in caplog.records)
    assert card.embed.title == "🏁 Saturday: finished" and card.view is None


async def test_announce_channel_gets_no_standings(bot):
    other = add_announce_channel(bot)
    await bot.guild_settings.set_announce_channel(1, ANNOUNCE_ID)
    await play_finished_game(bot)
    assert len(other.texts) == 1 and "all-time standings" not in other.texts[0]
    assert "all-time standings" in bot.channel.texts[-1]


async def test_leaderboard_command(bot):
    await play_finished_game(bot)
    interaction = interaction_for(bot, 13)
    await player.leaderboard.callback(interaction, None)
    interaction.response.defer.assert_awaited_once_with()
    (sent,) = interaction.followup.send.await_args_list
    assert sent.args[0] == await flow.leaderboard_reply(bot, 1, 13)
    assert sent.kwargs == {"allowed_mentions": NO_MENTIONS}
    one = interaction_for(bot, 13)
    await player.leaderboard.callback(one, SimpleNamespace(id=12))
    assert one.followup.send.await_args.args[0] == "**U12**: 0 games won, 1 point, 1 played"
