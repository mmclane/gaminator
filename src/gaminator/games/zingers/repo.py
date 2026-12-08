"""All Zingers database access. Rows are aiosqlite.Row; callers index by column name."""

from __future__ import annotations

import random

import aiosqlite

from ...core.repo import AlreadyJoined, BaseRepo
from ...core.util import GameError, now_iso
from .services.rules import DEFAULT_ROUNDS, MAX_PLAYERS, ScoredAnswer

ELIGIBLE = (
    "FROM zingers_answers a "
    "JOIN zingers_players p ON p.id = a.player_id "
    "LEFT JOIN zingers_votes v ON v.round_id = a.round_id AND v.voter_id = p.id "
    "WHERE a.round_id = ? AND p.left_at IS NULL"
)
OVERDUE = (
    "SELECT r.* FROM zingers_rounds r JOIN zingers_games g ON g.id = r.game_id "
    "WHERE g.status = 'active' AND r.closed_at IS NULL AND "
)
SCORED = (
    "SELECT r.game_id, r.number AS round_number, a.position, p.user_id AS author_user_id, "
    "r.prompt, a.answer, "
    "(SELECT COUNT(*) FROM zingers_votes v WHERE v.answer_id = a.id) AS votes "
    "FROM zingers_answers a "
    "JOIN zingers_rounds r ON r.id = a.round_id "
    "JOIN zingers_games g ON g.id = r.game_id "
    "JOIN zingers_players p ON p.id = a.player_id "
    "WHERE r.outcome = 'voted' AND a.position IS NOT NULL "
)


def _scored(row) -> ScoredAnswer:
    return ScoredAnswer(
        row["round_number"],
        row["position"],
        row["author_user_id"],
        row["prompt"],
        row["answer"],
        row["votes"],
    )


class GameFull(GameError):
    def __init__(self) -> None:
        super().__init__(f"The game is full ({MAX_PLAYERS} players).")


class ZingersRepo(BaseRepo):
    async def create_game(
        self, guild_id: int, name: str, created_by: int, channel_id: int
    ) -> aiosqlite.Row:
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "INSERT INTO zingers_games "
                "(guild_id, name, status, max_rounds, channel_id, created_by, host_id, created_at) "
                "VALUES (?, ?, 'open', ?, ?, ?, ?, ?)",
                (guild_id, name, DEFAULT_ROUNDS, channel_id, created_by, created_by, now_iso()),
            )
            game_id = cur.lastrowid
        game = await self.get_game(game_id)
        assert game is not None
        return game

    async def get_game(self, game_id: int) -> aiosqlite.Row | None:
        return await self._one("SELECT * FROM zingers_games WHERE id = ?", (game_id,))

    async def get_current_game(self, guild_id: int) -> aiosqlite.Row | None:
        return await self._one(
            "SELECT * FROM zingers_games WHERE guild_id = ? AND status != 'finished'",
            (guild_id,),
        )

    async def start_game(self, game_id: int, max_rounds: int, clean_only: bool) -> bool:
        """Mark an open game active and store its round count and prompt choice.

        False when it was not open (already started or ended).
        """
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE zingers_games SET status = 'active', started_at = ?, max_rounds = ?, "
                "clean_only = ? WHERE id = ? AND status = 'open'",
                (now_iso(), max_rounds, int(bool(clean_only)), game_id),
            )
            return cur.rowcount == 1

    async def set_host(self, game_id: int, user_id: int) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE zingers_games SET host_id = ? WHERE id = ?", (user_id, game_id)
            )

    async def set_lobby_message(self, game_id: int, message_id: int | None) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE zingers_games SET lobby_message_id = ? WHERE id = ?",
                (message_id, game_id),
            )

    async def finish_game(self, game_id: int) -> bool:
        """Finish the game and abandon a round that is still open. False when already finished."""
        stamp = now_iso()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE zingers_games SET status = 'finished', finished_at = ? "
                "WHERE id = ? AND status != 'finished'",
                (stamp, game_id),
            )
            if cur.rowcount == 0:
                return False
            await conn.execute(
                "UPDATE zingers_rounds SET closed_at = ?, outcome = 'abandoned' "
                "WHERE game_id = ? AND closed_at IS NULL",
                (stamp, game_id),
            )
            return True

    async def join(self, game_id: int, user_id: int) -> tuple[aiosqlite.Row, bool]:
        """Add a player, or bring back one who left. The bool is True for a rejoin.

        Raises AlreadyJoined when the player is in the game, GameFull at the player cap.
        """
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT * FROM zingers_players WHERE game_id = ? AND user_id = ?",
                (game_id, user_id),
            ) as cur:
                existing = await cur.fetchone()
            if existing is not None and existing["left_at"] is None:
                raise AlreadyJoined()
            async with conn.execute(
                "SELECT COUNT(*) AS n FROM zingers_players WHERE game_id = ? AND left_at IS NULL",
                (game_id,),
            ) as cur:
                active = (await cur.fetchone())["n"]
            if active >= MAX_PLAYERS:
                raise GameFull()
            if existing is None:
                await conn.execute(
                    "INSERT INTO zingers_players (game_id, user_id, joined_at) VALUES (?, ?, ?)",
                    (game_id, user_id, now_iso()),
                )
            else:
                await conn.execute(
                    "UPDATE zingers_players SET left_at = NULL, joined_at = ? WHERE id = ?",
                    (now_iso(), existing["id"]),
                )
        player = await self.get_player(game_id, user_id)
        assert player is not None
        return player, existing is not None

    async def leave(self, player_id: int) -> bool:
        """Mark a player as out. False when they had already left."""
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE zingers_players SET left_at = ? WHERE id = ? AND left_at IS NULL",
                (now_iso(), player_id),
            )
            return cur.rowcount == 1

    async def get_player(self, game_id: int, user_id: int) -> aiosqlite.Row | None:
        return await self._one(
            "SELECT * FROM zingers_players WHERE game_id = ? AND user_id = ?",
            (game_id, user_id),
        )

    async def get_player_by_id(self, player_id: int) -> aiosqlite.Row | None:
        return await self._one("SELECT * FROM zingers_players WHERE id = ?", (player_id,))

    async def list_players(self, game_id: int, active_only: bool = False) -> list[aiosqlite.Row]:
        sql = "SELECT * FROM zingers_players WHERE game_id = ?"
        if active_only:
            sql += " AND left_at IS NULL"
        return await self._all(sql + " ORDER BY joined_at, id", (game_id,))

    async def begin_round(
        self, game_id: int, prompt: str, answer_deadline_at: str
    ) -> aiosqlite.Row | None:
        """Open the next round with its prompt and one blank answer row per player in the game.

        Those rows are the round's roster.

        Returns None, writing nothing, unless the game is active and has no open round.
        """
        async with self.db.transaction() as conn:
            async with conn.execute(
                "SELECT (SELECT COUNT(*) FROM zingers_rounds n "
                "WHERE n.game_id = g.id AND n.outcome IS NOT 'abandoned') AS played "
                "FROM zingers_games g WHERE g.id = ? AND g.status = 'active' "
                "AND NOT EXISTS (SELECT 1 FROM zingers_rounds r "
                "WHERE r.game_id = g.id AND r.closed_at IS NULL)",
                (game_id,),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return None
            cur = await conn.execute(
                "INSERT INTO zingers_rounds "
                "(game_id, number, prompt, started_at, answer_deadline_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (game_id, row["played"] + 1, prompt, now_iso(), answer_deadline_at),
            )
            round_id = cur.lastrowid
            await conn.execute(
                "INSERT INTO zingers_answers (round_id, player_id) "
                "SELECT ?, id FROM zingers_players WHERE game_id = ? AND left_at IS NULL "
                "ORDER BY joined_at, id",
                (round_id, game_id),
            )
        rnd = await self.get_round(round_id)
        assert rnd is not None
        return rnd

    async def get_round(self, round_id: int) -> aiosqlite.Row | None:
        return await self._one("SELECT * FROM zingers_rounds WHERE id = ?", (round_id,))

    async def get_current_round(self, game_id: int) -> aiosqlite.Row | None:
        return await self._one(
            "SELECT * FROM zingers_rounds WHERE game_id = ? ORDER BY id DESC LIMIT 1",
            (game_id,),
        )

    async def rounds_played(self, game_id: int) -> int:
        """Closed rounds, leaving out the abandoned ones."""
        row = await self._one(
            "SELECT COUNT(*) AS n FROM zingers_rounds "
            "WHERE game_id = ? AND closed_at IS NOT NULL AND outcome IS NOT 'abandoned'",
            (game_id,),
        )
        return row["n"] if row else 0

    async def used_prompts(self, game_id: int) -> set[str]:
        """The prompt of every round of the game, abandoned rounds included."""
        rows = await self._all(
            "SELECT DISTINCT prompt FROM zingers_rounds WHERE game_id = ?", (game_id,)
        )
        return {r["prompt"] for r in rows}

    async def round_context(self, round_id: int, user_id: int) -> aiosqlite.Row | None:
        """One read of everything a button, a submit, a vote or a status needs.

        None when the round doesn't exist. ``player_id`` is NULL for a user who isn't in the
        game, and ``answer_id`` is NULL for a player who isn't on this round's roster.
        """
        return await self._one(
            "SELECT g.id AS game_id, g.status, g.guild_id, g.channel_id, g.max_rounds, "
            "g.clean_only, "
            "r.id AS round_id, r.number AS round_number, r.prompt, r.answer_deadline_at, "
            "r.answer_closed_at, r.vote_deadline_at, r.closed_at, "
            "p.id AS player_id, p.left_at, "
            "a.id AS answer_id, a.answer, "
            "v.answer_id AS my_vote "
            "FROM zingers_rounds r "
            "JOIN zingers_games g ON g.id = r.game_id "
            "LEFT JOIN zingers_players p ON p.game_id = g.id AND p.user_id = ? "
            "LEFT JOIN zingers_answers a ON a.round_id = r.id AND a.player_id = p.id "
            "LEFT JOIN zingers_votes v ON v.round_id = r.id AND v.voter_id = p.id "
            "WHERE r.id = ?",
            (user_id, round_id),
        )

    async def set_answer_message(self, round_id: int, message_id: int) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE zingers_rounds SET answer_message_id = ? WHERE id = ?",
                (message_id, round_id),
            )

    async def set_vote_message(self, round_id: int, message_id: int, vote_deadline_at: str) -> None:
        """Store the vote message and restart the vote's timer from when it went up."""
        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE zingers_rounds SET vote_message_id = ?, vote_deadline_at = ? WHERE id = ?",
                (message_id, vote_deadline_at, round_id),
            )

    async def save_answer(self, round_id: int, player_id: int, text: str) -> bool:
        """Save or change an answer.

        False, writing nothing, unless answering is open, the game is running, and the player
        is on the round's roster and still in the game.
        """
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE zingers_answers SET answer = ? WHERE round_id = ? AND player_id = ? "
                "AND EXISTS (SELECT 1 FROM zingers_rounds r "
                "JOIN zingers_games g ON g.id = r.game_id "
                "WHERE r.id = zingers_answers.round_id AND r.answer_closed_at IS NULL "
                "AND r.closed_at IS NULL AND g.status = 'active') "
                "AND EXISTS (SELECT 1 FROM zingers_players p "
                "WHERE p.id = zingers_answers.player_id AND p.left_at IS NULL)",
                (text, round_id, player_id),
            )
            return cur.rowcount == 1

    async def answer_progress(self, round_id: int) -> tuple[int, int]:
        """(answers in, answers expected), counting only roster players still in the game."""
        row = await self._one(
            "SELECT COUNT(*) AS expected, COUNT(a.answer) AS answered "
            "FROM zingers_answers a JOIN zingers_players p ON p.id = a.player_id "
            "WHERE a.round_id = ? AND p.left_at IS NULL",
            (round_id,),
        )
        return (row["answered"], row["expected"]) if row else (0, 0)

    async def close_answers(
        self, round_id: int, rng: random.Random, vote_deadline_at: str
    ) -> int | None:
        """Close answering and number the written answers in a random order. Returns how many.

        With no answer the round closes as ``no_answers`` and with one as ``one_answer``. With
        two or more the vote opens in the same transaction: its deadline is set and the number
        of players who may vote is stored. None, writing nothing, when answering was already
        closed.
        """
        stamp = now_iso()
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE zingers_rounds SET answer_closed_at = ? "
                "WHERE id = ? AND answer_closed_at IS NULL AND closed_at IS NULL",
                (stamp, round_id),
            )
            if cur.rowcount == 0:
                return None
            async with conn.execute(
                "SELECT id FROM zingers_answers "
                "WHERE round_id = ? AND answer IS NOT NULL ORDER BY id",
                (round_id,),
            ) as cur:
                written = [row["id"] for row in await cur.fetchall()]
            rng.shuffle(written)
            for position, answer_id in enumerate(written, start=1):
                await conn.execute(
                    "UPDATE zingers_answers SET position = ? WHERE id = ?", (position, answer_id)
                )
            if len(written) < 2:
                outcome = "one_answer" if written else "no_answers"
                await conn.execute(
                    "UPDATE zingers_rounds SET closed_at = ?, outcome = ? WHERE id = ?",
                    (stamp, outcome, round_id),
                )
            else:
                await conn.execute(
                    "UPDATE zingers_rounds SET vote_deadline_at = ?, "
                    f"eligible_voters = (SELECT COUNT(*) {ELIGIBLE}) WHERE id = ?",
                    (vote_deadline_at, round_id, round_id),
                )
            return len(written)

    async def vote_options(self, round_id: int) -> list[aiosqlite.Row]:
        """Every numbered answer of the round, in list order."""
        return await self._all(
            "SELECT id, position, player_id, answer FROM zingers_answers "
            "WHERE round_id = ? AND position IS NOT NULL ORDER BY position",
            (round_id,),
        )

    async def get_answer(self, answer_id: int) -> aiosqlite.Row | None:
        return await self._one(
            "SELECT id, round_id, player_id, position FROM zingers_answers WHERE id = ?",
            (answer_id,),
        )

    async def cast_vote(self, round_id: int, voter_id: int, answer_id: int) -> bool:
        """Record or change a vote.

        False, writing nothing, unless the vote is open, the answer is one of this round's
        numbered answers by someone else, and the voter is on the roster and still in the game.
        """
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "INSERT INTO zingers_votes (round_id, voter_id, answer_id, cast_at) "
                "SELECT ?, ?, ?, ? "
                "WHERE EXISTS (SELECT 1 FROM zingers_rounds r "
                "JOIN zingers_games g ON g.id = r.game_id "
                "WHERE r.id = ? AND r.vote_deadline_at IS NOT NULL AND r.closed_at IS NULL "
                "AND g.status = 'active') "
                "AND EXISTS (SELECT 1 FROM zingers_answers o "
                "WHERE o.id = ? AND o.round_id = ? AND o.position IS NOT NULL "
                "AND o.player_id != ?) "
                "AND EXISTS (SELECT 1 FROM zingers_answers a "
                "JOIN zingers_players p ON p.id = a.player_id "
                "WHERE a.round_id = ? AND a.player_id = ? AND p.left_at IS NULL) "
                "ON CONFLICT(round_id, voter_id) DO UPDATE SET "
                "answer_id = excluded.answer_id, cast_at = excluded.cast_at",
                (
                    round_id,
                    voter_id,
                    answer_id,
                    now_iso(),
                    round_id,
                    answer_id,
                    round_id,
                    voter_id,
                    round_id,
                    voter_id,
                ),
            )
            return cur.rowcount == 1

    async def vote_progress(self, round_id: int) -> tuple[int, int]:
        """(votes in, voters expected). A voter is a roster player still in the game."""
        row = await self._one(
            f"SELECT COUNT(*) AS eligible, COUNT(v.voter_id) AS voted {ELIGIBLE}", (round_id,)
        )
        return (row["voted"], row["eligible"]) if row else (0, 0)

    async def close_vote(self, round_id: int) -> bool:
        """Close the vote and the round. False when the vote was not open."""
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE zingers_rounds SET closed_at = ?, outcome = 'voted' "
                "WHERE id = ? AND vote_deadline_at IS NOT NULL AND closed_at IS NULL",
                (now_iso(), round_id),
            )
            return cur.rowcount == 1

    async def abandon_round(self, round_id: int) -> bool:
        """Close an open round so that it counts for nothing. False when it had closed."""
        async with self.db.transaction() as conn:
            cur = await conn.execute(
                "UPDATE zingers_rounds SET closed_at = ?, outcome = 'abandoned' "
                "WHERE id = ? AND closed_at IS NULL",
                (now_iso(), round_id),
            )
            return cur.rowcount == 1

    async def list_overdue_answering(self, now: str) -> list[aiosqlite.Row]:
        """Rounds of running games still open for answers at or past the deadline."""
        return await self._all(
            OVERDUE + "r.answer_closed_at IS NULL AND r.answer_deadline_at <= ?", (now,)
        )

    async def list_overdue_voting(self, now: str) -> list[aiosqlite.Row]:
        """Rounds of running games still open for votes at or past the deadline."""
        return await self._all(
            OVERDUE + "r.vote_deadline_at IS NOT NULL AND r.vote_deadline_at <= ?", (now,)
        )

    async def list_stalled_games(self, before: str) -> list[aiosqlite.Row]:
        """Running games with nothing open since ``before``, with ``round_id``.

        That is a game with no round yet, or one whose newest round has closed.
        """
        return await self._all(
            "SELECT g.*, r.id AS round_id FROM zingers_games g "
            "LEFT JOIN zingers_rounds r "
            "ON r.id = (SELECT MAX(id) FROM zingers_rounds WHERE game_id = g.id) "
            "WHERE g.status = 'active' "
            "AND (r.id IS NULL OR r.closed_at IS NOT NULL) "
            "AND COALESCE(r.closed_at, g.started_at) <= ?",
            (before,),
        )

    async def abandoned_streak(self, game_id: int) -> int:
        """How many rounds in a row were abandoned since the last one that closed another way."""
        row = await self._one(
            "SELECT COUNT(*) AS n FROM zingers_rounds "
            "WHERE game_id = ? AND outcome = 'abandoned' "
            "AND id > COALESCE((SELECT MAX(id) FROM zingers_rounds "
            "WHERE game_id = ? AND outcome IS NOT NULL AND outcome != 'abandoned'), 0)",
            (game_id, game_id),
        )
        return row["n"] if row else 0

    async def recent_round_activity(self, game_id: int) -> list[aiosqlite.Row]:
        """The two newest closed rounds that were not abandoned, newest first.

        Each has its outcome, its stored number of eligible voters and its stored vote count.
        """
        return await self._all(
            "SELECT r.id, r.number, r.outcome, r.eligible_voters, "
            "(SELECT COUNT(*) FROM zingers_votes v WHERE v.round_id = r.id) AS votes "
            "FROM zingers_rounds r WHERE r.game_id = ? AND r.closed_at IS NOT NULL "
            "AND r.outcome IS NOT 'abandoned' ORDER BY r.id DESC LIMIT 2",
            (game_id,),
        )

    async def scored_answers(self, game_id: int, round_id: int | None = None) -> list[ScoredAnswer]:
        """The numbered answers of voted rounds, in list order. ``round_id`` narrows it."""
        sql = SCORED + "AND r.game_id = ?"
        params: tuple[int, ...] = (game_id,)
        if round_id is not None:
            sql += " AND r.id = ?"
            params = (game_id, round_id)
        rows = await self._all(sql + " ORDER BY r.id, a.position", params)
        return [_scored(r) for r in rows]

    async def game_user_ids(self, game_id: int, round_id: int | None = None) -> list[int]:
        """User ids of everyone on the roster of a voted round, leavers included.

        ``round_id`` narrows it to one round.
        """
        sql = (
            "SELECT DISTINCT p.user_id FROM zingers_answers a "
            "JOIN zingers_rounds r ON r.id = a.round_id "
            "JOIN zingers_players p ON p.id = a.player_id "
            "WHERE r.outcome = 'voted' AND r.game_id = ?"
        )
        params: tuple[int, ...] = (game_id,)
        if round_id is not None:
            sql += " AND r.id = ?"
            params = (game_id, round_id)
        return [r["user_id"] for r in await self._all(sql + " ORDER BY 1", params)]

    async def finished_answers(self, guild_id: int) -> dict[int, list[ScoredAnswer]]:
        """The answers of voted rounds in this server's finished games, by game id."""
        rows = await self._all(
            SCORED + "AND g.guild_id = ? AND g.status = 'finished' ORDER BY g.id, r.id, a.position",
            (guild_id,),
        )
        games: dict[int, list[ScoredAnswer]] = {}
        for r in rows:
            games.setdefault(r["game_id"], []).append(_scored(r))
        return games

    async def games_played(self, guild_id: int) -> dict[int, int]:
        """Finished games per user id.

        A game counts for a user who was on the roster of at least one voted round, so a game
        ended during its first answer step counts for nobody.
        """
        rows = await self._all(
            "SELECT p.user_id, COUNT(DISTINCT r.game_id) AS played FROM zingers_answers a "
            "JOIN zingers_rounds r ON r.id = a.round_id "
            "JOIN zingers_games g ON g.id = r.game_id "
            "JOIN zingers_players p ON p.id = a.player_id "
            "WHERE g.guild_id = ? AND g.status = 'finished' AND r.outcome = 'voted' "
            "GROUP BY p.user_id",
            (guild_id,),
        )
        return {r["user_id"]: r["played"] for r in rows}
