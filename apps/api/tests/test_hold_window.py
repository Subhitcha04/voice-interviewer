import pytest

from app.engine import hold_window as hw
from app.engine.hold_window import hold_window_ms

LONG = "we could check if the same payment already exists by amount and user and return that one"
THINK = 30_000   # hesitation / thinking: the candidate is NOT done (owner request after the S5 GATE run)


@pytest.mark.parametrize(
    "text,ms,rule",
    [
        # finished sentence: no longer cut at 0.6 s (the owner's "it takes 1 second pause as done")
        (LONG + ".", 1500, "terminal_punct"),
        ("Yes.", 3000, "short_answer"),
        (LONG, 2500, "no_terminal_punct"),
        (LONG + "...", 2500, "no_terminal_punct"),                 # ellipsis is not a terminal
        ("", 2000, "empty"),
        # hesitation sounds = thinking -> wait 30 s
        (LONG + ", um", THINK, "hesitation_end"),
        ("Um.", THINK, "hesitation_end"),                          # STT may punctuate fillers
        (LONG + ", ahh", THINK, "hesitation_end"),
        ("Ahh...", THINK, "hesitation_end"),
        ("uhh", THINK, "hesitation_end"),
        ("hmm.", THINK, "hesitation_end"),
        # thinking phrases
        ("I think…", THINK, "thinking_phrase"),
        ("Let me think", THINK, "thinking_phrase"),
        (LONG + ", I think...", THINK, "thinking_phrase"),
        # connectives: mid-thought, but not thinking -> 4 s
        (LONG + " and", 4000, "connective_end"),
        ("I'd use POST on payments, so", 4000, "connective_end"),
    ],
)
def test_rules(text, ms, rule):
    h = hold_window_ms(text)
    assert (h.ms, h.rule) == (ms, rule)


def test_i_think_with_period_is_a_finished_sentence():
    # "I think." must NOT trigger the thinking hold
    assert hold_window_ms(LONG + ". I think.").rule != "thinking_phrase"


def test_trailing_well_is_a_documented_latency_tradeoff():
    # 'well' is a connective, so a finished sentence ending in 'well.' waits 4 s, NOT 30 s (it is not a hesitation).
    h = hold_window_ms("It scales horizontally because the workers are stateless and it works well.")
    assert (h.ms, h.rule) == (4000, "connective_end")


def test_a_filler_in_the_middle_of_a_finished_answer_does_not_stall_for_30_s():
    # only a TRAILING hesitation means "still thinking"; "um" mid-sentence in a finished answer must not cost 30 s
    h = hold_window_ms("So I would, um, use an idempotency key stored with a unique constraint on the payments table.")
    assert h.ms < THINK


def test_hesitation_set_covers_the_sounds_the_owner_named():
    assert {"ah", "ahh", "aah", "um", "uh", "hmm", "er"} <= hw.HESITATION_END


def test_filler_end_stays_the_union_the_runner_imports():
    # runner.py builds its ignore-word set from FILLER_END; it must still contain both kinds
    assert hw.HESITATION_END <= hw.FILLER_END and hw.CONNECTIVE_END <= hw.FILLER_END
