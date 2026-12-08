"""Pure Zingers rules: no Discord, no database."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

MIN_PLAYERS = 3
MAX_PLAYERS = 12
DEFAULT_ROUNDS = 5
MAX_ROUNDS = 10
ANSWER_LIMIT = 100
ABANDONED_TO_STOP = 3
GAME_OVER = "That game is over."
LEFT = "You've left the game."
NOT_PLAYING = "Only players in this game can do that. Join with `/gaminator zingers join`."
NEXT_ROUND = "You joined during this round, so you're in from the next one."
ANSWER_OVER = "Answering for that round has closed."
VOTE_OVER = "Voting for that round has closed."
OWN_ANSWER = "That's your own answer, so you can't vote for it. Pick another one."
EMPTY_ANSWER = "Your answer can't be empty. Press **Answer** to try again."
BAD_PICK = "Pick an answer from the menu."
OWES_ANSWER = "You haven't answered yet."
OWES_VOTE = "You haven't voted yet."
NO_ANSWERS_NOTE = "nobody answered this round"
NO_VOTES_NOTE = "nobody voted this round"
ONE_ANSWER_NOTE = "only one answer came in two rounds in a row"


def min_players(override: int | None = None) -> int:
    """Players needed to start. The MIN_PLAYERS testing override can lower it, never below 2."""
    return max(2, override) if override is not None else MIN_PLAYERS


def too_few_to_continue(active: int, need: int) -> bool:
    return active < need


def next_host(players: Sequence, leaving_id: int):
    """The longest-joined player still in the game, other than the one leaving."""
    remaining = [p for p in players if p["left_at"] is None and p["id"] != leaving_id]
    return min(remaining, key=lambda p: (p["joined_at"], p["id"]), default=None)


def clean_text(text: str, limit: int) -> str | None:
    """Text with whitespace collapsed, cut to ``limit``. None when nothing is left."""
    return " ".join(text.split())[:limit].strip() or None


def _caller_problem(ctx) -> str | None:
    """Why this caller is not playing this round, or None. Shared by both steps."""
    if ctx["player_id"] is None:
        return NOT_PLAYING
    if ctx["left_at"] is not None:
        return LEFT
    if ctx["answer_id"] is None:
        return NEXT_ROUND
    return None


def answer_problem(ctx) -> str | None:
    """Why this user can't answer in this round, or None. ``ctx`` is the round_context row."""
    if ctx is None or ctx["status"] == "finished":
        return GAME_OVER
    if ctx["answer_closed_at"] or ctx["closed_at"]:
        return ANSWER_OVER
    return _caller_problem(ctx)


def vote_problem(ctx) -> str | None:
    """Why this user can't vote in this round, or None."""
    if ctx is None or ctx["status"] == "finished":
        return GAME_OVER
    if ctx["vote_deadline_at"] is None or ctx["closed_at"]:
        return VOTE_OVER
    return _caller_problem(ctx)


def owed_line(ctx) -> str | None:
    """What a roster player still in the game owes the open step, or None."""
    if ctx is None or ctx["status"] == "finished" or ctx["closed_at"]:
        return None
    if _caller_problem(ctx):
        return None
    if not ctx["answer_closed_at"]:
        return OWES_ANSWER if ctx["answer"] is None else None
    if ctx["vote_deadline_at"]:
        return OWES_VOTE if ctx["my_vote"] is None else None
    return None


def idle_reason(rounds: Sequence) -> str | None:
    """Why a game nobody is playing should stop, or None. Stored values only.

    ``rounds`` holds the two newest closed rounds that were not abandoned, newest first, each
    with ``outcome``, ``eligible_voters`` and ``votes``.
    """
    if not rounds:
        return None
    newest = rounds[0]
    if newest["outcome"] == "no_answers":
        return NO_ANSWERS_NOTE
    if (
        newest["outcome"] == "voted"
        and (newest["eligible_voters"] or 0) > 0
        and newest["votes"] == 0
    ):
        return NO_VOTES_NOTE
    if len(rounds) >= 2 and all(r["outcome"] == "one_answer" for r in rounds[:2]):
        return ONE_ANSWER_NOTE
    return None


@dataclass(frozen=True)
class ScoredAnswer:
    """An answer that was voted on. ``author_id`` is a user id."""

    round_number: int
    position: int
    author_id: int
    prompt: str
    answer: str
    votes: int


def game_points(answers: Iterable[ScoredAnswer], players: Iterable[int]) -> list[tuple[int, int]]:
    """(user id, total votes) for every listed player and every author, highest first."""
    totals = dict.fromkeys(players, 0)
    for answer in answers:
        totals[answer.author_id] = totals.get(answer.author_id, 0) + answer.votes
    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))


def game_winners(points: Sequence[tuple[int, int]]) -> tuple[int, ...]:
    if not points or points[0][1] == 0:
        return ()
    top = points[0][1]
    return tuple(i for i, n in points if n == top)


def top_zinger(answers: Sequence[ScoredAnswer]) -> ScoredAnswer | None:
    """The answer with the most votes: then the earliest round, then the lowest position."""
    voted = [a for a in answers if a.votes > 0]
    return min(voted, key=lambda a: (-a.votes, a.round_number, a.position), default=None)


@dataclass(frozen=True)
class Standing:
    user_id: int
    games_won: int
    points: int
    games_played: int


def standings(
    games: Mapping[int, Sequence[ScoredAnswer]], played: Mapping[int, int]
) -> list[Standing]:
    """All-time standings, best first, from each finished game's voted answers."""
    points: Counter[int] = Counter()
    game_wins: Counter[int] = Counter()
    for answers in games.values():
        for answer in answers:
            points[answer.author_id] += answer.votes
        game_wins.update(game_winners(game_points(answers, ())))
    users = set(played) | set(points)
    rows = [Standing(u, game_wins[u], points[u], played.get(u, 0)) for u in users]
    return sorted(rows, key=lambda s: (-s.games_won, -s.points, -s.games_played, s.user_id))


def leaderboard_rows(
    rows: Sequence[Standing], caller_id: int, top: int = 10
) -> list[tuple[int, Standing]]:
    """(rank, standing) for the top rows, plus the caller's own row when they rank lower."""
    ranked = list(enumerate(rows, start=1))
    shown = ranked[:top]
    shown += [(rank, s) for rank, s in ranked[top:] if s.user_id == caller_id]
    return shown
