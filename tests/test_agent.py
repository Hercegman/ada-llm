"""Answer clean-up of the agent loop. The loop itself is in the integration tests."""

from ada_llm.agent import tidy_answer
from ada_llm.chat.prompts import REFUSAL


def test_keeps_a_short_answer():
    assert tidy_answer("  Elementary is the one. ", 4) == "Elementary is the one."


def test_cuts_what_the_model_adds_after_the_answer():
    rambling = (
        "Elementary (2012) matches. It is a crime drama.\n\n"
        f"{REFUSAL}\n\nWait, I already found it. So I should answer with the title."
    )
    assert tidy_answer(rambling, 4) == "Elementary (2012) matches. It is a crime drama."


def test_applies_the_sentence_limit():
    assert tidy_answer("One. Two! Three? Four. Five.", 3) == "One. Two! Three?"


def test_a_refusal_or_nothing_is_the_plain_refusal():
    assert tidy_answer("", 4) == REFUSAL
    assert tidy_answer(f"{REFUSAL} But maybe Elementary.", 4) == REFUSAL
