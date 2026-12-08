"""Pure Zingers rules: players, refusals, the idle rule and scoring."""

from gaminator.games.zingers.services.rules import (
    ANSWER_LIMIT,
    ANSWER_OVER,
    GAME_OVER,
    LEFT,
    NEXT_ROUND,
    NO_ANSWERS_NOTE,
    NO_VOTES_NOTE,
    NOT_PLAYING,
    ONE_ANSWER_NOTE,
    OWES_ANSWER,
    OWES_VOTE,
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


def ctx(**changes):
    """A round_context row for a roster player still in, while answering is open."""
    row = {
        "status": "active",
        "answer_closed_at": None,
        "vote_deadline_at": None,
        "closed_at": None,
        "player_id": 1,
        "left_at": None,
        "answer_id": 5,
        "answer": None,
        "my_vote": None,
    }
    row.update(changes)
    return row


VOTING = {"answer_closed_at": "t", "vote_deadline_at": "t"}


def scored(round_number, position, author, votes, answer="a", prompt="p"):
    return ScoredAnswer(round_number, position, author, prompt, answer, votes)


def test_min_players():
    assert min_players() == 3
    assert min_players(None) == 3
    assert min_players(2) == 2
    assert min_players(1) == 2
    assert min_players(5) == 5


def test_too_few_to_continue():
    assert too_few_to_continue(2, 3)
    assert not too_few_to_continue(3, 3)
    assert not too_few_to_continue(2, 2)


def test_next_host():
    players = [
        {"id": 1, "joined_at": "2026-01-01T00:00:00", "left_at": None},
        {"id": 2, "joined_at": "2026-01-01T00:00:01", "left_at": "x"},
        {"id": 3, "joined_at": "2026-01-01T00:00:02", "left_at": None},
        {"id": 4, "joined_at": "2026-01-01T00:00:02", "left_at": None},
    ]
    assert next_host(players, 1)["id"] == 3
    assert next_host(players, 3)["id"] == 1
    assert next_host(players[:2], 1) is None


def test_clean_text():
    assert clean_text("  Sir   Sinks-a-Lot \n", ANSWER_LIMIT) == "Sir Sinks-a-Lot"
    assert clean_text("", ANSWER_LIMIT) is None
    assert clean_text("  \n\t ", ANSWER_LIMIT) is None
    assert clean_text("x" * 101, ANSWER_LIMIT) == "x" * 100
    assert clean_text("x" * 99 + " y", ANSWER_LIMIT) == "x" * 99
    assert ANSWER_LIMIT == 100


def test_answer_problem():
    assert answer_problem(None) == GAME_OVER
    assert answer_problem(ctx(status="finished")) == GAME_OVER
    assert answer_problem(ctx(answer_closed_at="t")) == ANSWER_OVER
    assert answer_problem(ctx(closed_at="t")) == ANSWER_OVER
    assert answer_problem(ctx(player_id=None, answer_id=None)) == NOT_PLAYING
    assert answer_problem(ctx(left_at="t")) == LEFT
    assert answer_problem(ctx(answer_id=None)) == NEXT_ROUND
    assert answer_problem(ctx()) is None
    assert answer_problem(ctx(answer="boat")) is None
    assert answer_problem(ctx(answer_closed_at="t", player_id=None)) == ANSWER_OVER
    assert answer_problem(ctx(status="finished", closed_at="t")) == GAME_OVER


def test_vote_problem():
    assert vote_problem(None) == GAME_OVER
    assert vote_problem(ctx(status="finished", **VOTING)) == GAME_OVER
    assert vote_problem(ctx()) == VOTE_OVER
    assert vote_problem(ctx(**VOTING, closed_at="t")) == VOTE_OVER
    assert vote_problem(ctx(**VOTING, player_id=None, answer_id=None)) == NOT_PLAYING
    assert vote_problem(ctx(**VOTING, left_at="t")) == LEFT
    assert vote_problem(ctx(**VOTING, answer_id=None)) == NEXT_ROUND
    assert vote_problem(ctx(**VOTING)) is None
    assert vote_problem(ctx(**VOTING, my_vote=7)) is None


def test_owed_line():
    assert owed_line(ctx()) == OWES_ANSWER
    assert owed_line(ctx(answer="boat")) is None
    assert owed_line(ctx(**VOTING)) == OWES_VOTE
    assert owed_line(ctx(**VOTING, answer="boat")) == OWES_VOTE
    assert owed_line(ctx(**VOTING, my_vote=7)) is None
    assert owed_line(ctx(left_at="t")) is None
    assert owed_line(ctx(**VOTING, left_at="t")) is None
    assert owed_line(ctx(answer_id=None)) is None
    assert owed_line(ctx(**VOTING, answer_id=None)) is None
    assert owed_line(ctx(player_id=None, answer_id=None)) is None
    assert owed_line(ctx(closed_at="t")) is None
    assert owed_line(ctx(status="finished")) is None
    assert owed_line(None) is None


def activity(outcome, eligible=None, votes=0):
    return {"outcome": outcome, "eligible_voters": eligible, "votes": votes}


def test_idle_reason():
    assert idle_reason([]) is None
    assert idle_reason([activity("no_answers")]) == NO_ANSWERS_NOTE
    assert idle_reason([activity("no_answers"), activity("voted", 3, 3)]) == NO_ANSWERS_NOTE
    assert idle_reason([activity("voted", 3, 0)]) == NO_VOTES_NOTE
    assert idle_reason([activity("voted", 3, 0), activity("voted", 3, 2)]) == NO_VOTES_NOTE
    assert idle_reason([activity("one_answer"), activity("one_answer")]) == ONE_ANSWER_NOTE
    assert idle_reason([activity("one_answer")]) is None
    assert idle_reason([activity("one_answer"), activity("voted", 3, 2)]) is None
    assert idle_reason([activity("one_answer"), activity("no_answers")]) is None
    assert idle_reason([activity("voted", 3, 1), activity("one_answer")]) is None
    assert idle_reason([activity("voted", 0, 0)]) is None
    assert idle_reason([activity("voted", None, 0)]) is None
    assert idle_reason([activity("voted", 3, 1), activity("no_answers")]) is None


def test_game_points():
    answers = [
        scored(1, 1, 11, 2),
        scored(1, 2, 12, 1),
        scored(2, 1, 11, 1),
        scored(2, 2, 14, 3),
        scored(2, 3, 99, 1),
    ]
    assert game_points(answers, [11, 12, 13, 14]) == [
        (11, 3),
        (14, 3),
        (12, 1),
        (99, 1),
        (13, 0),
    ]
    assert game_points([], [12, 11]) == [(11, 0), (12, 0)]
    assert game_points([], []) == []


def test_game_winners():
    assert game_winners([(11, 3), (14, 3), (12, 1)]) == (11, 14)
    assert game_winners([(11, 3), (12, 1)]) == (11,)
    assert game_winners([(11, 0), (12, 0)]) == ()
    assert game_winners([]) == ()


def test_top_zinger():
    answers = [
        scored(2, 1, 11, 3, "late"),
        scored(1, 2, 12, 3, "second"),
        scored(1, 1, 13, 3, "first"),
        scored(1, 3, 14, 2, "fewer"),
    ]
    assert top_zinger(answers).answer == "first"
    assert top_zinger(answers[:2]).answer == "second"
    assert top_zinger(answers[3:]).answer == "fewer"
    assert top_zinger([scored(1, 1, 11, 0)]) is None
    assert top_zinger([]) is None


def test_standings():
    games = {
        1: [scored(1, 1, 11, 3), scored(1, 2, 12, 1), scored(2, 1, 11, 2), scored(2, 2, 13, 0)],
        2: [scored(1, 1, 12, 4), scored(1, 2, 11, 1)],
    }
    played = {11: 2, 12: 2, 13: 1, 14: 1}
    assert standings(games, played) == [
        Standing(11, 1, 6, 2),
        Standing(12, 1, 5, 2),
        Standing(13, 0, 0, 1),
        Standing(14, 0, 0, 1),
    ]
    assert standings({}, {}) == []
    assert standings({}, {11: 1}) == [Standing(11, 0, 0, 1)]


def test_standings_ties():
    games = {
        1: [scored(1, 1, 11, 2), scored(1, 2, 12, 2), scored(1, 3, 13, 1)],
        2: [scored(1, 1, 13, 0), scored(1, 2, 14, 0)],
    }
    played = {11: 1, 12: 1, 13: 2, 14: 1}
    rows = standings(games, played)
    assert rows == [
        Standing(11, 1, 2, 1),
        Standing(12, 1, 2, 1),
        Standing(13, 0, 1, 2),
        Standing(14, 0, 0, 1),
    ]
    more = standings({1: [scored(1, 1, 11, 1)], 2: [scored(1, 1, 12, 1)]}, {11: 1, 12: 3})
    assert [s.user_id for s in more] == [12, 11]


def test_standings_left_player():
    games = {1: [scored(1, 1, 11, 3), scored(1, 2, 12, 0)]}
    rows = standings(games, {12: 1})
    assert rows == [Standing(11, 1, 3, 0), Standing(12, 0, 0, 1)]


def test_leaderboard_rows():
    rows = [Standing(uid, 0, 20 - uid, 1) for uid in range(1, 15)]
    top = leaderboard_rows(rows, 3)
    assert [rank for rank, _ in top] == list(range(1, 11))
    assert [s.user_id for _, s in top] == list(range(1, 11))
    lower = leaderboard_rows(rows, 13)
    assert lower[-1] == (13, rows[12]) and len(lower) == 11
    assert len(leaderboard_rows(rows, 99)) == 10
    assert leaderboard_rows(rows[:2], 2) == [(1, rows[0]), (2, rows[1])]
    assert leaderboard_rows([], 1) == []
    assert len(leaderboard_rows(rows, 13, top=3)) == 4
