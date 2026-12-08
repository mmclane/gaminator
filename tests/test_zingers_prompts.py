"""The Zingers prompt deck: loading, validating and picking."""

import logging
import random
import string

from gaminator.games.zingers.services.prompts import (
    FALLBACK,
    PROMPT_LIMIT,
    Prompt,
    load_prompts,
    pick_prompt,
)

BLANK = "____"
MARKDOWN = "*`~|>#[]\\"


def warnings_in(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def bare(text):
    """A prompt's text without case or punctuation, for spotting near-identical entries."""
    kept = [c for c in text.lower() if c not in string.punctuation]
    return " ".join("".join(kept).split())


def test_packaged_deck():
    prompts = load_prompts(None)
    assert len(prompts) == 300
    assert sum(not p.nsfw for p in prompts) == 189
    assert sum(p.nsfw for p in prompts) == 111
    assert len({bare(p.text) for p in prompts}) == 300
    assert PROMPT_LIMIT == 80
    assert max(len(p.text) for p in prompts) == 66
    for prompt in prompts:
        text = prompt.text
        assert text == " ".join(text.split())
        assert 1 <= len(text) <= PROMPT_LIMIT
        assert "@" not in text and '"' not in text
        assert not any(c in text for c in MARKDOWN), text
        if "_" in text:
            assert text.count(BLANK) == 1 and text.replace(BLANK, "").count("_") == 0, text
    clean = {p.text for p in prompts if not p.nsfw}
    assert len(FALLBACK) >= 3 and all(text in clean for text in FALLBACK)


def test_mixed_entries(tmp_path):
    path = tmp_path / "deck.yaml"
    path.write_text(
        "prompts:\n"
        "  - A plain one\n"
        "  - {text: An adult one, nsfw: true}\n"
        "  - {text: Marked clean, nsfw: false}\n"
        "  - {text: No flag at all}\n"
    )
    assert load_prompts(path) == [
        Prompt("A plain one"),
        Prompt("An adult one", nsfw=True),
        Prompt("Marked clean"),
        Prompt("No flag at all"),
    ]
    assert Prompt("x").nsfw is False


def test_invalid_entries_skipped(tmp_path, caplog):
    path = tmp_path / "deck.yaml"
    path.write_text(
        "prompts:\n"
        "  - A good one\n"
        "  - 7\n"
        "  - {text: 7}\n"
        "  - {nsfw: true}\n"
        '  - {text: Flag is a word, nsfw: "yes"}\n'
        "  - {text: Flag is a number, nsfw: 1}\n"
        "  - ''\n"
        "  - '   '\n"
        "  - {text: '  ', nsfw: true}\n"
        f"  - {'x' * (PROMPT_LIMIT + 1)}\n"
        f"  - {{text: {'z' * (PROMPT_LIMIT + 1)}, nsfw: true}}\n"
        f"  - {'y' * PROMPT_LIMIT}\n"
    )
    with caplog.at_level(logging.WARNING):
        prompts = load_prompts(path)
    assert prompts == [Prompt("A good one"), Prompt("y" * PROMPT_LIMIT)]
    assert len(warnings_in(caplog)) == 1 and "skipped 10" in warnings_in(caplog)[0]


def test_file_override(tmp_path):
    path = tmp_path / "deck.yaml"
    path.write_text(
        "prompts:\n"
        "  - '  A bad   name for a boat '\n"
        "  - A BAD NAME FOR A BOAT\n"
        "  - {text: a bad name for a boat, nsfw: true}\n"
        "  - {text: Another one, nsfw: true}\n"
    )
    assert load_prompts(path) == [Prompt("A bad name for a boat"), Prompt("Another one", True)]
    plain = tmp_path / "plain.yaml"
    plain.write_text("- Just a list\n")
    assert load_prompts(plain) == [Prompt("Just a list")]
    assert load_prompts(str(plain)) == [Prompt("Just a list")]


def test_missing_or_empty_file_falls_back(tmp_path, caplog):
    packaged = load_prompts(None)
    with caplog.at_level(logging.WARNING):
        assert load_prompts(tmp_path / "nope.yaml") == packaged
        assert load_prompts("") == packaged
        assert load_prompts("zingers_prompts.yaml") == packaged
    assert warnings_in(caplog) == []
    empty = tmp_path / "empty.yaml"
    empty.write_text("prompts: []\n")
    assert load_prompts(empty) == packaged
    words = tmp_path / "words.yaml"
    words.write_text("prompts: nothing here\n")
    assert load_prompts(words) == packaged


def test_unreadable_override_falls_back(tmp_path, caplog):
    packaged = load_prompts(None)
    broken = tmp_path / "broken.yaml"
    broken.write_text("prompts:\n  - [A bad name\n")
    binary = tmp_path / "binary.yaml"
    binary.write_bytes(b"prompts:\n  - \xff\xfe boat\n")
    with caplog.at_level(logging.WARNING):
        assert load_prompts(broken) == packaged
        assert load_prompts(binary) == packaged
        assert load_prompts(tmp_path) == packaged
    assert sum("could not read" in w for w in warnings_in(caplog)) == 3


DECK = [Prompt(f"clean {n}") for n in range(6)] + [Prompt(f"adult {n}", True) for n in range(6)]


def test_pick_prompt_unused_first():
    used = {p.text for p in DECK[:5]} | {p.text for p in DECK[6:11]}
    for seed in range(50):
        assert pick_prompt(DECK, random.Random(seed), used, False) in ("clean 5", "adult 5")
    everything = {p.text for p in DECK}
    for seed in range(50):
        assert pick_prompt(DECK, random.Random(seed), everything, False) in everything
    picks = {pick_prompt(DECK, random.Random(seed), set(), False) for seed in range(200)}
    assert picks == everything


def test_pick_prompt_clean_only():
    rng = random.Random(7)
    picks = {pick_prompt(DECK, rng, set(), True) for _ in range(1000)}
    assert picks == {p.text for p in DECK[:6]}


def test_pick_prompt_clean_runs_out():
    deck = [Prompt("clean a"), Prompt("clean b"), Prompt("adult a", True), Prompt("adult b", True)]
    rng = random.Random(3)
    used = {"clean a", "clean b"}
    picks = {pick_prompt(deck, rng, used, True) for _ in range(200)}
    assert picks == {"clean a", "clean b"}
    assert pick_prompt(deck, rng, {"clean a"}, True) == "clean b"


def test_pick_prompt_no_clean_uses_fallback():
    deck = [Prompt("adult a", True), Prompt("adult b", True)]
    rng = random.Random(5)
    picks = {pick_prompt(deck, rng, set(), True) for _ in range(200)}
    assert picks == set(FALLBACK)
    assert pick_prompt(deck, rng, set(FALLBACK[:2]), True) == FALLBACK[2]
    assert pick_prompt(deck, rng, set(), False) in ("adult a", "adult b")
    assert pick_prompt([], rng, set(), False) in FALLBACK
    assert pick_prompt([], rng, set(), True) in FALLBACK
