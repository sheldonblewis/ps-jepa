import pytest

from eval.run import cost, grade, parse_answer


def number(value):
    return {"kind": "number", "value": value, "rel_tol": 0.01, "abs_tol": 2.0}


def test_parse_answer_takes_the_last_marked_line():
    assert parse_answer("ANSWER: 3\nwait, recomputing\nANSWER: **4,200**") == "4,200"
    assert parse_answer("no final line") is None


@pytest.mark.parametrize(
    "text,expect,correct",
    [
        ("ANSWER: 1,005 units", number(1000.0), True),
        ("ANSWER: 1020", number(1000.0), False),
        ("ANSWER: about ten", number(10.0), False),
        ("ANSWER: sos001l12p.", {"kind": "sku", "value": "SOS001L12P"}, True),
        ("ANSWER: Yes, with room to spare", {"kind": "yesno", "value": True}, True),
        ("ANSWER: yes", {"kind": "yesno", "value": False}, False),
        ("ANSWER: unknown", {"kind": "yesno", "value": False}, False),
        ("", number(1.0), False),
    ],
)
def test_grade(text, expect, correct):
    assert grade("twin", None, expect, text)["correct"] is correct


def test_cost_counts_cache_reads_and_writes():
    usage = {"input": 1_000_000, "cache_write": 1_000_000, "cache_read": 1_000_000, "output": 1_000_000}
    assert cost("claude-opus-5-5", usage) == pytest.approx(4 + 5 + 0.4 + 20)


def test_cost_refuses_to_guess_a_price():
    with pytest.raises(KeyError):
        cost("some-other-model", {"input": 1, "cache_write": 0, "cache_read": 0, "output": 1})
