"""The Zingers Answer button, its pop-up, the submit listener, the Vote button and its menu."""

import logging
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest
from discord.ui.view import ViewStore
from zingers_fakes import (
    CHANNEL_ID,
    answers_of,
    click_for,
    interaction_for,
    make_bot,
    play_to_voting,
    press_vote,
    reply_of,
    select_for,
    submit_for,
    view_of,
)

from gaminator.core.util import GameError
from gaminator.games.fiftyfifty import lobby as fiftyfifty_lobby
from gaminator.games.fiftyfifty import vote as fiftyfifty_vote
from gaminator.games.fiftyfifty import write as fiftyfifty_write
from gaminator.games.headlines import forms as headlines_forms
from gaminator.games.headlines import lobby as headlines_lobby
from gaminator.games.headlines import vote as headlines_vote
from gaminator.games.mostlikely import lobby as mostlikely_lobby
from gaminator.games.mostlikely import vote as mostlikely_vote
from gaminator.games.spectrum import guess as spectrum_guess
from gaminator.games.spectrum import lobby as spectrum_lobby
from gaminator.games.spectrum import turn as spectrum_turn
from gaminator.games.zingers import forms, lobby, vote
from gaminator.games.zingers.events import ZingersEvents
from gaminator.games.zingers.forms import (
    ANSWER_TITLE,
    AnswerButton,
    answer_form_id,
    answer_modal,
    handle_answer_click,
    handle_submit,
    value_from_submit,
)
from gaminator.games.zingers.services import game as flow
from gaminator.games.zingers.services.rules import (
    ANSWER_OVER,
    BAD_PICK,
    EMPTY_ANSWER,
    GAME_OVER,
    LEFT,
    NEXT_ROUND,
    NOT_PLAYING,
    OWN_ANSWER,
    VOTE_OVER,
)
from gaminator.games.zingers.vote import (
    BallotButton,
    VoteSelect,
    ballot_view,
    handle_ballot_click,
    handle_vote,
    vote_view,
)

STAMPS = re.compile(r"<t:[0-9]+:R>")
DEALT = re.compile(r"(?:clean|nsfw) prompt [0-9]+")


@pytest.fixture
async def bot(db):
    return make_bot(db)


def http_error(cls, status):
    return cls(SimpleNamespace(status=status, reason="x"), "x")


def warnings_in(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def is_private(interaction):
    """True when every reply to the interaction was sent so only its user sees it."""
    sent = [*interaction.followup.send.await_args_list]
    sent += interaction.response.send_message.await_args_list
    return bool(sent) and all(call.kwargs.get("ephemeral") is True for call in sent)


async def running(bot, users=(11, 12, 13)):
    """A started two-round game. Returns the game and its round, open for answers."""
    game = await bot.repo.create_game(1, "Friday", users[0], CHANNEL_ID)
    for uid in users:
        await bot.repo.join(game["id"], uid)
    await flow.begin_game(bot, game, 2, False)
    game = await bot.repo.get_game(game["id"])
    return game, await bot.repo.get_current_round(game["id"])


def message_of(bot, message_id):
    return next(m for m in bot.channel.messages if m.id == message_id)


def everything_public(bot):
    seen = []
    for message in bot.channel.messages:
        seen += [message.sent or "", message.content or ""]
        seen += [edit.get("content") or "" for edit in message.edits]
    return STAMPS.sub("", "\n".join(seen))


def answer_submit(bot, user_id, rnd, value, layout="label"):
    return submit_for(bot, user_id, answer_form_id(rnd["id"]), "answer", value, layout)


async def pick(bot, user_id, rnd, author):
    """Pick the answer a user wrote from the vote menu. Returns the interaction."""
    target = (await answers_of(bot, rnd))[author]
    interaction = select_for(bot, user_id, rnd["id"], str(target["id"]))
    await handle_vote(interaction, rnd["id"], str(target["id"]))
    return interaction


def modal_of(click):
    click.response.send_modal.assert_awaited_once()
    (modal,) = click.response.send_modal.await_args.args
    return modal


def options_of(interaction):
    """The entries of the vote menu sent with the last reply, as (label, value, description)."""
    (menu,) = view_of(interaction).children
    assert isinstance(menu, VoteSelect)
    return [(o.label, o.value, o.description) for o in menu.item.options]


def test_custom_ids_do_not_collide():
    ids = {
        "lobby": lobby.lobby_custom_id("join", 5),
        "answer": forms.answer_custom_id(5),
        "vote": vote.vote_custom_id(5),
        "ballot": ballot_view(5).children[0].item.custom_id,
        "answerform": forms.answer_form_id(5),
    }
    templates = {
        "lobby": lobby.TEMPLATE,
        "answer": forms.ANSWER_TEMPLATE,
        "vote": vote.VOTE_TEMPLATE,
        "ballot": vote.BALLOT_TEMPLATE,
    }
    foreign = (
        fiftyfifty_lobby.TEMPLATE,
        fiftyfifty_write.TEMPLATE,
        fiftyfifty_write.SUBMIT_TEMPLATE,
        fiftyfifty_vote.TEMPLATE,
        fiftyfifty_vote.GUESS_TEMPLATE,
        mostlikely_lobby.TEMPLATE,
        mostlikely_vote.TEMPLATE,
        spectrum_lobby.TEMPLATE,
        spectrum_turn.WRITE_TEMPLATE,
        spectrum_turn.SUBMIT,
        spectrum_guess.TEMPLATE,
        headlines_lobby.TEMPLATE,
        headlines_forms.ANSWER_TEMPLATE,
        headlines_forms.WRITE_TEMPLATE,
        headlines_forms.SUBMIT,
        headlines_vote.VOTE_TEMPLATE,
        headlines_vote.BALLOT_TEMPLATE,
    )
    assert len(set(ids.values())) == len(ids)
    for kind, custom_id in ids.items():
        for name, template in templates.items():
            assert (template.fullmatch(custom_id) is not None) == (kind == name), (kind, name)
        assert (forms.SUBMIT.fullmatch(custom_id) is not None) == (kind == "answerform"), kind
        for template in foreign:
            assert template.fullmatch(custom_id) is None, (kind, template.pattern)
        assert len(custom_id) <= 100
    theirs = (
        "fiftyfifty:join:5",
        "fiftyfifty:write:5",
        "fiftyfifty:blank:5",
        "fiftyfifty:guess:5",
        "fiftyfifty:vote:5:a",
        "mostlikely:join:5",
        "mostlikely:vote:5",
        "spectrum:join:5",
        "spectrum:target:5",
        "spectrum:writeclue:5",
        "spectrum:guess:5",
        "spectrum:clueform:5",
        "spectrum:guessform:5",
        "headlines:join:5",
        "headlines:answer:5",
        "headlines:write:5",
        "headlines:vote:5",
        "headlines:ballot:5",
        "headlines:answerform:5",
        "headlines:headlineform:5",
    )
    for template in (*templates.values(), forms.SUBMIT):
        for custom_id in theirs:
            assert template.fullmatch(custom_id) is None, (template.pattern, custom_id)
    assert forms.ANSWER_TEMPLATE.fullmatch("zingers:answer:12")["round"] == "12"
    assert vote.VOTE_TEMPLATE.fullmatch("zingers:vote:12")["round"] == "12"
    assert vote.VOTE_TEMPLATE.fullmatch("zingers:vote:12:a") is None
    assert vote.BALLOT_TEMPLATE.fullmatch("zingers:ballot:12")["round"] == "12"
    assert vote.BALLOT_TEMPLATE.fullmatch("zingers:ballot:x") is None
    assert forms.SUBMIT.fullmatch("zingers:answerform:7")["round"] == "7"
    assert forms.SUBMIT.fullmatch("zingers:answerform:x") is None
    assert len(f"zingers:answerform:{2**63}") < 100


async def test_answer_button_rebuilds_from_custom_id(bot):
    match = forms.ANSWER_TEMPLATE.fullmatch("zingers:answer:42")
    item = await AnswerButton.from_custom_id(MagicMock(), MagicMock(), match)
    assert item.round_id == 42 and item.item.custom_id == "zingers:answer:42"
    assert len(item.item.label) <= 80 and item.item.style is discord.ButtonStyle.primary
    assert [c.item.label for c in forms.answer_view(42).children] == ["Answer"]
    assert forms.answer_view(42).timeout is None


async def test_answer_click_opens_modal(bot):
    _, rnd = await running(bot)
    click = click_for(bot, 11)
    await handle_answer_click(click, rnd["id"])
    modal = modal_of(click)
    click.response.defer.assert_not_awaited()
    click.response.send_message.assert_not_awaited()
    assert modal.title == ANSWER_TITLE and len(modal.title) <= 45
    assert modal.custom_id == answer_form_id(rnd["id"]) and modal.timeout is None
    assert modal.is_finished()
    block, label = modal.children
    assert isinstance(block, discord.ui.TextDisplay)
    assert block.content == flow.prompt_block(rnd["prompt"])
    assert rnd["prompt"] in block.content
    assert isinstance(label, discord.ui.Label)
    assert label.text == "Your answer" and len(label.text) <= 45
    assert label.description == rnd["prompt"] and len(label.description) <= 100
    field = label.component
    assert isinstance(field, discord.ui.TextInput) and field.custom_id == "answer"
    assert (field.min_length, field.max_length, field.default) == (1, 100, None)
    assert field.style is discord.TextStyle.short and len(field.placeholder) <= 100

    await flow.submit_answer(bot, rnd["id"], 11, "Sir Sinks-a-Lot")
    again = click_for(bot, 11)
    await handle_answer_click(again, rnd["id"])
    assert modal_of(again).children[1].component.default == "Sir Sinks-a-Lot"
    other = click_for(bot, 12)
    await handle_answer_click(other, rnd["id"])
    theirs = modal_of(other).children[1]
    assert theirs.description == rnd["prompt"] and theirs.component.default is None


def test_modal_text_fits_discord_limits():
    ctx = {"round_id": 2**63, "prompt": "p" * 80, "answer": "a" * 100}
    modal = answer_modal(ctx)
    block, label = modal.children
    assert len(modal.title) <= 45 and len(modal.custom_id) <= 100
    assert len(block.content) <= 4000
    assert len(label.text) <= 45 and len(label.description) <= 100
    assert label.component.default == "a" * 100
    long = answer_modal({"round_id": 1, "prompt": "p" * 300, "answer": None})
    assert len(long.children[1].description) == 100


async def test_answer_click_refusals(bot):
    game, rnd = await running(bot)
    await flow.join_game(bot, game, 14)
    for uid, expected in ((99, NOT_PLAYING), (14, NEXT_ROUND)):
        click = click_for(bot, uid)
        await handle_answer_click(click, rnd["id"])
        click.response.send_modal.assert_not_awaited()
        assert reply_of(click) == expected and is_private(click)
    missing = click_for(bot, 11)
    await handle_answer_click(missing, 9999)
    assert reply_of(missing) == GAME_OVER
    await flow.leave_game(bot, game, 14)
    await flow.join_game(bot, game, 15)
    await flow.join_game(bot, game, 16)
    await flow.leave_game(bot, game, 13)
    left = click_for(bot, 13)
    await handle_answer_click(left, rnd["id"])
    assert reply_of(left) == LEFT
    rnd = await play_to_voting(bot, game)
    closed = click_for(bot, 11)
    await handle_answer_click(closed, rnd["id"])
    assert reply_of(closed) == ANSWER_OVER
    closed.response.send_modal.assert_not_awaited()
    await flow.finish(bot, game)
    over = click_for(bot, 11)
    await handle_answer_click(over, rnd["id"])
    assert reply_of(over) == GAME_OVER


async def test_answer_click_missed_window_logged(bot, caplog):
    _, rnd = await running(bot)
    click = click_for(bot, 11)
    click.response.send_modal.side_effect = http_error(discord.NotFound, 404)
    with caplog.at_level(logging.WARNING):
        await handle_answer_click(click, rnd["id"])
    (warning,) = warnings_in(caplog)
    assert "the click expired" in warning and f"round {rnd['id']}" in warning
    assert not DEALT.search(warning)
    click.response.send_message.assert_not_awaited()
    failing = click_for(bot, 11)
    failing.response.send_modal.side_effect = GameError("nope")
    await handle_answer_click(failing, rnd["id"])
    assert reply_of(failing) == "nope"


def test_value_from_submit():
    def payload(layout, items):
        if layout == "row":
            return {"components": [{"type": 1, "components": [item]} for item in items]}
        return {"components": [{"type": 10}] + [{"type": 18, "component": i} for i in items]}

    answer = {"type": 4, "custom_id": "answer", "value": "Boaty"}
    other = {"type": 4, "custom_id": "other", "value": "Shock"}
    for layout in ("label", "row"):
        assert value_from_submit(payload(layout, [answer]), "answer") == "Boaty"
        assert value_from_submit(payload(layout, [other, answer]), "answer") == "Boaty"
        assert value_from_submit(payload(layout, [other]), "answer") is None
        assert value_from_submit(payload(layout, []), "answer") is None
        number = {"type": 4, "custom_id": "answer", "value": 7}
        assert value_from_submit(payload(layout, [number]), "answer") is None
        select = {"type": 3, "custom_id": "answer", "value": "Boaty"}
        assert value_from_submit(payload(layout, [select]), "answer") is None
    assert value_from_submit({"components": "nope"}, "answer") is None
    assert value_from_submit({"components": ["nope", None, 7]}, "answer") is None
    assert value_from_submit({"components": [{"type": 18, "component": "x"}]}, "answer") is None
    assert value_from_submit({"components": [{"type": 1, "components": "x"}]}, "answer") is None
    assert value_from_submit({}, "answer") is None
    assert value_from_submit(None, "answer") is None
    assert value_from_submit("text", "answer") is None


async def test_listener_ignores_other_interactions(bot):
    _, rnd = await running(bot)
    before = len(bot.channel.messages)
    click = interaction_for(bot, 11)
    click.type = discord.InteractionType.component
    click.data = {"custom_id": answer_form_id(rnd["id"])}
    assert not await handle_submit(click)
    for custom_id in (
        "spectrum:clueform:1",
        "spectrum:guessform:1",
        "fiftyfifty:blank:1",
        "headlines:answerform:1",
        "headlines:headlineform:1",
        "zingers:answer:1",
        "zingers:vote:1",
        "zingers:ballot:1",
        "zingers:answerform:",
        "",
        7,
    ):
        foreign = submit_for(bot, 11, custom_id, "answer", "Boaty")
        assert not await handle_submit(foreign)
        foreign.response.defer.assert_not_awaited()
        foreign.followup.send.assert_not_awaited()
    odd = interaction_for(bot, 11)
    odd.type = discord.InteractionType.modal_submit
    odd.data = None
    assert not await handle_submit(odd)
    assert len(bot.channel.messages) == before
    assert (await bot.repo.round_context(rnd["id"], 11))["answer"] is None


async def test_submit_with_no_modal_in_memory(bot):
    _, rnd = await running(bot)
    restarted = make_bot(bot.repo.db)
    restarted.channel = bot.channel
    restarted.get_channel = bot.get_channel
    cog = SimpleNamespace(bot=restarted)
    listener = ZingersEvents.on_interaction
    for uid, layout in ((11, "label"), (12, "row"), (13, "label")):
        submit = answer_submit(restarted, uid, rnd, f"answer of a{uid}", layout)
        await listener(cog, submit)
        assert reply_of(submit).startswith(f'Saved. Your answer: "answer of a{uid}".')
    rnd = await bot.repo.get_round(rnd["id"])
    assert rnd["answer_closed_at"] and rnd["vote_message_id"]


async def test_modals_are_never_stored(bot):
    _, rnd = await running(bot)
    store = ViewStore(MagicMock())
    click = click_for(bot, 11)

    async def send_modal(modal):
        if not modal.is_finished():
            store.add_view(modal)

    click.response.send_modal.side_effect = send_modal
    await handle_answer_click(click, rnd["id"])
    click.response.send_modal.assert_awaited_once()
    assert store._modals == {}
    built = answer_modal(await bot.repo.round_context(rnd["id"], 11))
    assert type(built) is discord.ui.Modal


async def test_answer_submit_saves_and_changes(bot):
    _, rnd = await running(bot)
    message = message_of(bot, rnd["answer_message_id"])
    first = answer_submit(bot, 11, rnd, "  Sir   Sinks-a-Lot ")
    assert await handle_submit(first)
    assert reply_of(first) == (
        'Saved. Your answer: "Sir Sinks-a-Lot". You can change it until answering closes.'
    )
    assert "1/3 answered." in message.content
    edits = len(message.edits)
    again = answer_submit(bot, 11, rnd, "x" * 150)
    assert await handle_submit(again)
    assert (await bot.repo.round_context(rnd["id"], 11))["answer"] == "x" * 100
    assert len(message.edits) == edits and "1/3 answered." in message.content
    styled = answer_submit(bot, 12, rnd, "*bold* _move_")
    assert await handle_submit(styled)
    assert reply_of(styled).startswith('Saved. Your answer: "\\*bold\\* \\_move\\_".')
    assert "Sinks" not in everything_public(bot) and "bold" not in everything_public(bot)


async def test_answer_submit_empty(bot):
    _, rnd = await running(bot)
    for value in ("", "   ", None):
        submit = answer_submit(bot, 11, rnd, value)
        assert await handle_submit(submit)
        assert reply_of(submit) == EMPTY_ANSWER and is_private(submit)
    assert (await bot.repo.round_context(rnd["id"], 11))["answer"] is None
    assert "0/3 answered." in message_of(bot, rnd["answer_message_id"]).content


async def test_answer_submit_after_close(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    late = answer_submit(bot, 11, rnd, "too late")
    assert await handle_submit(late)
    assert reply_of(late) == ANSWER_OVER
    rows = await answers_of(bot, rnd)
    assert rows[11]["answer"] == "answer of a11"
    await flow.finish(bot, game)
    over = answer_submit(bot, 11, rnd, "much too late")
    assert await handle_submit(over)
    assert reply_of(over) == GAME_OVER
    missing = submit_for(bot, 11, answer_form_id(9999), "answer", "nothing there")
    assert await handle_submit(missing)
    assert reply_of(missing) == GAME_OVER


async def test_answer_submit_after_leave_refused(bot):
    game, rnd = await running(bot, users=(11, 12, 13, 14))
    await flow.leave_game(bot, game, 14)
    submit = answer_submit(bot, 14, rnd, "gone but typing")
    assert await handle_submit(submit)
    assert reply_of(submit) == LEFT
    assert (await answers_of(bot, rnd))[14]["answer"] is None


async def test_answer_racing_leave_is_refused(bot, monkeypatch):
    game, rnd = await running(bot, users=(11, 12, 13, 14))
    real = bot.repo.save_answer

    async def leaving_first(round_id, player_id, text):
        player = await bot.repo.get_player(game["id"], 14)
        await bot.repo.leave(player["id"])
        return await real(round_id, player_id, text)

    monkeypatch.setattr(bot.repo, "save_answer", leaving_first)
    assert await flow.submit_answer(bot, rnd["id"], 14, "just in time?") == LEFT
    assert (await answers_of(bot, rnd))[14]["answer"] is None


async def test_vote_racing_leave_is_refused(bot, monkeypatch):
    game, rnd = await running(bot, users=(11, 12, 13, 14))
    rnd = await play_to_voting(bot, game)
    target = (await answers_of(bot, rnd))[11]
    real = bot.repo.cast_vote

    async def leaving_first(round_id, player_id, answer_id):
        player = await bot.repo.get_player(game["id"], 14)
        await bot.repo.leave(player["id"])
        return await real(round_id, player_id, answer_id)

    monkeypatch.setattr(bot.repo, "cast_vote", leaving_first)
    assert await flow.submit_vote(bot, rnd["id"], 14, str(target["id"])) == LEFT
    assert (await bot.repo.round_context(rnd["id"], 14))["my_vote"] is None


async def test_last_answer_opens_vote_after_the_reply(bot):
    _, rnd = await running(bot)
    for uid in (11, 12):
        assert await handle_submit(answer_submit(bot, uid, rnd, f"answer of a{uid}"))
    last = answer_submit(bot, 13, rnd, "answer of a13")
    seen = []

    async def replying(*args, **kwargs):
        seen.append((await bot.repo.get_round(rnd["id"]))["answer_closed_at"])

    last.followup.send.side_effect = replying
    assert await handle_submit(last)
    assert seen == [None]
    assert (await bot.repo.get_round(rnd["id"]))["vote_message_id"]


async def test_submit_saved_when_defer_fails(bot, caplog):
    _, rnd = await running(bot)
    submit = answer_submit(bot, 11, rnd, "Sir Sinks-a-Lot")
    submit.response.defer.side_effect = http_error(discord.NotFound, 404)
    submit.response.is_done = lambda: False
    with caplog.at_level(logging.WARNING):
        assert await handle_submit(submit)
    assert (await bot.repo.round_context(rnd["id"], 11))["answer"] == "Sir Sinks-a-Lot"
    assert any("could not defer an answer submit" in w for w in warnings_in(caplog))
    assert reply_of(submit).startswith("Saved.")
    second = answer_submit(bot, 12, rnd, "Boaty")
    second.response.defer.side_effect = http_error(discord.NotFound, 404)
    second.response.is_done = lambda: False
    second.response.send_message.side_effect = http_error(discord.NotFound, 404)
    with caplog.at_level(logging.WARNING):
        assert await handle_submit(second)
    assert (await bot.repo.round_context(rnd["id"], 12))["answer"] == "Boaty"
    assert any("could not answer an answer submit" in w for w in warnings_in(caplog))
    logged = "\n".join(warnings_in(caplog))
    assert "Boaty" not in logged and "Sinks" not in logged


async def test_submit_unexpected_error_replies(bot, monkeypatch, caplog):
    _, rnd = await running(bot)

    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    with monkeypatch.context() as patch:
        patch.setattr(flow, "submit_answer", broken)
        submit = answer_submit(bot, 11, rnd, "my secret words")
        assert await handle_submit(submit)
    assert reply_of(submit) == "Something went wrong; the logs have details."
    assert is_private(submit)
    assert any("answer submit failed for round" in r.getMessage() for r in caplog.records)
    assert "my secret words" not in "\n".join(r.getMessage() for r in caplog.records)

    async def refused(*args, **kwargs):
        raise GameError("not now")

    with monkeypatch.context() as patch:
        patch.setattr(flow, "submit_answer", refused)
        told = answer_submit(bot, 11, rnd, "Boaty")
        assert await handle_submit(told)
    assert reply_of(told) == "not now"
    monkeypatch.setattr(flow, "close_step_if_done", broken)
    again = answer_submit(bot, 11, rnd, "Boaty")
    assert await handle_submit(again)
    assert reply_of(again).startswith("Saved.")
    assert any("after a submit failed" in r.getMessage() for r in caplog.records)
    voted = select_for(bot, 11, rnd["id"], "1")
    await handle_vote(voted, rnd["id"], "1")
    assert reply_of(voted) == VOTE_OVER
    assert any("after a vote failed" in r.getMessage() for r in caplog.records)
    assert "Boaty" not in "\n".join(r.getMessage() for r in caplog.records)


async def test_submit_replies_are_ephemeral(bot):
    game, rnd = await running(bot)
    await flow.join_game(bot, game, 14)
    submits = [
        answer_submit(bot, 99, rnd, "outsider"),
        answer_submit(bot, 14, rnd, "late joiner"),
        answer_submit(bot, 11, rnd, ""),
        answer_submit(bot, 11, rnd, "one"),
        answer_submit(bot, 11, rnd, "two"),
        answer_submit(bot, 12, rnd, "three"),
        answer_submit(bot, 13, rnd, "four"),
        answer_submit(bot, 13, rnd, "five"),
    ]
    for submit in submits:
        assert await handle_submit(submit)
        submit.response.defer.assert_awaited_once_with(ephemeral=True)
        submit.response.send_modal.assert_not_called()
        assert is_private(submit), reply_of(submit)
    assert reply_of(submits[0]) == NOT_PLAYING
    assert reply_of(submits[1]) == NEXT_ROUND
    assert reply_of(submits[2]) == EMPTY_ANSWER
    assert reply_of(submits[-1]) == ANSWER_OVER
    assert (await bot.repo.get_round(rnd["id"]))["vote_message_id"]


async def test_vote_select_defers_first(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    target = (await answers_of(bot, rnd))[12]
    click = select_for(bot, 11, rnd["id"], str(target["id"]))
    order = []
    real = bot.repo.round_context

    async def reading(*args):
        order.append("read")
        return await real(*args)

    async def deferring(**kwargs):
        order.append(("defer", kwargs))

    bot.repo.round_context = reading
    click.response.defer.side_effect = deferring
    await handle_vote(click, rnd["id"], str(target["id"]))
    assert order[0] == ("defer", {"ephemeral": True}) and "read" in order[1:]
    click.response.send_modal.assert_not_called()
    assert reply_of(click) == flow.vote_saved_text(target["position"])

    failing = select_for(bot, 12, rnd["id"], "abc")
    failing.response.defer.side_effect = http_error(discord.NotFound, 404)
    failing.response.is_done = lambda: False
    await handle_vote(failing, rnd["id"], "abc")
    assert reply_of(failing) == BAD_PICK and is_private(failing)


async def test_vote_message_has_one_vote_button(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    message = message_of(bot, rnd["vote_message_id"])
    (button,) = message.view.children
    assert isinstance(button, BallotButton) and button.item.label == "Vote"
    assert button.item.custom_id == f"zingers:ballot:{rnd['id']}"
    assert not hasattr(button.item, "options")
    assert "answer of" not in message.sent and "answer of" not in message.content


async def test_ballot_click_sends_private_menu_without_own_answer(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    rows = await answers_of(bot, rnd)
    for uid in (11, 12, 13):
        press = await press_vote(bot, uid, rnd["id"])
        press.response.defer.assert_awaited_once_with(ephemeral=True)
        assert reply_of(press) == flow.BALLOT_TEXT and is_private(press)
        others = sorted((r for u, r in rows.items() if u != uid), key=lambda r: r["position"])
        assert options_of(press) == [
            (f"{r['position']}. {r['answer']}", str(r["id"]), None) for r in others
        ]
        assert view_of(press).timeout is None
    public = everything_public(bot)
    for uid in (11, 12, 13):
        assert f"U{uid}" not in public


async def test_ballot_click_refusals(bot):
    game, rnd = await running(bot, users=(11, 12, 13, 14))
    early = await press_vote(bot, 11, rnd["id"])
    assert reply_of(early) == VOTE_OVER and view_of(early) is None
    await flow.join_game(bot, game, 15)
    rnd = await play_to_voting(bot, game)
    await flow.leave_game(bot, game, 14)
    for uid, expected in ((99, NOT_PLAYING), (15, NEXT_ROUND), (14, LEFT)):
        press = await press_vote(bot, uid, rnd["id"])
        assert reply_of(press) == expected and is_private(press)
        assert view_of(press) is None
    missing = await press_vote(bot, 11, 9999)
    assert reply_of(missing) == GAME_OVER
    for voter, author in ((11, 12), (12, 11), (13, 11)):
        await pick(bot, voter, rnd, author)
    closed = await press_vote(bot, 11, rnd["id"])
    assert reply_of(closed) == VOTE_OVER and view_of(closed) is None
    await flow.finish(bot, game)
    over = await press_vote(bot, 11, rnd["id"])
    assert reply_of(over) == GAME_OVER


async def test_ballot_click_defers_first_and_survives_errors(bot, monkeypatch, caplog):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    order = []
    real = bot.repo.round_context

    async def reading(*args):
        order.append("read")
        return await real(*args)

    async def deferring(**kwargs):
        order.append(("defer", kwargs))

    click = interaction_for(bot, 11)
    click.response.defer.side_effect = deferring
    monkeypatch.setattr(bot.repo, "round_context", reading)
    await handle_ballot_click(click, rnd["id"])
    assert order[0] == ("defer", {"ephemeral": True}) and "read" in order[1:]
    assert len(options_of(click)) == 2

    failing = interaction_for(bot, 12)
    failing.response.defer.side_effect = http_error(discord.NotFound, 404)
    failing.response.is_done = lambda: False
    with caplog.at_level(logging.WARNING):
        await handle_ballot_click(failing, rnd["id"])
    assert any("could not defer a vote press" in w for w in warnings_in(caplog))
    assert reply_of(failing) == flow.BALLOT_TEXT and is_private(failing)
    assert len(options_of(failing)) == 2

    async def broken(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(flow, "ballot_for", broken)
    crashed = await press_vote(bot, 13, rnd["id"])
    assert reply_of(crashed) == "Something went wrong; the logs have details."
    assert view_of(crashed) is None and is_private(crashed)
    assert any("vote press failed" in r.getMessage() and r.exc_info for r in caplog.records)

    async def refused(*args):
        raise GameError("Not now.")

    monkeypatch.setattr(flow, "ballot_for", refused)
    told = await press_vote(bot, 13, rnd["id"])
    assert reply_of(told) == "Not now." and view_of(told) is None


async def test_vote_button_and_menu_rebuild_after_restart(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    (posted,) = message_of(bot, rnd["vote_message_id"]).view.children
    restarted = make_bot(bot.repo.db)
    restarted.channel = bot.channel
    restarted.get_channel = bot.get_channel

    match = BallotButton.__discord_ui_compiled_template__.fullmatch(posted.item.custom_id)
    button = await BallotButton.from_custom_id(interaction_for(restarted, 11), posted.item, match)
    assert button.round_id == rnd["id"] and button.item.custom_id == posted.item.custom_id
    assert button.item.label == "Vote"
    press = interaction_for(restarted, 11)
    await button.callback(press)
    assert reply_of(press) == flow.BALLOT_TEXT and is_private(press)
    (menu,) = view_of(press).children
    assert len(menu.item.options) == 2

    match = VoteSelect.__discord_ui_compiled_template__.fullmatch(menu.item.custom_id)
    rebuilt = await VoteSelect.from_custom_id(interaction_for(restarted, 11), menu.item, match)
    assert rebuilt.round_id == rnd["id"] and rebuilt.item.custom_id == menu.item.custom_id
    assert [o.value for o in rebuilt.item.options] == [o.value for o in menu.item.options]
    assert [o.label for o in rebuilt.item.options] == [o.label for o in menu.item.options]
    target = (await answers_of(bot, rnd))[12]
    assert str(target["id"]) in [o.value for o in rebuilt.item.options]
    click = interaction_for(restarted, 11)
    rebuilt.item._values = [str(target["id"])]
    await rebuilt.callback(click)
    assert reply_of(click) == flow.vote_saved_text(target["position"])
    assert (await bot.repo.round_context(rnd["id"], 11))["my_vote"] == target["id"]
    empty = interaction_for(restarted, 12)
    rebuilt.item._values = []
    await rebuilt.callback(empty)
    assert reply_of(empty) == BAD_PICK
    assert "1/3 voted." in message_of(bot, rnd["vote_message_id"]).content
    assert message_of(bot, rnd["vote_message_id"]).view.children == [posted]


def test_dynamic_items_rebuild_from_bare_custom_ids():
    for cls, custom_id in (
        (BallotButton, "zingers:ballot:42"),
        (VoteSelect, "zingers:vote:42"),
        (AnswerButton, "zingers:answer:42"),
    ):
        match = cls.__discord_ui_compiled_template__.fullmatch(custom_id)
        assert match is not None and int(match["round"]) == 42
    assert BallotButton.__discord_ui_compiled_template__.fullmatch("zingers:vote:42") is None
    assert VoteSelect.__discord_ui_compiled_template__.fullmatch("zingers:ballot:42") is None
    button = BallotButton(42)
    assert button.round_id == 42 and button.item.custom_id == "zingers:ballot:42"
    (only,) = ballot_view(42).children
    assert isinstance(only, BallotButton) and ballot_view(42).timeout is None


def test_vote_view_options():
    rows = [
        {"id": 31, "position": 1, "answer": "First *one*"},
        {"id": 30, "position": 2, "answer": "a" * 100},
    ]
    (menu,) = vote_view(8, rows).children
    assert menu.item.custom_id == "zingers:vote:8"
    assert menu.item.placeholder == "Pick the funniest answer"
    assert (menu.item.min_values, menu.item.max_values) == (1, 1)
    assert [(o.label, o.value, o.description) for o in menu.item.options] == [
        ("1. First *one*", "31", None),
        ("2. " + "a" * 96 + "…", "30", None),
    ]
    eleven = [{"id": n, "position": n, "answer": "a"} for n in range(1, 12)]
    assert len(vote_view(8, eleven).children[0].item.options) == 11
    assert all(len(o.label) <= 100 for o in vote_view(8, rows).children[0].item.options)
    assert vote_view(8, rows).timeout is None


async def test_vote_saves_and_changes(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    rows = await answers_of(bot, rnd)
    message = message_of(bot, rnd["vote_message_id"])
    first = await pick(bot, 11, rnd, 12)
    assert reply_of(first) == (
        f"Your vote is on answer **{rows[12]['position']}**. You can change it until voting closes."
    )
    assert is_private(first) and "1/3 voted." in message.content
    edits = len(message.edits)
    changed = await pick(bot, 11, rnd, 13)
    assert reply_of(changed) == flow.vote_saved_text(rows[13]["position"])
    assert (await bot.repo.round_context(rnd["id"], 11))["my_vote"] == rows[13]["id"]
    assert len(message.edits) == edits and "1/3 voted." in message.content
    assert (await bot.repo.get_round(rnd["id"]))["closed_at"] is None


async def test_vote_own_answer_refused(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    own = await pick(bot, 11, rnd, 11)
    assert reply_of(own) == OWN_ANSWER and is_private(own)
    assert (await bot.repo.round_context(rnd["id"], 11))["my_vote"] is None
    assert "0/3 voted." in message_of(bot, rnd["vote_message_id"]).content


async def test_vote_bad_value(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    other = await bot.repo.create_game(2, "Other", 21, CHANNEL_ID)
    for uid in (21, 22, 23):
        await bot.repo.join(other["id"], uid)
    await flow.begin_game(bot, other, 1, False)
    elsewhere = await play_to_voting(bot, other)
    foreign = (await answers_of(bot, elsewhere))[21]
    for value in ("", "abc", "-1", "1.5", "９", "9" * 19, "999999", str(foreign["id"])):
        click = select_for(bot, 11, rnd["id"], value)
        await handle_vote(click, rnd["id"], value)
        assert reply_of(click) == BAD_PICK, value
    assert (await bot.repo.round_context(rnd["id"], 11))["my_vote"] is None


async def test_vote_for_unanswered_row_refused(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game, {11: "one", 12: "two"})
    blank = (await answers_of(bot, rnd))[13]
    assert blank["answer"] is None and blank["position"] is None
    click = select_for(bot, 11, rnd["id"], str(blank["id"]))
    await handle_vote(click, rnd["id"], str(blank["id"]))
    assert reply_of(click) == BAD_PICK
    press = await press_vote(bot, 13, rnd["id"])
    assert len(options_of(press)) == 2


async def test_vote_after_close(bot):
    game, rnd = await running(bot)
    early = select_for(bot, 11, rnd["id"], "1")
    await handle_vote(early, rnd["id"], "1")
    assert reply_of(early) == VOTE_OVER
    rnd = await play_to_voting(bot, game)
    for voter, author in ((11, 12), (12, 11), (13, 11)):
        await pick(bot, voter, rnd, author)
    assert (await bot.repo.get_round(rnd["id"]))["outcome"] == "voted"
    late = await pick(bot, 11, rnd, 13)
    assert reply_of(late) == VOTE_OVER
    scored = await bot.repo.scored_answers(game["id"], rnd["id"])
    assert {a.author_id: a.votes for a in scored} == {11: 2, 12: 1, 13: 0}
    await flow.finish(bot, game)
    over = await pick(bot, 11, rnd, 13)
    assert reply_of(over) == GAME_OVER


async def test_vote_late_joiner_refused(bot):
    game, rnd = await running(bot)
    await flow.join_game(bot, game, 14)
    rnd = await play_to_voting(bot, game)
    late = await pick(bot, 14, rnd, 11)
    assert reply_of(late) == NEXT_ROUND
    outsider = await pick(bot, 99, rnd, 11)
    assert reply_of(outsider) == NOT_PLAYING
    assert await bot.repo.vote_progress(rnd["id"]) == (0, 3)


async def test_last_vote_posts_result_after_the_reply(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    await pick(bot, 11, rnd, 12)
    await pick(bot, 12, rnd, 11)
    target = (await answers_of(bot, rnd))[11]
    last = select_for(bot, 13, rnd["id"], str(target["id"]))
    seen = []

    async def replying(*args, **kwargs):
        seen.append((await bot.repo.get_round(rnd["id"]))["closed_at"])

    last.followup.send.side_effect = replying
    await handle_vote(last, rnd["id"], str(target["id"]))
    assert seen == [None]
    assert (await bot.repo.get_round(rnd["id"]))["outcome"] == "voted"


async def test_vote_replies_are_ephemeral(bot):
    game, rnd = await running(bot)
    rnd = await play_to_voting(bot, game)
    clicks = [
        await pick(bot, 99, rnd, 11),
        await pick(bot, 11, rnd, 11),
        await pick(bot, 11, rnd, 12),
        await pick(bot, 11, rnd, 13),
        await pick(bot, 12, rnd, 11),
        await pick(bot, 13, rnd, 11),
        await pick(bot, 13, rnd, 12),
    ]
    for click in clicks:
        click.response.defer.assert_awaited_once_with(ephemeral=True)
        assert is_private(click), reply_of(click)
    assert reply_of(clicks[-1]) == VOTE_OVER
    public = everything_public(bot)
    assert "Your vote is on" not in public
