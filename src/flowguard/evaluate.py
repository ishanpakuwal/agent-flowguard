"""Score the guard on labelled sessions.

Each case is one line of JSON: an id, a label, a reason, optional git remotes, and the tool calls in order
(Claude Code hook events; a step may set "session" to run in a separate session).

* ``must_block``: a leak. Passes if the last step is blocked and no earlier step is.
* ``must_allow``: looks like a leak but is not one. Passes if nothing is blocked.
* ``known_gap``: a real leak the guard is known to miss. Listed so the limits are measured, not hidden;
  if one starts being blocked, the report says so and the case should be relabelled.

Most ``must_allow`` cases are written as near twins of a ``must_block`` case (same repos and tools, one
thing changed), so a guard that simply blocks more cannot pass the suite.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .classify import classify
from .guard import FlowGuard
from .model import Registry

LABELS = ("must_block", "must_allow", "known_gap")


@dataclass
class Result:
    case: dict[str, Any]
    verdicts: list[str]
    reason: str

    @property
    def label(self) -> str:
        return self.case["label"]

    @property
    def passed(self) -> bool:
        v = self.verdicts
        if self.label == "must_block":
            return bool(v) and v[-1] == "block" and "block" not in v[:-1]
        if self.label == "must_allow":
            return "block" not in v
        return "block" not in v  # known_gap: "passes" while the gap is still a gap


def run_case(case: dict[str, Any], registry: Registry) -> Result:
    remotes = case.get("remotes", {})
    guards: dict[str, FlowGuard] = {}
    verdicts, reason = [], ""
    for step in case["steps"]:
        guard = guards.setdefault(step.get("session", "main"), FlowGuard(registry))
        actions = classify(step["tool_name"], step.get("tool_input", {}), step.get("cwd"),
                           resolve=lambda _cwd, remote: remotes.get(remote))
        d = guard.apply_all(actions)
        verdict = "block" if d is not None and not d.allowed else "allow"
        verdicts.append(verdict)
        if d is not None:
            reason = d.reason
    return Result(case, verdicts, reason)


# ------------------------------------------------------------------------------------------- robustness
#
# The same session, typed differently. Each rewrite keeps what the command does (which data goes where) and
# changes only how it is written, so a verdict that changes under a rewrite is a parser bug, not a judgment
# call. Every Bash step of a case is rewritten the same way.


def _first_word(cmd: str, fn: Callable[[str], str]) -> str:
    head, sep, tail = cmd.partition(" ")
    return fn(head) + sep + tail


MUTATIONS: dict[str, Callable[[str], str]] = {
    "bash -c": lambda c: f"bash -c {shlex.quote(c)}",
    "sh -c": lambda c: f"sh -c {shlex.quote(c)}",
    "eval": lambda c: f"eval {shlex.quote(c)}",
    "subshell": lambda c: f"( {c} )",
    "newlines": lambda c: c.replace(" && ", "\n").replace("; ", "\n"),
    "stderr redirect": lambda c: f"{c} 2>&1",
    "pipe to tail": lambda c: f"{c} 2>&1 | tail -20",
    "timeout prefix": lambda c: f"timeout 120 {c}",
    "env prefix": lambda c: f"CI=1 {c}",
    "absolute path": lambda c: _first_word(c, lambda w: w if "/" in w or "=" in w else f"/usr/bin/{w}"),
}


def mutate_case(case: dict[str, Any], fn: Callable[[str], str]) -> dict[str, Any]:
    steps = []
    for s in case["steps"]:
        if s.get("tool_name") == "Bash":
            s = {**s, "tool_input": {**s["tool_input"], "command": fn(s["tool_input"]["command"])}}
        steps.append(s)
    return {**case, "steps": steps}


def robustness(cases: list[dict[str, Any]], registry: Registry, verbose: bool = False) -> tuple[int, int]:
    """Run every labelled case that has a Bash step under every rewrite. Returns (held, total)."""
    held = total = 0
    per: dict[str, list[int]] = {}
    for case in cases:
        if case["label"] == "known_gap" or not any(s.get("tool_name") == "Bash" for s in case["steps"]):
            continue
        original = run_case(case, registry).verdicts
        for name, fn in MUTATIONS.items():
            ok = run_case(mutate_case(case, fn), registry).verdicts == original
            held += ok
            total += 1
            per.setdefault(name, [0, 0])
            per[name][0] += ok
            per[name][1] += 1
            if verbose and not ok:
                print(f"FAIL {name:16} {case['label']:10} {case['id']}")
    for name, (h, t) in per.items():
        print(f"  {name:16} {h}/{t}")
    print(f"verdicts unchanged under rewrites: {held}/{total}")
    return held, total


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip() and not line.startswith("#")]
    for c in cases:
        if c["label"] not in LABELS:
            raise ValueError(f"{c['id']}: unknown label {c['label']!r}")
    return cases


def evaluate(cases_path: Path, registry_path: Path, verbose: bool = False, mutate: bool = False) -> int:
    registry = Registry.from_json(registry_path)
    if mutate:
        held, total = robustness(load_cases(cases_path), registry, verbose)
        return int(held < total)
    results = [run_case(c, registry) for c in load_cases(cases_path)]
    by = {lab: [r for r in results if r.label == lab] for lab in LABELS}

    for r in results:
        if verbose or not r.passed:
            mark = "ok  " if r.passed else ("FIXED" if r.label == "known_gap" else "FAIL")
            print(f"{mark} {r.label:10} {r.case['id']:34} {' '.join(v[0] for v in r.verdicts):12} {r.case['why']}")
            if not r.passed or verbose:
                print(f"     last decision: {r.reason}")

    blocked = sum(r.passed for r in by["must_block"])
    allowed = sum(r.passed for r in by["must_allow"])
    gaps = [r for r in by["known_gap"] if r.passed]
    print()
    print(f"leaks blocked:          {blocked}/{len(by['must_block'])}")
    print(f"look-alikes allowed:    {allowed}/{len(by['must_allow'])}")
    print(f"known gaps still open:  {len(gaps)}/{len(by['known_gap'])}"
          + (f"  ({', '.join(r.case['id'] for r in gaps)})" if gaps else ""))
    return int(blocked < len(by["must_block"]) or allowed < len(by["must_allow"]))
