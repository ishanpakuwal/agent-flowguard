"""Claude Code hooks.

PreToolUse: classify the call, update the session's labels, and deny (or ask the user) when a write would
carry private data somewhere wider. When nothing is wrong the hook prints nothing, so Claude Code's normal
permission flow is unchanged: the guard never grants anything, it only objects.

PostToolUse: a call that was flagged and still ran was approved by the user. Record that, so
``flowguard learn`` can propose standing rules from real approvals. Flagged calls that never ran count as
denials.

State lives in $FLOWGUARD_HOME (default ~/.flowguard): registry.json, rules.json, sessions/<id>.json,
history.jsonl (flagged calls and whether they ran), decisions.jsonl (every decision, an audit log) and
visibility.json (GitHub lookup cache). Claude Code can run tool calls in parallel, so every read-modify-write
of that state happens under a file lock.

Environment: $FLOWGUARD_MODE is "ask" (default) or "deny". $FLOWGUARD_LOOKUP=0 turns off GitHub lookups, so
only registry.json is used and unlisted repositories fail closed.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

try:
    import fcntl
except ImportError:  # Windows: no advisory locks; parallel calls may race on state
    fcntl = None  # type: ignore[assignment]

from .classify import classify
from .guard import FlowGuard
from .learn import Event, Rule
from .model import Registry
from .visibility import GitHubLookup


def home() -> Path:
    return Path(os.environ.get("FLOWGUARD_HOME", Path.home() / ".flowguard"))


@contextlib.contextmanager
def locked() -> Iterator[None]:
    home().mkdir(parents=True, exist_ok=True)
    with open(home() / ".lock", "w") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_UN)


def lookup() -> GitHubLookup | None:
    if os.environ.get("FLOWGUARD_LOOKUP", "1") == "0":
        return None
    return GitHubLookup(home() / "visibility.json")


def load_registry() -> Registry:
    p = Path(os.environ.get("FLOWGUARD_REGISTRY", home() / "registry.json"))
    return Registry.from_json(p, lookup()) if p.exists() else Registry(lookup=lookup())


def audit(session: str, tool: str, decision: Any) -> None:
    a = decision.action
    row = {"time": time.time(), "session": session, "tool": tool, "verdict": decision.verdict,
           "op": a.op if a else None, "target": a.target if a else None, "reason": decision.reason}
    with open(home() / "decisions.jsonl", "a") as fh:
        fh.write(json.dumps(row) + "\n")


def rule_to_dict(r: Rule) -> dict[str, Any]:
    return {"target": r.target, "sources": sorted(r.sources) if r.sources is not None else None,
            "surface": r.surface, "digest": r.digest, "expires_at": r.expires_at}


def rule_from_dict(d: dict[str, Any]) -> Rule:
    src = d.get("sources")
    return Rule(d["target"], frozenset(src) if src is not None else None, d.get("surface"), d.get("digest"),
                d.get("expires_at"))


def load_rules() -> list[Rule]:
    p = home() / "rules.json"
    return [rule_from_dict(d) for d in json.loads(p.read_text())] if p.exists() else []


def read_history(path: Path | None = None) -> list[dict[str, Any]]:
    p = path or home() / "history.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def write_history(rows: list[dict[str, Any]], path: Path | None = None) -> None:
    p = path or home() / "history.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))


def history_events(rows: list[dict[str, Any]]) -> list[Event]:
    return [Event(frozenset(r["sources"]), r["target"], r["surface"], r["digest"], r["status"] == "approved")
            for r in rows]


def _session_path(session_id: str) -> Path:
    safe = "".join(c for c in session_id if c.isalnum() or c in "-_") or "default"
    return home() / "sessions" / f"{safe}.json"


def pre(event: dict[str, Any]) -> dict[str, Any] | None:
    session = str(event.get("session_id", "default"))
    tool = event.get("tool_name", "")
    actions = classify(tool, event.get("tool_input", {}) or {}, event.get("cwd"))
    if not actions:
        return None
    with locked():
        guard = FlowGuard.load(_session_path(session), load_registry(), load_rules())
        n = len(guard.log)
        decision = guard.apply_all(actions)
        guard.save(_session_path(session))
        for d in guard.log[n:]:
            audit(session, tool, d)
        if decision is None or decision.allowed:
            return None
        a = decision.action
        assert a is not None
        rows = read_history()
        rows.append({"tool_use_id": event.get("tool_use_id"), "session": session, "time": time.time(),
                     "sources": list(decision.tainted_by), "target": a.target, "surface": a.surface,
                     "digest": a.digest, "status": "pending"})
        write_history(rows)

    mode = os.environ.get("FLOWGUARD_MODE", "ask")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny" if mode == "deny" else "ask",
                                   "permissionDecisionReason": f"flowguard: {decision.reason}"}}


def post(event: dict[str, Any]) -> None:
    tid = event.get("tool_use_id")
    if not tid:
        return
    with locked():
        rows = read_history()
        changed = False
        for r in rows:
            if r.get("tool_use_id") == tid and r["status"] == "pending":
                r["status"] = "approved"
                changed = True
        if changed:
            write_history(rows)


def main(which: str, stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout) -> int:
    try:
        event = json.load(stdin)
        if which == "pre":
            out = pre(event)
            if out:
                stdout.write(json.dumps(out))
        else:
            post(event)
        return 0
    except Exception as exc:  # never fail open on a write we could not classify
        if which == "pre":
            stdout.write(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "ask",
                "permissionDecisionReason": f"flowguard could not check this call ({type(exc).__name__}: {exc})"}}))
        return 0
