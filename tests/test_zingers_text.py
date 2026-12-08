"""Zingers text builders."""

import re

import discord

from gaminator.games.zingers.lobby import lobby_view
from gaminator.games.zingers.services import game as flow
from gaminator.games.zingers.services.rules import (
    DEFAULT_ROUNDS,
    MAX_ROUNDS,
    OWES_ANSWER,
    OWES_VOTE,
    ScoredAnswer,
    Standing,
)

ANN, BO, CY, DEE = 1, 2, 3, 4
NAMES = {ANN: "Ann", BO: "Bo", CY: "Cy", DEE: "Dee"}
PROMPT = "A terrible name for a boat"
ANSWER = "Sir Sinks-a-Lot"
GAME = {
    "id": 1,
    "name": "Friday",
    "status": "active",
    "max_rounds": 5,
    "clean_only": 0,
    "started_at": "x",
}
CLEAN = {**GAME, "clean_only": 1}
OPEN = {**GAME, "status": "open", "started_at": None}
ROUND = {
    "id": 7,
    "number": 1,
    "prompt": PROMPT,
    "answer_deadline_at": "2026-12-08T12:00:00+00:00",
    "vote_deadline_at": "2026-12-08T12:02:00+00:00",
    "closed_at": None,
}
STAMP = re.compile(r"<t:[0-9]+:R>")
NASTY = "# *bold* _it_ `code` > ~~x~~ ||y||"
NASTY_NAME = "_*Ann*_ `#>`"
SKIPPED = "This round was skipped: I couldn't post the next step."
esc = discord.utils.escape_markdown


def row(position, votes, author, answer=ANSWER, prompt=PROMPT, round_number=1):
    return ScoredAnswer(round_number, position, author, prompt, answer, votes)


def option(position, answer, answer_id=None, player_id=0):
    return {
        "id": answer_id or 30 + position,
        "position": position,
        "player_id": player_id,
        "answer": answer,
    }


OPTIONS = [option(1, ANSWER), option(2, "The Unsinkable II"), option(3, ANSWER)]
RESULT_ROWS = [row(1, 3, BO), row(2, 0, ANN, "The Unsinkable II"), row(3, 1, CY)]
TOTALS = [(BO, 3), (CY, 1), (ANN, 0)]


def channel_messages(prompt=PROMPT, answer=ANSWER, name="Ann", game_name="Friday"):
    """Every text the game posts or edits into a channel, by a short key."""
    game = {**GAME, "name": game_name}
    rnd = {**ROUND, "prompt": prompt}
    names = {**NAMES, ANN: name}
    rows = [row(1, 3, ANN, answer, prompt), row(2, 1, BO, answer, prompt)]
    points = [(ANN, 3), (BO, 1), (CY, 0)]
    options = [option(1, answer), option(2, answer)]
    built = {
        "answer": flow.answer_text(game, rnd, 1, 3),
        "answer closed": flow.answer_closed_text(game, rnd, "done", 3),
        "answer ended": flow.answer_closed_text(game, rnd, "ended"),
        "answer skipped": flow.answer_closed_text(game, rnd, "skipped"),
        "skipped list": flow.skipped_list_text(),
        "no answers": flow.empty_round_text(game, rnd, "no_answers"),
        "one answer": flow.empty_round_text(game, rnd, "one_answer", answer),
        "list": flow.list_messages(game, rnd, options)[0],
        "vote": flow.vote_text(game, rnd, 1, 3),
        "vote closed": flow.vote_closed_text(game, rnd),
        "result": flow.result_messages(game, rnd, rows, names, points)[0],
        "recap": flow.recap_text(game, points, names, 5, rows[0], "ended by someone"),
        "announce": flow.announce_text(game, points, names, 5, "ended by someone"),
        "join": flow.join_line(name, game, 4, 3, mid_round=True),
        "leave": flow.leave_line(name, game, 3, 3),
        "host": flow.host_line(name),
        "cancelled": flow.cancelled_text(game, "everyone left"),
    }
    return built


def test_rules_text():
    text = flow.rules_text(OPEN, 90, 60, 3)
    assert text.startswith("## ⚡ How Zingers works\n")
    assert text.count("\n• ") == 8
    assert "• Everyone gets the same prompt." in text
    assert "• Step 1: press **Answer**" in text and "up to 100 characters" in text
    assert "• Step 2: the answers are listed without names." in text
    assert "press **Vote**".lower() in text.lower() and "isn't yours" in text
    assert "Each vote is 1 point" in text
    assert "up to 90 seconds, the vote 1 minute" in text
    assert (DEFAULT_ROUNDS, MAX_ROUNDS) == (5, 10)
    assert "A game is 5 rounds unless the host picks 1 to 10 with" in text
    assert "The most points wins." in text
    assert "from the next round" in text
    assert "no answers or no votes" in text and "two rounds in a row with only one answer" in text
    assert "fewer than 3 players" in text
    assert "Prompts:" not in text and "NSFW" not in text
    running = flow.rules_text({**GAME, "max_rounds": 4}, 90, 60, 2)
    assert "This game runs 4 rounds." in running and "fewer than 2 players" in running
    assert "• Prompts: mixed, some are NSFW.\n" in running and running.count("\n• ") == 9
    assert "• Prompts: clean only.\n" in flow.rules_text(CLEAN)
    assert "This game runs 1 round." in flow.rules_text({**GAME, "max_rounds": 1})


def test_prompt_mix():
    assert flow.prompt_mix(OPEN) is None
    assert flow.prompt_mix({"status": "open", "max_rounds": 5}) is None
    assert flow.prompt_mix(flow.DEFAULT_GAME) is None
    assert flow.prompt_mix(GAME) == "Prompts: mixed, some are NSFW."
    assert flow.prompt_mix(CLEAN) == "Prompts: clean only."
    assert flow.prompt_mix({**CLEAN, "status": "finished"}) == "Prompts: clean only."


def test_answer_text():
    text = flow.answer_text(GAME, ROUND, 3, 5)
    assert STAMP.sub("<t>", text) == (
        "_ _\n"
        "⚡ **Round 1 of 5: step 1 of 2, answer**\n"
        "## A terrible name for a boat\n"
        "Press **Answer** and write the funniest answer you can to this prompt, up to 100 "
        "characters. Everyone gets the same prompt. You can change your answer until this step "
        "closes.\n"
        "Next, in step 2, all answers are shown without names and everyone votes for the "
        "funniest.\n"
        "3/5 answered. Closes <t>."
    )
    assert flow.step_line(GAME, ROUND, flow.ANSWER_STEP) == text.split("\n")[1]
    closed = flow.answer_closed_text(GAME, ROUND, "done", 5).split("\n")
    assert closed[:3] == text.split("\n")[:3]
    assert closed[3:] == ["Answering is closed: 5 answers in."]
    assert flow.answer_closed_text(GAME, ROUND, "done", 1).endswith(": 1 answer in.")
    assert flow.answer_closed_text(GAME, ROUND, "ended").endswith("\nThe game ended.")
    assert flow.answer_closed_text(GAME, ROUND, "skipped").endswith("\n" + SKIPPED)
    assert flow.skipped_list_text() == "_ _\n" + SKIPPED


def test_empty_round_text():
    assert flow.empty_round_text(GAME, ROUND, "no_answers") == (
        "_ _\n⏭️ Nobody answered, so round 1 is over."
    )
    assert flow.empty_round_text(GAME, {**ROUND, "number": 4}, "no_answers").endswith(
        "so round 4 is over."
    )
    assert flow.empty_round_text(GAME, ROUND, "one_answer", ANSWER) == (
        "_ _\n⏭️ Only one answer came in, so there's no vote and no points this round. "
        "Here it is:\n> Sir Sinks-a-Lot"
    )


def test_list_messages():
    (only,) = flow.list_messages(GAME, ROUND, OPTIONS)
    assert only == (
        "_ _\n"
        "⚡ **Round 1 of 5: step 2 of 2, vote**\n"
        "## A terrible name for a boat\n"
        "`1.` Sir Sinks-a-Lot\n"
        "`2.` The Unsinkable II\n"
        "`3.` Sir Sinks-a-Lot"
    )
    worst = [option(n, "*" * 100) for n in range(1, 13)]
    rnd = {**ROUND, "prompt": "*" * 80}
    parts = flow.list_messages({**GAME, "max_rounds": 10}, {**rnd, "number": 10}, worst)
    assert len(parts) == 2
    assert all(len(part) <= 1900 and part.startswith("_ _\n") for part in parts)
    assert parts[0].split("\n")[2].startswith("## ") and "## " not in parts[1]
    lines = [line for part in parts for line in part.split("\n") if line.startswith("`")]
    assert lines == [f"`{n}.` " + "\\*" * 100 for n in range(1, 13)]
    assert flow.MESSAGE_BUDGET == 1900
    typical = [option(n, "a" * 30) for n in range(1, 13)]
    assert len(flow.list_messages(GAME, {**ROUND, "prompt": "p" * 40}, typical)) == 1


def test_vote_text_and_closed():
    text = flow.vote_text(GAME, ROUND, 0, 5)
    assert STAMP.sub("<t>", text) == (
        "_ _\n"
        "⚡ **Round 1 of 5: step 2 of 2, vote**\n"
        "Press **Vote** and pick the funniest answer above. Your own answer isn't on your "
        "list. Votes and names stay hidden until the results, and you can change your vote "
        "until it closes.\n"
        "0/5 voted. Closes <t>."
    )
    assert PROMPT not in text
    assert flow.vote_closed_text(GAME, ROUND) == (
        "_ _\n⚡ **Round 1 of 5: step 2 of 2, vote**\nVoting is closed."
    )
    assert flow.BALLOT_TEXT == "Pick the funniest answer. Your own answer isn't on this list."
    assert flow.vote_saved_text(3) == (
        "Your vote is on answer **3**. You can change it until voting closes."
    )


def test_vote_options_capped():
    short = flow.vote_option(31, 2, ANSWER)
    assert (short.label, short.value, short.description) == ("2. Sir Sinks-a-Lot", "31", None)
    long = flow.vote_option(32, 12, "x" * 100)
    assert long.label == "12. " + "x" * 95 + "…" and len(long.label) == 100
    exact = flow.vote_option(33, 1, "y" * 97)
    assert exact.label == "1. " + "y" * 97 and len(exact.label) == 100
    raw = flow.vote_option(34, 3, NASTY)
    assert raw.label == f"3. {NASTY}" and "\\" not in raw.label


def test_result_messages():
    (text,) = flow.result_messages(GAME, ROUND, RESULT_ROWS, NAMES, TOTALS)
    assert text == (
        "_ _\n"
        "## 🏆 Round 1 of 5: the results\n"
        "**A terrible name for a boat**\n"
        "`1.` Sir Sinks-a-Lot: **Bo**, 3 votes\n"
        "`3.` Sir Sinks-a-Lot: **Cy**, 1 vote\n"
        "`2.` The Unsinkable II: **Ann**, 0 votes\n"
        "Totals: Bo 3 points, Cy 1 point, Ann 0 points\n"
        "Round 2 starts now."
    )
    (last,) = flow.result_messages(GAME, ROUND, RESULT_ROWS, NAMES)
    assert "Totals" not in last and "starts now" not in last and "point" not in last
    assert last.split("\n")[3:] == text.split("\n")[3:6]
    tied = [row(2, 1, ANN), row(1, 1, BO), row(3, 2, CY)]
    (text,) = flow.result_messages(GAME, ROUND, tied, NAMES)
    assert [line[:4] for line in text.split("\n")[3:]] == ["`3.`", "`1.`", "`2.`"]
    (unknown,) = flow.result_messages(GAME, ROUND, [row(1, 1, 99)], NAMES)
    assert "**?**" in unknown


def test_recap_text():
    points = [(BO, 9), (ANN, 4), (CY, 0)]
    top = row(1, 4, BO)
    assert flow.recap_text(GAME, points, NAMES, 5, top).split("\n") == [
        "_ _",
        "🏁 Zingers game **Friday** is over after 5 rounds.",
        "🏆 **Bo** wins with 9 points!",
        "Also: Ann 4 points, Cy 0 points",
        '⚡ Top zinger: "Sir Sinks-a-Lot" by **Bo** (4 votes), for "A terrible name for a boat"',
        "All-time standings: `/gaminator zingers leaderboard`",
    ]
    noted = flow.recap_text(GAME, points, NAMES, 1, None, "nobody voted this round")
    assert "is over after 1 round (nobody voted this round)." in noted
    assert "Top zinger" not in noted
    tie = flow.recap_text(GAME, [(ANN, 3), (BO, 3), (CY, 1)], NAMES, 2, row(1, 1, ANN))
    assert "🏆 **Ann** and **Bo** tie with 3 points each!" in tie
    assert "Also: Cy 1 point\n" in tie and "(1 vote)" in tie
    three = flow.recap_text(GAME, [(ANN, 1), (BO, 1), (CY, 1)], NAMES, 2, None)
    assert "🏆 **Ann**, **Bo** and **Cy** tie with 1 point each!" in three
    assert "Also" not in three
    nobody = flow.recap_text(GAME, [(ANN, 0), (BO, 0)], NAMES, 0, None, "ended by Ann")
    assert nobody.split("\n")[1:] == [
        "🏁 Zingers game **Friday** is over after 0 rounds (ended by Ann).",
        "Nobody scored.",
        "All-time standings: `/gaminator zingers leaderboard`",
    ]
    assert "Also" not in nobody
    for text in (noted, tie, three, nobody):
        assert text.endswith("\n" + flow.LEADERBOARD_HINT)
    assert flow.LEADERBOARD_HINT not in flow.announce_text(GAME, points, NAMES, 5)


def test_leaderboard_text():
    assert flow.leaderboard_text([], NAMES) == (
        "No finished Zingers games yet. Start one with `/gaminator zingers create`."
    )
    rows = [
        (1, Standing(ANN, 2, 31, 4)),
        (2, Standing(BO, 1, 1, 1)),
        (12, Standing(CY, 0, 0, 3)),
    ]
    assert flow.leaderboard_text(rows, {**NAMES, ANN: NASTY_NAME}).split("\n") == [
        "_ _",
        "## 🏆 Zingers: all-time standings",
        f"`1.` **{esc(NASTY_NAME)}**: 2 games won, 31 points, 4 played",
        "`2.` **Bo**: 1 game won, 1 point, 1 played",
        "",
        "`12.` **Cy**: 0 games won, 0 points, 3 played",
    ]
    unknown = flow.leaderboard_text([(1, Standing(99, 1, 2, 1))], NAMES)
    assert "`1.` **?**: 1 game won, 2 points, 1 played" in unknown
    eleven = [(n, Standing(n, 10, 1000, 100)) for n in range(1, 12)]
    names = {n: "W" * 32 for n in range(1, 12)}
    assert len(flow.leaderboard_text(eleven, names)) <= 1900


def test_member_text():
    assert flow.member_text("Ann", Standing(ANN, 2, 31, 4)) == (
        "**Ann**: 2 games won, 31 points, 4 played"
    )
    assert flow.member_text("Ann", Standing(ANN, 1, 1, 1)) == (
        "**Ann**: 1 game won, 1 point, 1 played"
    )
    assert flow.member_text(NASTY_NAME, None) == (
        f"**{esc(NASTY_NAME)}** hasn't played a finished game yet."
    )


def test_announce_text():
    points = [(BO, 9), (ANN, 4), (CY, 0)]
    text = flow.announce_text(GAME, points, NAMES, 5, "ended by Ann")
    assert text.split("\n") == [
        "_ _",
        "🏁 Zingers game **Friday** is over after 5 rounds (ended by Ann).",
        "🏆 **Bo** wins with 9 points!",
    ]
    recap = flow.recap_text(GAME, points, NAMES, 5, row(1, 4, BO), "ended by Ann")
    assert recap.startswith(text + "\n")
    tie = flow.announce_text(GAME, [(ANN, 3), (BO, 3)], NAMES, 2)
    assert tie.endswith("🏆 **Ann** and **Bo** tie with 3 points each!")
    assert flow.announce_text(GAME, [(ANN, 0)], NAMES, 2).endswith("\nNobody scored.")
    for built in (text, tie):
        assert PROMPT not in built and ANSWER not in built
        assert "Top zinger" not in built and "Also" not in built


def test_status_lines():
    lines = flow.status_lines(GAME, ROUND, "answering", (3, 5), ROUND["answer_deadline_at"])
    assert [STAMP.sub("<t>", line) for line in lines] == [
        "Prompts: mixed, some are NSFW.",
        "Round 1 of 5: answering. 3/5 answered. Closes <t>.",
    ]
    owing = flow.status_lines(CLEAN, ROUND, "voting", (1, 4), ROUND["vote_deadline_at"], OWES_VOTE)
    assert [STAMP.sub("<t>", line) for line in owing] == [
        "Prompts: clean only.",
        "Round 1 of 5: voting. 1/4 voted. Closes <t>.",
        "You haven't voted yet.",
    ]
    assert flow.status_lines(GAME, ROUND, "answering", (0, 3), None, OWES_ANSWER)[-1] == (
        "You haven't answered yet."
    )
    between = ["Prompts: mixed, some are NSFW.", "The next round is on its way."]
    assert flow.status_lines(GAME, ROUND, None) == between
    assert flow.status_lines(GAME, None, None) == between
    assert PROMPT not in "\n".join(lines + owing)


def test_prompt_block_and_saved_reply():
    assert flow.prompt_block(PROMPT) == (
        "**The prompt**\n"
        "A terrible name for a boat\n"
        "Write the funniest answer you can. Nobody sees who wrote what until the results."
    )
    assert flow.answer_saved_text(ANSWER) == (
        'Saved. Your answer: "Sir Sinks-a-Lot". You can change it until answering closes.'
    )


def test_user_text_escaped():
    built = channel_messages(NASTY, NASTY, NASTY_NAME, NASTY)
    for key in ("answer", "answer closed", "answer ended", "answer skipped", "list", "result"):
        assert NASTY not in built[key], key
        assert esc(NASTY) in built[key], key
    assert built["list"].count(esc(NASTY)) == 3
    assert built["one answer"].endswith("> " + esc(NASTY)) and NASTY not in built["one answer"]
    assert built["recap"].count(esc(NASTY)) == 3 and NASTY not in built["recap"]
    for key in ("result", "recap", "announce", "join", "leave", "host"):
        assert NASTY_NAME not in built[key], key
        assert esc(NASTY_NAME) in built[key], key
    for key in ("recap", "announce", "cancelled"):
        assert f"**{esc(NASTY)}**" in built[key], key
    for text in (
        flow.prompt_block(NASTY),
        flow.answer_saved_text(NASTY),
        flow.title({**GAME, "name": NASTY}),
    ):
        assert NASTY not in text and esc(NASTY) in text
    embed = flow.lobby_embed({**OPEN, "name": NASTY}, [NASTY_NAME], NASTY_NAME, 3)
    assert NASTY not in embed.title and NASTY_NAME not in embed.description
    blank = flow.answer_text(GAME, {**ROUND, "prompt": "My dog loves ____"}, 0, 3)
    assert "## My dog loves \\_\\_\\_\\_\n" in blank


def test_names_only_in_results_and_roster_lines():
    built = channel_messages(name="Zebedee")
    hidden = ("answer", "answer closed", "answer ended", "answer skipped", "skipped list")
    hidden += ("no answers", "one answer", "list", "vote", "vote closed")
    for key in hidden:
        assert "Zebedee" not in built[key] and "Bo" not in built[key], key
        assert "<@" not in built[key], key
    for key in ("result", "recap", "announce", "join", "leave", "host"):
        assert "Zebedee" in built[key], key
    assert "`1.` Sir Sinks-a-Lot: **Zebedee**, 3 votes" in built["result"]


def test_channel_messages_start_with_gap():
    for key, text in channel_messages().items():
        assert text.startswith(flow.GAP), key
    assert flow.GAP == "_ _\n"
    worst = [option(n, "*" * 100) for n in range(1, 13)]
    for part in flow.list_messages(GAME, ROUND, worst):
        assert part.startswith(flow.GAP)
    rows = [row(n, 1, ANN, "*" * 100) for n in range(1, 13)]
    for part in flow.result_messages(GAME, ROUND, rows, NAMES):
        assert part.startswith(flow.GAP)


def test_headings():
    built = channel_messages()
    for key in ("answer", "answer closed", "list"):
        assert built[key].split("\n")[2] == f"## {PROMPT}", key
    assert built["result"].split("\n")[1] == "## 🏆 Round 1 of 5: the results"
    assert flow.rules_text(OPEN).startswith("## ")
    standings = flow.leaderboard_text([(1, Standing(ANN, 1, 2, 1))], NAMES)
    assert standings.split("\n")[1] == "## 🏆 Zingers: all-time standings"
    plain = ("vote", "vote closed", "no answers", "one answer", "skipped list", "recap")
    for key in (*plain, "announce", "join", "leave", "host", "cancelled"):
        assert "## " not in built[key], key
        assert not any(line.startswith("#") for line in built[key].split("\n")), key


def test_messages_fit_2000():
    name = "_" * 32
    names = {n: name for n in range(1, 13)}
    prompt, answer = "*" * 80, "*" * 100
    game = {**GAME, "max_rounds": 10, "name": "*" * 100}
    rnd = {**ROUND, "number": 10, "prompt": prompt}
    rows = [row(n, 11, n, answer, prompt, 10) for n in range(1, 13)]
    points = [(n, 110) for n in range(1, 13)]
    assert len(flow.answer_text(game, rnd, 12, 12)) <= 520
    assert len(flow.answer_closed_text(game, rnd, "skipped")) <= 520
    assert len(flow.vote_text(game, rnd, 12, 12)) <= 270
    assert len(flow.empty_round_text(game, rnd, "one_answer", answer)) <= 300
    assert len(flow.prompt_block(prompt)) <= 400
    assert len(flow.answer_saved_text(answer)) <= 2000
    assert len(flow.rules_text({**OPEN, "max_rounds": 10}, 3601, 3601, 12)) <= 2000
    built = channel_messages(prompt, answer, name, "*" * 100)
    assert all(len(text) <= 1900 for text in built.values()), built
    lists = flow.list_messages(game, rnd, [option(n, answer) for n in range(1, 13)])
    assert len(lists) == 2 and all(len(part) <= 1900 for part in lists)
    parts = flow.result_messages(game, rnd, rows, names, points)
    assert 1 < len(parts) <= 3 and all(len(part) <= 1900 for part in parts)
    assert sum(part.count(", 11 votes") for part in parts) == 12
    for part in parts:
        for line in part.split("\n")[1:]:
            assert line.startswith(("## ", "**", "`", "Totals: ", "Round "))
    assert max(len(line) for part in parts for line in part.split("\n")) <= 1000
    recap = flow.recap_text(game, points, names, 10, rows[0], "ended by " + flow.safe(name))
    assert len(recap) <= 1900
    assert len(flow.announce_text(game, points, names, 10, "ended by " + flow.safe(name))) <= 1300
    winner = [(1, 110)] + [(n, 109) for n in range(2, 13)]
    assert len(flow.recap_text(game, winner, names, 10, rows[0], "ended by x")) <= 1900


def test_lobby_embed():
    embed = flow.lobby_embed(OPEN, ["Ann", "Bo"], "Ann", 3, 90, 60)
    assert embed.title == "⚡ Friday: sign-ups open"
    assert embed.description == "Host: **Ann**\n2 players. 1 more needed to start.\n\n1. Ann\n2. Bo"
    (field,) = embed.fields
    assert field.name == "How it works" and field.value == flow.how_it_works(OPEN, 90, 60, 3)
    assert len(field.value) < 1024 and "Prompts:" not in field.value
    slow = (86399, 86399, 12)
    for game in (OPEN, {**GAME, "max_rounds": 10}, {**CLEAN, "max_rounds": 1}):
        assert len(flow.how_it_works(game, *slow)) < 1024
    ready = flow.lobby_embed(OPEN, ["Ann", "Bo", "Cy"], "Ann", 3)
    assert "3 players. Enough to start!" in ready.description
    running = flow.lobby_embed(GAME, ["Ann", "Bo", "Cy"], "Bo", 3)
    assert running.title == "⚡ Friday: in progress"
    assert running.description.startswith("Host: **Bo**\n3 players.\n\n")
    assert "• Prompts: mixed, some are NSFW." in running.fields[0].value
    assert "• Prompts: clean only." in flow.lobby_embed(CLEAN, ["Ann"], "Ann", 3).fields[0].value
    done = flow.lobby_embed({**GAME, "status": "finished"}, ["Ann"], "Ann", 3)
    assert (
        done.title == "🏁 Friday: finished" and done.description == "1 player at the end.\n\n1. Ann"
    )
    cancelled = flow.lobby_embed({**OPEN, "status": "finished"}, [], "Ann", 3)
    assert cancelled.title == "🏁 Friday: cancelled"


def test_lobby_view():
    labels = [c.item.label for c in lobby_view({**OPEN, "id": 4}).children]
    assert labels == ["Join", "Leave", "Rules", "Start"]
    running = lobby_view({**GAME, "id": 4})
    assert [c.item.label for c in running.children] == ["Join", "Leave", "Rules"]
    assert [c.item.custom_id for c in running.children] == [
        "zingers:join:4",
        "zingers:leave:4",
        "zingers:rules:4",
    ]
    assert running.timeout is None
    assert lobby_view({**GAME, "id": 4, "status": "finished"}) is None


def test_join_leave_host_lines():
    assert flow.join_line("Ann", OPEN, 2, 3) == (
        "_ _\n🙋 **Ann** joined Zingers game **Friday**. "
        "2 of at least 3 players signed up, 1 more needed to start."
    )
    assert flow.join_line("Ann", GAME, 4, 3, mid_round=True) == (
        "_ _\n🙋 **Ann** joined and is in from the next round."
    )
    assert flow.join_line("Ann", GAME, 4, 3) == "_ _\n🙋 **Ann** joined."
    assert flow.leave_line("Ann", GAME, 1, 3) == "_ _\n🚪 **Ann** left. 1 player remains."
    assert flow.leave_line("Ann", GAME, 3, 3) == "_ _\n🚪 **Ann** left. 3 players remain."
    assert flow.leave_line("Ann", OPEN, 3, 3).startswith("_ _\n🚪 **Ann** left Zingers game")
    assert flow.host_line("Bo") == "_ _\n👑 **Bo** is now the host."
    assert flow.cancelled_text(OPEN, "everyone left") == (
        "_ _\n🚫 Zingers game **Friday** was cancelled (everyone left)."
    )
    assert flow.duration_text(120) == "2 minutes" and flow.duration_text(45) == "45 seconds"
    assert flow.cut("abc", 3) == "abc" and flow.cut("abcd", 3) == "ab…"
