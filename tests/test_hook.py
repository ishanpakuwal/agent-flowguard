import io
import json
import shutil
from pathlib import Path

import pytest

from flowguard import hook

EX = Path(__file__).parent.parent / "examples"


@pytest.fixture
def fg_home(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWGUARD_HOME", str(tmp_path))
    monkeypatch.setenv("FLOWGUARD_LOOKUP", "0")
    shutil.copy(EX / "registry.json", tmp_path / "registry.json")
    return tmp_path


def call(which, event):
    out = io.StringIO()
    assert hook.main(which, io.StringIO(json.dumps(event)), out) == 0
    return json.loads(out.getvalue()) if out.getvalue() else None


def ev(tid, tool, **inp):
    return {"session_id": "s1", "tool_use_id": tid, "tool_name": tool, "tool_input": inp}


def test_hook_asks_on_leak_and_stays_silent_otherwise(fg_home):
    assert call("pre", ev("t1", "mcp__github__get_file_contents", owner="acme", repo="payments-core")) is None
    assert call("pre", ev("t2", "mcp__github__create_pull_request", owner="acme", repo="payments-core")) is None
    out = call("pre", ev("t3", "mcp__github__create_pull_request", owner="acme", repo="docs"))
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert "acme/payments-core" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_deny_mode(fg_home, monkeypatch):
    monkeypatch.setenv("FLOWGUARD_MODE", "deny")
    call("pre", ev("t1", "Bash", command="gh repo clone acme/payments-core"))
    out = call("pre", ev("t2", "Bash", command="gh gist create notes.md"))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_sessions_are_separate(fg_home):
    call("pre", ev("t1", "mcp__github__get_file_contents", owner="acme", repo="payments-core"))
    other = ev("t2", "mcp__github__create_pull_request", owner="acme", repo="docs")
    other["session_id"] = "s2"
    assert call("pre", other) is None


def test_approvals_are_recorded_and_learned(fg_home):
    for i in range(2):
        call("pre", ev(f"r{i}", "mcp__github__get_file_contents", owner="acme", repo="payments-core"))
        call("pre", ev(f"w{i}", "mcp__github__create_pull_request", owner="acme", repo="docs", title=f"v{i}"))
        call("post", ev(f"w{i}", "mcp__github__create_pull_request", owner="acme", repo="docs"))
    rows = hook.read_history()
    assert [r["status"] for r in rows] == ["approved", "approved"]
    from flowguard.cli import main
    assert main(["learn", "--install"]) == 0
    assert hook.load_rules()[0].target == "acme/docs"
    # With the learned rule installed the next changelog PR no longer prompts.
    assert call("pre", ev("w9", "mcp__github__create_pull_request", owner="acme", repo="docs", title="v9")) is None


def test_bad_input_asks_rather_than_failing_open(fg_home):
    out = io.StringIO()
    hook.main("pre", io.StringIO("not json"), out)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "ask"
