"""Zingers database access."""

import random
from datetime import timedelta

import aiosqlite
import pytest

from gaminator.core.repo import AlreadyJoined
from gaminator.core.util import now
from gaminator.games.zingers.repo import GameFull, ZingersRepo
from gaminator.games.zingers.services.rules import ScoredAnswer

LATER = "2999-01-01T00:00:00+00:00"
EARLIER = "2000-01-01T00:00:00+00:00"
USERS = (11, 12, 13)
PROMPT = "A terrible name for a boat"


@pytest.fixture
async def zrepo(db):
    return ZingersRepo(db)


@pytest.fixture
async def zgame(zrepo):
    return await zrepo.create_game(guild_id=1, name="Test", created_by=11, channel_id=555)


@pytest.fixture
async def zrunning(zrepo, zgame):
    """Three players (user ids 11, 12, 13), game started, round 1 dealt. Players by user id."""
    for uid in USERS:
        await zrepo.join(zgame["id"], uid)
    await zrepo.start_game(zgame["id"], 3, False)
    await zrepo.begin_round(zgame["id"], PROMPT, LATER)
    return {uid: await zrepo.get_player(zgame["id"], uid) for uid in USERS}


async def run_sql(zrepo, sql, params=()):
    async with zrepo.db.transaction() as conn:
        await conn.execute(sql, params)


async def current(zrepo, game):
    return await zrepo.get_current_round(game["id"])


async def answers_of(zrepo, rnd):
    """The round's roster rows by user id."""
    rows = await zrepo._all(
        "SELECT a.*, p.user_id FROM zingers_answers a "
        "JOIN zingers_players p ON p.id = a.player_id WHERE a.round_id = ? ORDER BY a.id",
        (rnd["id"],),
    )
    return {row["user_id"]: row for row in rows}


async def to_voting(zrepo, game, players, texts=None):
    """Answer the open round and close answering. Returns the round and its rows by user id."""
    rnd = await current(zrepo, game)
    texts = texts or {uid: f"answer {uid}" for uid in players}
    for uid, text in texts.items():
        assert await zrepo.save_answer(rnd["id"], players[uid]["id"], text)
    await zrepo.close_answers(rnd["id"], random.Random(1), LATER)
    return await zrepo.get_round(rnd["id"]), await answers_of(zrepo, rnd)


async def test_create_sets_host_and_channel(zrepo, zgame):
    assert zgame["status"] == "open" and zgame["host_id"] == 11 and zgame["created_by"] == 11
    assert zgame["channel_id"] == 555 and zgame["max_rounds"] == 5
    assert zgame["clean_only"] == 0 and zgame["lobby_message_id"] is None
    await zrepo.set_lobby_message(zgame["id"], 777)
    await zrepo.set_host(zgame["id"], 12)
    game = await zrepo.get_game(zgame["id"])
    assert game["lobby_message_id"] == 777 and game["host_id"] == 12
    assert (await zrepo.get_current_game(1))["id"] == zgame["id"]
    assert await zrepo.get_current_game(2) is None
    assert await zrepo.get_game(9999) is None


async def test_one_game_per_guild(zrepo, zgame):
    with pytest.raises(aiosqlite.IntegrityError):
        await zrepo.create_game(1, "Second", 12, 555)
    other = await zrepo.create_game(2, "Elsewhere", 12, 556)
    assert other["guild_id"] == 2
    assert await zrepo.finish_game(zgame["id"])
    again = await zrepo.create_game(1, "Third", 12, 555)
    assert (await zrepo.get_current_game(1))["id"] == again["id"]


async def test_start_game_twice(zrepo, zgame):
    assert await zrepo.start_game(zgame["id"], 4, False)
    assert not await zrepo.start_game(zgame["id"], 2, True)
    game = await zrepo.get_game(zgame["id"])
    assert (game["status"], game["max_rounds"], game["clean_only"]) == ("active", 4, 0)
    assert game["started_at"]
    await zrepo.finish_game(zgame["id"])
    assert not await zrepo.start_game(zgame["id"], 2, False)


async def test_start_game_stores_clean(zrepo, zgame):
    assert await zrepo.start_game(zgame["id"], 10, True)
    game = await zrepo.get_game(zgame["id"])
    assert (game["max_rounds"], game["clean_only"]) == (10, 1)
    with pytest.raises(aiosqlite.IntegrityError):
        await run_sql(zrepo, "UPDATE zingers_games SET clean_only = 2")


async def test_join_and_duplicate(zrepo, zgame):
    player, rejoined = await zrepo.join(zgame["id"], 11)
    assert player["user_id"] == 11 and not rejoined and player["left_at"] is None
    with pytest.raises(AlreadyJoined):
        await zrepo.join(zgame["id"], 11)
    assert (await zrepo.get_player_by_id(player["id"]))["user_id"] == 11
    assert await zrepo.get_player(zgame["id"], 99) is None


async def test_join_cap(zrepo, zgame):
    for uid in range(100, 112):
        await zrepo.join(zgame["id"], uid)
    with pytest.raises(GameFull) as error:
        await zrepo.join(zgame["id"], 200)
    assert str(error.value) == "The game is full (12 players)."
    first = await zrepo.get_player(zgame["id"], 100)
    await zrepo.leave(first["id"])
    await zrepo.join(zgame["id"], 200)
    with pytest.raises(GameFull):
        await zrepo.join(zgame["id"], 100)
    assert len(await zrepo.list_players(zgame["id"], active_only=True)) == 12
    assert len(await zrepo.list_players(zgame["id"])) == 13


async def test_rejoin_reuses_row(zrepo, zgame):
    player, _ = await zrepo.join(zgame["id"], 11)
    await zrepo.leave(player["id"])
    again, rejoined = await zrepo.join(zgame["id"], 11)
    assert rejoined and again["id"] == player["id"] and again["left_at"] is None


async def test_leave_twice(zrepo, zgame):
    player, _ = await zrepo.join(zgame["id"], 11)
    assert await zrepo.leave(player["id"])
    assert not await zrepo.leave(player["id"])
    assert await zrepo.list_players(zgame["id"], active_only=True) == []


async def test_begin_round_roster_and_prompt(zrepo, zgame, zrunning):
    await zrepo.join(zgame["id"], 14)
    rnd = await current(zrepo, zgame)
    assert (rnd["number"], rnd["prompt"], rnd["answer_deadline_at"]) == (1, PROMPT, LATER)
    assert rnd["answer_closed_at"] is None and rnd["vote_deadline_at"] is None
    assert rnd["closed_at"] is None and rnd["outcome"] is None
    assert rnd["answer_message_id"] is None and rnd["vote_message_id"] is None
    roster = await answers_of(zrepo, rnd)
    assert sorted(roster) == [11, 12, 13]
    assert all(r["answer"] is None and r["position"] is None for r in roster.values())


async def test_begin_round_refuses(zrepo, zgame, zrunning):
    first = await current(zrepo, zgame)
    assert await zrepo.begin_round(zgame["id"], "Another", LATER) is None
    assert (await current(zrepo, zgame))["id"] == first["id"]
    await zrepo.finish_game(zgame["id"])
    assert await zrepo.begin_round(zgame["id"], "Another", LATER) is None
    other = await zrepo.create_game(1, "Open", 11, 555)
    assert await zrepo.begin_round(other["id"], "Another", LATER) is None
    assert await zrepo.begin_round(9999, "Another", LATER) is None


async def test_round_number_skips_abandoned(zrepo, zgame, zrunning):
    first = await current(zrepo, zgame)
    assert await zrepo.abandon_round(first["id"])
    assert not await zrepo.abandon_round(first["id"])
    second = await zrepo.begin_round(zgame["id"], "Second", LATER)
    assert second["number"] == 1
    assert await zrepo.rounds_played(zgame["id"]) == 0
    await zrepo.close_answers(second["id"], random.Random(1), LATER)
    assert await zrepo.rounds_played(zgame["id"]) == 1
    third = await zrepo.begin_round(zgame["id"], "Third", LATER)
    assert third["number"] == 2


async def test_used_prompts(zrepo, zgame, zrunning):
    first = await current(zrepo, zgame)
    assert await zrepo.used_prompts(zgame["id"]) == {PROMPT}
    await zrepo.abandon_round(first["id"])
    await zrepo.begin_round(zgame["id"], "Second", LATER)
    assert await zrepo.used_prompts(zgame["id"]) == {PROMPT, "Second"}
    assert await zrepo.used_prompts(9999) == set()


async def test_round_context(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    await zrepo.join(zgame["id"], 14)
    ctx = await zrepo.round_context(rnd["id"], 11)
    assert dict(ctx) == {
        "game_id": zgame["id"],
        "status": "active",
        "guild_id": 1,
        "channel_id": 555,
        "max_rounds": 3,
        "clean_only": 0,
        "round_id": rnd["id"],
        "round_number": 1,
        "prompt": PROMPT,
        "answer_deadline_at": LATER,
        "answer_closed_at": None,
        "vote_deadline_at": None,
        "closed_at": None,
        "player_id": zrunning[11]["id"],
        "left_at": None,
        "answer_id": (await answers_of(zrepo, rnd))[11]["id"],
        "answer": None,
        "my_vote": None,
    }
    late = await zrepo.round_context(rnd["id"], 14)
    assert late["player_id"] is not None and late["answer_id"] is None
    outsider = await zrepo.round_context(rnd["id"], 99)
    assert outsider["player_id"] is None and outsider["answer_id"] is None
    assert outsider["prompt"] == PROMPT
    assert await zrepo.round_context(9999, 11) is None
    rnd, rows = await to_voting(zrepo, zgame, zrunning)
    await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[12]["id"])
    await zrepo.leave(zrunning[11]["id"])
    ctx = await zrepo.round_context(rnd["id"], 11)
    assert ctx["answer"] == "answer 11" and ctx["my_vote"] == rows[12]["id"]
    assert ctx["left_at"] and ctx["answer_closed_at"] and ctx["vote_deadline_at"] == LATER


async def test_save_answer_guards(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    late, _ = await zrepo.join(zgame["id"], 14)
    assert not await zrepo.save_answer(rnd["id"], late["id"], "not on the roster")
    assert not await zrepo.save_answer(rnd["id"], 9999, "nobody")
    assert not await zrepo.save_answer(9999, zrunning[11]["id"], "no round")
    await zrepo.leave(zrunning[13]["id"])
    assert not await zrepo.save_answer(rnd["id"], zrunning[13]["id"], "left")
    assert await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "in time")
    await zrepo.close_answers(rnd["id"], random.Random(1), LATER)
    assert not await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "changed")
    assert not await zrepo.save_answer(rnd["id"], zrunning[12]["id"], "too late")
    rows = await answers_of(zrepo, rnd)
    assert [rows[uid]["answer"] for uid in USERS] == ["in time", None, None]


async def test_save_answer_refused_after_game_ends(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    await run_sql(zrepo, "UPDATE zingers_games SET status = 'finished'")
    assert not await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "after the end")
    await run_sql(zrepo, "UPDATE zingers_games SET status = 'active'")
    await zrepo.abandon_round(rnd["id"])
    assert not await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "abandoned")


async def test_save_answer_changes(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    assert await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "first")
    assert await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "second")
    rows = await answers_of(zrepo, rnd)
    assert rows[11]["answer"] == "second" and len(rows) == 3


async def test_answer_progress_counts_roster_still_in(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    assert await zrepo.answer_progress(rnd["id"]) == (0, 3)
    await zrepo.join(zgame["id"], 14)
    assert await zrepo.answer_progress(rnd["id"]) == (0, 3)
    await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "one")
    await zrepo.save_answer(rnd["id"], zrunning[12]["id"], "two")
    assert await zrepo.answer_progress(rnd["id"]) == (2, 3)
    await zrepo.leave(zrunning[12]["id"])
    assert await zrepo.answer_progress(rnd["id"]) == (1, 2)
    await zrepo.join(zgame["id"], 12)
    assert await zrepo.answer_progress(rnd["id"]) == (2, 3)
    assert await zrepo.answer_progress(9999) == (0, 0)


async def test_close_answers_positions(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    for uid in USERS:
        await zrepo.save_answer(rnd["id"], zrunning[uid]["id"], f"answer {uid}")
    await zrepo.leave(zrunning[13]["id"])
    assert await zrepo.close_answers(rnd["id"], random.Random(1), LATER) == 3
    rows = await answers_of(zrepo, rnd)
    assert sorted(r["position"] for r in rows.values()) == [1, 2, 3]
    assert rows[13]["position"] is not None
    orders = set()
    for seed in range(20):
        await run_sql(
            zrepo,
            "UPDATE zingers_rounds SET answer_closed_at = NULL, vote_deadline_at = NULL",
        )
        await zrepo.close_answers(rnd["id"], random.Random(seed), LATER)
        rows = await answers_of(zrepo, rnd)
        orders.add(tuple(rows[uid]["position"] for uid in USERS))
    assert len(orders) > 1


async def test_close_answers_blank_rows_unnumbered(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "one")
    await zrepo.save_answer(rnd["id"], zrunning[13]["id"], "three")
    assert await zrepo.close_answers(rnd["id"], random.Random(1), LATER) == 2
    rows = await answers_of(zrepo, rnd)
    assert sorted((rows[11]["position"], rows[13]["position"])) == [1, 2]
    assert rows[12]["position"] is None and rows[12]["answer"] is None
    assert [o["answer"] for o in await zrepo.vote_options(rnd["id"])] in (
        ["one", "three"],
        ["three", "one"],
    )


async def test_close_answers_zero_and_one_of_three(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    assert await zrepo.close_answers(rnd["id"], random.Random(1), LATER) == 0
    rnd = await zrepo.get_round(rnd["id"])
    assert rnd["outcome"] == "no_answers" and rnd["closed_at"] == rnd["answer_closed_at"]
    assert rnd["vote_deadline_at"] is None and rnd["eligible_voters"] is None
    assert await zrepo.vote_options(rnd["id"]) == []
    second = await zrepo.begin_round(zgame["id"], "Second", LATER)
    await zrepo.save_answer(second["id"], zrunning[12]["id"], "the only one")
    assert await zrepo.close_answers(second["id"], random.Random(1), LATER) == 1
    second = await zrepo.get_round(second["id"])
    assert second["outcome"] == "one_answer" and second["closed_at"]
    assert second["vote_deadline_at"] is None and second["eligible_voters"] is None
    (only,) = await zrepo.vote_options(second["id"])
    assert (only["position"], only["answer"]) == (1, "the only one")
    assert await zrepo.rounds_played(zgame["id"]) == 2


async def test_close_answers_opens_vote(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    await zrepo.save_answer(rnd["id"], zrunning[11]["id"], "one")
    await zrepo.save_answer(rnd["id"], zrunning[12]["id"], "two")
    await zrepo.leave(zrunning[12]["id"])
    assert await zrepo.close_answers(rnd["id"], random.Random(1), LATER) == 2
    rnd = await zrepo.get_round(rnd["id"])
    assert rnd["answer_closed_at"] and rnd["vote_deadline_at"] == LATER
    assert rnd["eligible_voters"] == 2
    assert rnd["closed_at"] is None and rnd["outcome"] is None
    assert await zrepo.vote_progress(rnd["id"]) == (0, 2)


async def test_close_answers_twice(zrepo, zgame, zrunning):
    rnd, rows = await to_voting(zrepo, zgame, zrunning)
    before = {uid: row["position"] for uid, row in rows.items()}
    assert await zrepo.close_answers(rnd["id"], random.Random(2), EARLIER) is None
    after = await answers_of(zrepo, rnd)
    assert {uid: row["position"] for uid, row in after.items()} == before
    assert (await zrepo.get_round(rnd["id"]))["vote_deadline_at"] == LATER
    assert await zrepo.close_answers(9999, random.Random(2), LATER) is None


async def test_close_answers_refused_on_closed_round(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    await zrepo.abandon_round(rnd["id"])
    assert await zrepo.close_answers(rnd["id"], random.Random(1), LATER) is None
    assert (await zrepo.get_round(rnd["id"]))["answer_closed_at"] is None


async def test_set_vote_message_resets_deadline(zrepo, zgame, zrunning):
    rnd, _ = await to_voting(zrepo, zgame, zrunning)
    await zrepo.set_answer_message(rnd["id"], 1001)
    assert (await zrepo.get_round(rnd["id"]))["vote_message_id"] is None
    await zrepo.set_vote_message(rnd["id"], 1002, "2999-06-01T00:00:00+00:00")
    rnd = await zrepo.get_round(rnd["id"])
    assert (rnd["answer_message_id"], rnd["vote_message_id"]) == (1001, 1002)
    assert rnd["vote_deadline_at"] == "2999-06-01T00:00:00+00:00"


async def test_get_answer(zrepo, zgame, zrunning):
    rnd, rows = await to_voting(zrepo, zgame, zrunning)
    row = await zrepo.get_answer(rows[12]["id"])
    assert dict(row) == {
        "id": rows[12]["id"],
        "round_id": rnd["id"],
        "player_id": zrunning[12]["id"],
        "position": rows[12]["position"],
    }
    assert await zrepo.get_answer(9999) is None


async def test_vote_options(zrepo, zgame, zrunning):
    rnd, rows = await to_voting(zrepo, zgame, zrunning, {11: "same", 12: "same"})
    options = await zrepo.vote_options(rnd["id"])
    assert [o["position"] for o in options] == [1, 2]
    assert [o["answer"] for o in options] == ["same", "same"]
    assert {o["player_id"] for o in options} == {zrunning[11]["id"], zrunning[12]["id"]}
    assert {o["id"] for o in options} == {rows[11]["id"], rows[12]["id"]}
    assert set(options[0].keys()) == {"id", "position", "player_id", "answer"}


async def test_cast_vote_guards(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    roster = await answers_of(zrepo, rnd)
    assert not await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], roster[12]["id"])
    rnd, rows = await to_voting(zrepo, zgame, zrunning, {11: "one", 12: "two"})
    late, _ = await zrepo.join(zgame["id"], 14)
    assert not await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[11]["id"])
    assert not await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[13]["id"])
    assert not await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], 9999)
    assert not await zrepo.cast_vote(rnd["id"], late["id"], rows[11]["id"])
    assert not await zrepo.cast_vote(rnd["id"], 9999, rows[11]["id"])
    await zrepo.leave(zrunning[12]["id"])
    assert not await zrepo.cast_vote(rnd["id"], zrunning[12]["id"], rows[11]["id"])
    assert await zrepo.cast_vote(rnd["id"], zrunning[13]["id"], rows[12]["id"])
    assert await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[12]["id"])
    assert await zrepo.close_vote(rnd["id"])
    assert not await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[12]["id"])
    votes = await zrepo._all("SELECT * FROM zingers_votes")
    assert len(votes) == 2


async def test_cast_vote_refuses_an_answer_of_another_round(zrepo, zgame, zrunning):
    first, old = await to_voting(zrepo, zgame, zrunning)
    await zrepo.close_vote(first["id"])
    await zrepo.begin_round(zgame["id"], "Second", LATER)
    second, new = await to_voting(zrepo, zgame, zrunning)
    assert not await zrepo.cast_vote(second["id"], zrunning[11]["id"], old[12]["id"])
    assert await zrepo.cast_vote(second["id"], zrunning[11]["id"], new[12]["id"])


async def test_cast_vote_refused_after_game_ends(zrepo, zgame, zrunning):
    rnd, rows = await to_voting(zrepo, zgame, zrunning)
    await run_sql(zrepo, "UPDATE zingers_games SET status = 'finished'")
    assert not await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[12]["id"])


async def test_cast_vote_changes(zrepo, zgame, zrunning):
    rnd, rows = await to_voting(zrepo, zgame, zrunning)
    assert await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[12]["id"])
    assert await zrepo.cast_vote(rnd["id"], zrunning[11]["id"], rows[13]["id"])
    votes = await zrepo._all("SELECT * FROM zingers_votes")
    assert [(v["voter_id"], v["answer_id"]) for v in votes] == [
        (zrunning[11]["id"], rows[13]["id"])
    ]
    assert await zrepo.vote_progress(rnd["id"]) == (1, 3)


async def test_vote_progress(zrepo, zgame, zrunning):
    rnd, rows = await to_voting(zrepo, zgame, zrunning, {11: "one", 12: "two"})
    assert (await zrepo.get_round(rnd["id"]))["eligible_voters"] == 3
    assert await zrepo.vote_progress(rnd["id"]) == (0, 3)
    assert await zrepo.cast_vote(rnd["id"], zrunning[13]["id"], rows[11]["id"])
    assert await zrepo.cast_vote(rnd["id"], zrunning[12]["id"], rows[11]["id"])
    assert await zrepo.vote_progress(rnd["id"]) == (2, 3)
    await zrepo.join(zgame["id"], 14)
    assert await zrepo.vote_progress(rnd["id"]) == (2, 3)
    await zrepo.leave(zrunning[12]["id"])
    assert await zrepo.vote_progress(rnd["id"]) == (1, 2)
    assert (await zrepo.get_round(rnd["id"]))["eligible_voters"] == 3
    assert await zrepo.vote_progress(9999) == (0, 0)


async def test_close_vote_twice(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    assert not await zrepo.close_vote(rnd["id"])
    rnd, _ = await to_voting(zrepo, zgame, zrunning)
    assert await zrepo.close_vote(rnd["id"])
    assert not await zrepo.close_vote(rnd["id"])
    rnd = await zrepo.get_round(rnd["id"])
    assert rnd["outcome"] == "voted" and rnd["closed_at"]
    assert not await zrepo.abandon_round(rnd["id"])


async def test_finish_game_abandons_open_round(zrepo, zgame, zrunning):
    first, _ = await to_voting(zrepo, zgame, zrunning)
    await zrepo.close_vote(first["id"])
    second = await zrepo.begin_round(zgame["id"], "Second", LATER)
    assert await zrepo.finish_game(zgame["id"])
    assert not await zrepo.finish_game(zgame["id"])
    assert (await zrepo.get_round(first["id"]))["outcome"] == "voted"
    second = await zrepo.get_round(second["id"])
    assert second["outcome"] == "abandoned" and second["closed_at"]
    game = await zrepo.get_game(zgame["id"])
    assert game["status"] == "finished" and game["finished_at"]


async def test_list_overdue_each_step(zrepo, zgame, zrunning):
    rnd = await current(zrepo, zgame)
    stamp = now().isoformat(timespec="seconds")
    assert await zrepo.list_overdue_answering(stamp) == []
    assert await zrepo.list_overdue_voting(stamp) == []
    await run_sql(zrepo, "UPDATE zingers_rounds SET answer_deadline_at = ?", (EARLIER,))
    (due,) = await zrepo.list_overdue_answering(stamp)
    assert due["id"] == rnd["id"] and due["answer_message_id"] is None
    assert due["game_id"] == zgame["id"]
    assert await zrepo.list_overdue_voting(stamp) == []
    await zrepo.set_answer_message(rnd["id"], 1001)
    await to_voting(zrepo, zgame, zrunning)
    assert await zrepo.list_overdue_answering(stamp) == []
    assert await zrepo.list_overdue_voting(stamp) == []
    await run_sql(zrepo, "UPDATE zingers_rounds SET vote_deadline_at = ?", (EARLIER,))
    (due,) = await zrepo.list_overdue_voting(stamp)
    assert due["id"] == rnd["id"] and due["vote_message_id"] is None
    assert due["answer_message_id"] == 1001
    await run_sql(zrepo, "UPDATE zingers_rounds SET vote_deadline_at = ?", (stamp,))
    assert len(await zrepo.list_overdue_voting(stamp)) == 1
    await run_sql(zrepo, "UPDATE zingers_games SET status = 'finished'")
    assert await zrepo.list_overdue_voting(stamp) == []
    await run_sql(zrepo, "UPDATE zingers_games SET status = 'active'")
    await zrepo.close_vote(rnd["id"])
    assert await zrepo.list_overdue_voting(stamp) == []
    assert await zrepo.list_overdue_answering(stamp) == []


async def test_list_stalled_games(zrepo, zgame):
    soon = (now() + timedelta(seconds=60)).isoformat(timespec="seconds")
    before = (now() - timedelta(seconds=60)).isoformat(timespec="seconds")
    assert await zrepo.list_stalled_games(soon) == []
    for uid in USERS:
        await zrepo.join(zgame["id"], uid)
    await zrepo.start_game(zgame["id"], 3, False)
    (stalled,) = await zrepo.list_stalled_games(soon)
    assert stalled["id"] == zgame["id"] and stalled["round_id"] is None
    assert await zrepo.list_stalled_games(before) == []
    rnd = await zrepo.begin_round(zgame["id"], PROMPT, LATER)
    assert await zrepo.list_stalled_games(soon) == []
    players = {uid: await zrepo.get_player(zgame["id"], uid) for uid in USERS}
    await to_voting(zrepo, zgame, players)
    assert await zrepo.list_stalled_games(soon) == []
    await zrepo.close_vote(rnd["id"])
    (stalled,) = await zrepo.list_stalled_games(soon)
    assert stalled["round_id"] == rnd["id"]
    assert await zrepo.list_stalled_games(before) == []
    await zrepo.finish_game(zgame["id"])
    assert await zrepo.list_stalled_games(soon) == []


async def test_abandoned_streak(zrepo, zgame, zrunning):
    assert await zrepo.abandoned_streak(zgame["id"]) == 0
    for expected in (1, 2):
        await zrepo.abandon_round((await current(zrepo, zgame))["id"])
        assert await zrepo.abandoned_streak(zgame["id"]) == expected
        await zrepo.begin_round(zgame["id"], f"Again {expected}", LATER)
    rnd = await current(zrepo, zgame)
    assert await zrepo.abandoned_streak(zgame["id"]) == 2
    await zrepo.close_answers(rnd["id"], random.Random(1), LATER)
    assert await zrepo.abandoned_streak(zgame["id"]) == 0
    rnd = await zrepo.begin_round(zgame["id"], "Once more", LATER)
    await zrepo.abandon_round(rnd["id"])
    assert await zrepo.abandoned_streak(zgame["id"]) == 1


async def test_recent_round_activity_from_stored_columns(zrepo, zgame, zrunning):
    assert await zrepo.recent_round_activity(zgame["id"]) == []
    first, rows = await to_voting(zrepo, zgame, zrunning)
    assert await zrepo.recent_round_activity(zgame["id"]) == []
    await zrepo.cast_vote(first["id"], zrunning[11]["id"], rows[12]["id"])
    await zrepo.close_vote(first["id"])
    (newest,) = await zrepo.recent_round_activity(zgame["id"])
    assert (newest["outcome"], newest["eligible_voters"], newest["votes"]) == ("voted", 3, 1)
    await zrepo.leave(zrunning[11]["id"])
    await zrepo.leave(zrunning[12]["id"])
    await zrepo.join(zgame["id"], 14)
    (newest,) = await zrepo.recent_round_activity(zgame["id"])
    assert (newest["outcome"], newest["eligible_voters"], newest["votes"]) == ("voted", 3, 1)
    second = await zrepo.begin_round(zgame["id"], "Second", LATER)
    await zrepo.close_answers(second["id"], random.Random(1), LATER)
    third = await zrepo.begin_round(zgame["id"], "Third", LATER)
    await zrepo.abandon_round(third["id"])
    activity = await zrepo.recent_round_activity(zgame["id"])
    assert [r["outcome"] for r in activity] == ["no_answers", "voted"]
    assert [r["id"] for r in activity] == [second["id"], first["id"]]
    fourth = await zrepo.begin_round(zgame["id"], "Fourth", LATER)
    await zrepo.save_answer(fourth["id"], zrunning[13]["id"], "alone")
    await zrepo.close_answers(fourth["id"], random.Random(1), LATER)
    activity = await zrepo.recent_round_activity(zgame["id"])
    assert [r["outcome"] for r in activity] == ["one_answer", "no_answers"]
    assert [r["votes"] for r in activity] == [0, 0]


async def test_scored_answers(zrepo, zgame, zrunning):
    assert await zrepo.scored_answers(zgame["id"]) == []
    first, rows = await to_voting(zrepo, zgame, zrunning, {11: "one", 12: "two"})
    await zrepo.cast_vote(first["id"], zrunning[13]["id"], rows[11]["id"])
    await zrepo.cast_vote(first["id"], zrunning[12]["id"], rows[11]["id"])
    await zrepo.cast_vote(first["id"], zrunning[11]["id"], rows[12]["id"])
    assert await zrepo.scored_answers(zgame["id"]) == []
    await zrepo.leave(zrunning[12]["id"])
    await zrepo.close_vote(first["id"])
    expected = sorted(
        [
            ScoredAnswer(1, rows[11]["position"], 11, PROMPT, "one", 2),
            ScoredAnswer(1, rows[12]["position"], 12, PROMPT, "two", 1),
        ],
        key=lambda a: a.position,
    )
    assert await zrepo.scored_answers(zgame["id"]) == expected
    second = await zrepo.begin_round(zgame["id"], "Second", LATER)
    await zrepo.save_answer(second["id"], zrunning[11]["id"], "alone")
    await zrepo.close_answers(second["id"], random.Random(1), LATER)
    assert await zrepo.scored_answers(zgame["id"]) == expected
    assert await zrepo.scored_answers(zgame["id"], first["id"]) == expected
    assert await zrepo.scored_answers(zgame["id"], second["id"]) == []


async def test_game_user_ids_voted_rounds_only(zrepo, zgame, zrunning):
    first = await current(zrepo, zgame)
    assert await zrepo.game_user_ids(zgame["id"]) == []
    await zrepo.abandon_round(first["id"])
    await zrepo.join(zgame["id"], 14)
    second = await zrepo.begin_round(zgame["id"], "Second", LATER)
    players = {**zrunning, 14: await zrepo.get_player(zgame["id"], 14)}
    await zrepo.leave(zrunning[13]["id"])
    await to_voting(zrepo, zgame, players, {11: "one", 12: "two"})
    assert await zrepo.game_user_ids(zgame["id"]) == []
    await zrepo.close_vote(second["id"])
    assert await zrepo.game_user_ids(zgame["id"]) == [11, 12, 13, 14]
    await zrepo.join(zgame["id"], 15)
    third = await zrepo.begin_round(zgame["id"], "Third", LATER)
    await zrepo.close_answers(third["id"], random.Random(1), LATER)
    assert await zrepo.game_user_ids(zgame["id"]) == [11, 12, 13, 14]
    assert await zrepo.game_user_ids(zgame["id"], second["id"]) == [11, 12, 13, 14]
    assert await zrepo.game_user_ids(zgame["id"], third["id"]) == []


async def finished_game(zrepo, guild_id, votes, users=USERS, finish=True):
    """A one-round game where ``votes`` maps voter to author. Returns the game."""
    game = await zrepo.create_game(guild_id, "Past", users[0], 555)
    for uid in users:
        await zrepo.join(game["id"], uid)
    await zrepo.start_game(game["id"], 1, False)
    await zrepo.begin_round(game["id"], PROMPT, LATER)
    players = {uid: await zrepo.get_player(game["id"], uid) for uid in users}
    rnd, rows = await to_voting(zrepo, game, players)
    for voter, author in votes.items():
        assert await zrepo.cast_vote(rnd["id"], players[voter]["id"], rows[author]["id"])
    assert await zrepo.close_vote(rnd["id"])
    if finish:
        assert await zrepo.finish_game(game["id"])
    return game


async def test_finished_answers_only_finished(zrepo):
    assert await zrepo.finished_answers(1) == {}
    first = await finished_game(zrepo, 1, {11: 12, 13: 12, 12: 11})
    elsewhere = await finished_game(zrepo, 2, {11: 13})
    running = await finished_game(zrepo, 1, {11: 13, 12: 13}, finish=False)
    games = await zrepo.finished_answers(1)
    assert list(games) == [first["id"]]
    rows = games[first["id"]]
    assert all(isinstance(r, ScoredAnswer) for r in rows)
    assert [r.position for r in rows] == [1, 2, 3]
    assert {r.author_id: r.votes for r in rows} == {11: 1, 12: 2, 13: 0}
    assert {r.prompt for r in rows} == {PROMPT}
    assert list(await zrepo.finished_answers(2)) == [elsewhere["id"]]
    await zrepo.finish_game(running["id"])
    assert list(await zrepo.finished_answers(1)) == [first["id"], running["id"]]


async def test_games_played(zrepo):
    assert await zrepo.games_played(1) == {}
    await finished_game(zrepo, 1, {11: 12})
    assert await zrepo.games_played(1) == {11: 1, 12: 1, 13: 1}
    running = await finished_game(zrepo, 1, {11: 12}, users=(11, 12, 14), finish=False)
    assert await zrepo.games_played(1) == {11: 1, 12: 1, 13: 1}
    await zrepo.finish_game(running["id"])
    assert await zrepo.games_played(1) == {11: 2, 12: 2, 13: 1, 14: 1}
    assert await zrepo.games_played(2) == {}

    early = await zrepo.create_game(1, "Early", 21, 555)
    for uid in (21, 22, 23):
        await zrepo.join(early["id"], uid)
    await zrepo.start_game(early["id"], 2, False)
    await zrepo.begin_round(early["id"], PROMPT, LATER)
    await zrepo.finish_game(early["id"])
    assert (await current(zrepo, early))["outcome"] == "abandoned"

    lonely = await zrepo.create_game(1, "Lonely", 31, 555)
    for uid in (31, 32, 33):
        await zrepo.join(lonely["id"], uid)
    await zrepo.start_game(lonely["id"], 2, False)
    await zrepo.begin_round(lonely["id"], PROMPT, LATER)
    players = {uid: await zrepo.get_player(lonely["id"], uid) for uid in (31, 32, 33)}
    rnd, _ = await to_voting(zrepo, lonely, players, {31: "alone"})
    assert rnd["outcome"] == "one_answer"
    await zrepo.finish_game(lonely["id"])
    played = await zrepo.games_played(1)
    assert played == {11: 2, 12: 2, 13: 1, 14: 1}
    assert not {21, 22, 23, 31, 32, 33} & set(played)
