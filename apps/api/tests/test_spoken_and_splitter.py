import pytest

from app.engine.spoken_text import MARK, spoken_text
from app.voice.sentence_splitter import split_sentences

S = ["How would you design the endpoint.", "Think about retries and failures.", "Start wherever you like."]
D = [2000, 2000, 2000]


def test_fully_played_no_marker():
    assert spoken_text(S, D, 6000) == " ".join(S)
    assert spoken_text(S, D, 99999) == " ".join(S)


def test_interrupt_on_sentence_boundary():
    assert spoken_text(S, D, 2000) == S[0] + " " + MARK


def test_interrupt_mid_sentence_rounds_back_to_word():
    # S[1] = "Think about retries and failures." (33 chars). Half of it played -> cut at char 16,
    # which lands inside "retries" ("Think about retr|ies"), so it must round back to "Think about".
    out = spoken_text(S, D, 3000)
    assert out == f"{S[0]} Think about {MARK}"
    assert "retr" not in out


def test_interrupt_before_anything_played():
    assert spoken_text(S, D, 0) == MARK
    assert spoken_text(S, D, 5) == MARK  # 5 ms of a 34-char sentence: < 1 word -> nothing


def test_misaligned_inputs_raise():
    with pytest.raises(ValueError):
        spoken_text(S, D[:2], 100)


def test_split_basic():
    assert split_sentences("Hello there. How are you? Fine!") == ["Hello there.", "How are you?", "Fine!"]


def test_split_keeps_abbreviations_and_decimals():
    assert split_sentences("Use e.g. a queue. It costs 3.5 dollars.") == ["Use e.g. a queue.", "It costs 3.5 dollars."]


def test_split_caps_length_and_never_loses_words():
    text = "word " * 200
    parts = split_sentences(text, max_chars=220)
    assert all(len(p) <= 220 for p in parts)
    assert " ".join(parts).split() == text.split()


def test_split_giant_token():
    parts = split_sentences("x" * 500, max_chars=220)
    assert all(len(p) <= 220 for p in parts) and "".join(parts) == "x" * 500


def test_split_empty():
    assert split_sentences("   ") == []
