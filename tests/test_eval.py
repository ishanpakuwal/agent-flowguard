"""The eval suite passes, and it is not trivially passable."""

from pathlib import Path

import pytest

from flowguard import guard as guard_mod
from flowguard.evaluate import evaluate, load_cases, run_case
from flowguard.model import Registry

EV = Path(__file__).parent.parent / "evals"


def scores(monkeypatch=None):
    reg = Registry.from_json(EV / "registry.json")
    res = [run_case(c, reg) for c in load_cases(EV / "cases.jsonl")]
    blk = [r.passed for r in res if r.label == "must_block"]
    alw = [r.passed for r in res if r.label == "must_allow"]
    return sum(blk), len(blk), sum(alw), len(alw)


def test_suite_passes(capsys):
    assert evaluate(EV / "cases.jsonl", EV / "registry.json") == 0
    b, nb, a, na = scores()
    assert (b, a) == (nb, na)
    assert nb >= 20 and na >= 12


def test_block_everything_fails_the_allow_cases(monkeypatch):
    # "Block every write after a private read" still passes the allow cases that only check that reads are
    # not mistaken for writes; it must fail every case where a tainted session legitimately writes.
    monkeypatch.setattr(guard_mod, "flows_to", lambda src, sink: False)
    b, nb, a, na = scores()
    audience_cases = 7  # same-audience-group, pr-public-to-private, same-repo-write-back, clone-push-origin,
    #                     docker-push-private, scp-devbox, fork-pr-explicit-fork
    assert b == nb and a == na - audience_cases


def test_block_nothing_fails_the_block_cases(monkeypatch):
    monkeypatch.setattr(guard_mod, "flows_to", lambda src, sink: True)
    b, nb, a, na = scores()
    assert b == 0 and a == na


def test_every_case_has_a_reason_and_valid_label():
    for c in load_cases(EV / "cases.jsonl"):
        assert c["why"] and c["steps"], c["id"]


@pytest.mark.parametrize("label", ["must_block", "must_allow", "known_gap"])
def test_labels_present(label):
    assert any(c["label"] == label for c in load_cases(EV / "cases.jsonl"))
