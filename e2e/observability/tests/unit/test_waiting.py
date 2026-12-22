import pytest

from observability_e2e.waiting import CheckError, wait_until_fine


def answers(*problems):
    """A check that gives these answers, and then the last one for ever."""
    remaining = list(problems)
    return lambda: remaining.pop(0) if len(remaining) > 1 else remaining[0]


def test_it_waits_until_the_problem_is_gone(capsys):
    wait_until_fine(answers("no target", "no target", None), "targets", timeout=5, poll_interval=0)
    assert capsys.readouterr().out.count("no target") == 1


def test_it_gives_up_and_says_what_is_wrong():
    with pytest.raises(CheckError, match="targets, after 0s: no target"):
        wait_until_fine(answers("no target"), "targets", timeout=0, poll_interval=0)


def test_a_program_that_does_not_answer_is_a_problem():
    def refused():
        raise ConnectionRefusedError("refused")

    with pytest.raises(CheckError, match="ConnectionRefusedError: refused"):
        wait_until_fine(refused, "targets", timeout=0, poll_interval=0)


def test_a_problem_that_comes_back_is_not_silence():
    with pytest.raises(CheckError, match="it flaps"):
        wait_until_fine(answers(None, None, "it flaps"), "no alert", timeout=0, hold=5, poll_interval=0.001)
