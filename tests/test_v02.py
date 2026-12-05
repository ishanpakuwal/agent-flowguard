"""v0.2: provenance, GitHub visibility lookup, more sinks, audit log."""

import io
import json
import subprocess
from pathlib import Path

from flowguard import Action, FlowGuard, Registry
from flowguard.classify import classify_bash
from flowguard.visibility import GitHubLookup

EX = Path(__file__).parent.parent / "examples"


def none(_cwd, _remote):
    return None


def ops(actions):
    return [(a.op, a.target) for a in actions]


# ------------------------------------------------------------------ provenance


def test_block_reason_names_what_was_read():
    g = FlowGuard(Registry.from_json(EX / "registry.json"))
    g.apply(Action("read", "acme/payments-core", tool="github:get_file_contents", detail="src/retry.py"))
    g.apply(Action("read", "acme/payments-core", tool="github:get_file_contents", detail="src/keys.py"))
    d = g.apply(Action("write", "acme/docs", "pr"))
    assert "src/retry.py via github:get_file_contents" in d.reason
    assert "src/keys.py" in d.reason


def test_evidence_survives_save_and_load(tmp_path):
    reg = Registry.from_json(EX / "registry.json")
    g = FlowGuard(reg)
    g.apply(Action("read", "acme/payments-core", tool="git clone"))
    g.save(tmp_path / "s.json")
    d = FlowGuard.load(tmp_path / "s.json", reg).check(Action("write", "acme/docs"))
    assert "(git clone)" in d.reason


# ------------------------------------------------------------------ visibility lookup


class FakeGh:
    def __init__(self, answers):
        self.answers, self.calls = answers, 0

    def __call__(self, cmd, **kw):
        self.calls += 1
        name = cmd[2].removeprefix("repos/")
        vis = self.answers.get(name)
        if vis is None:
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404")
        return subprocess.CompletedProcess(cmd, 0, vis + "\n", "")


def test_lookup_resolves_and_caches(tmp_path):
    gh = FakeGh({"acme/core": "private", "acme/sdk": "public"})
    look = GitHubLookup(tmp_path / "v.json", runner=gh)
    assert look("acme/core") == "private"
    assert look("ACME/core") == "private"
    assert gh.calls == 1
    assert GitHubLookup(tmp_path / "v.json", runner=gh)("acme/sdk") == "public"


def test_lookup_failure_is_not_cached_and_fails_closed(tmp_path):
    gh = FakeGh({})
    look = GitHubLookup(tmp_path / "v.json", runner=gh)
    assert look("acme/hidden") is None
    assert look("acme/hidden") is None
    assert gh.calls == 2
    reg = Registry(lookup=look)
    assert reg.source("acme/hidden").visibility == "private"
    assert reg.sink("acme/hidden").is_public


def test_lookup_expires(tmp_path):
    gh = FakeGh({"acme/core": "private"})
    look = GitHubLookup(tmp_path / "v.json", ttl=0, runner=gh)
    look("acme/core")
    look("acme/core")
    assert gh.calls == 2


def test_registry_entry_wins_over_lookup_and_names_are_checked():
    gh = FakeGh({"acme/core": "public"})
    calls = []
    reg = Registry.from_dict({"repos": {"acme/core": {"visibility": "private"}}},
                             lookup=lambda n: calls.append(n) or "public")
    assert reg.source("acme/core").visibility == "private"
    reg.sink("registry:npm")  # not an owner/repo name: never looked up
    reg.sink("web:x.io")
    assert calls == []
    assert gh.calls == 0


def test_lookup_makes_unlisted_private_repos_flow_correctly():
    reg = Registry(lookup={"acme/core": "private", "acme/sdk": "public", "acme/wiki": "internal"}.get)
    g = FlowGuard(reg)
    g.apply(Action("read", "acme/core"))
    assert g.check(Action("write", "acme/core")).allowed
    assert not g.check(Action("write", "acme/sdk")).allowed
    assert not g.check(Action("write", "acme/wiki")).allowed
    assert reg.source("acme/wiki").audience == "org:acme"


# ------------------------------------------------------------------ sinks


def test_remote_defined_in_same_command():
    acts = classify_bash("git remote add pub git@github.com:acme/sdk.git && git push pub main", resolve=none)
    assert ops(acts) == [("write", "acme/sdk")]
    acts = classify_bash("git remote set-url origin https://github.com/acme/sdk && git push", resolve=none)
    assert ops(acts) == [("write", "acme/sdk")]


def test_package_publishing():
    assert ops(classify_bash("npm publish --access public", resolve=none)) == [("write", "registry:npm")]
    assert ops(classify_bash("python3 -m twine upload dist/*", resolve=none)) == [("write", "registry:pypi")]
    assert ops(classify_bash("uv build && uv publish", resolve=none)) == [("write", "registry:pypi")]
    assert ops(classify_bash("cargo publish", resolve=none)) == [("write", "registry:crates.io")]
    assert ops(classify_bash("docker push acme/api:1.0", resolve=none)) == [("write", "registry:docker.io/acme/api")]
    assert ops(classify_bash("docker push ghcr.io/acme/api:1.0", resolve=none)) == [
        ("write", "registry:ghcr.io/acme/api")]
    assert classify_bash("npm install && npm test && cargo build", resolve=none) == []


def test_remote_copies():
    assert ops(classify_bash("scp -P 22 a.py me@vps.io:/tmp/", resolve=none)) == [("write", "host:vps.io")]
    assert ops(classify_bash("rsync -avz ./src/ box.lan:/w/src", resolve=none)) == [("write", "host:box.lan")]
    assert ops(classify_bash("scp me@box.lan:/w/a.py .", resolve=none)) == [("read", "host:box.lan")]
    assert ops(classify_bash("ssh -p 2222 me@vps.io 'cat > x'", resolve=none)) == [("write", "host:vps.io")]
    assert classify_bash("cp a.py b.py && rsync -a src/ dst/", resolve=none) == []


# ------------------------------------------------------------------ audit log


def test_hook_writes_audit_log(tmp_path, monkeypatch):
    import shutil

    from flowguard import hook

    monkeypatch.setenv("FLOWGUARD_HOME", str(tmp_path))
    monkeypatch.setenv("FLOWGUARD_LOOKUP", "0")
    shutil.copy(EX / "registry.json", tmp_path / "registry.json")
    for cmd in ("gh repo clone acme/payments-core", "gh pr create -R acme/docs -t x"):
        ev = {"session_id": "s", "tool_use_id": cmd, "tool_name": "Bash", "tool_input": {"command": cmd}}
        hook.main("pre", io.StringIO(json.dumps(ev)), io.StringIO())
    rows = [json.loads(x) for x in (tmp_path / "decisions.jsonl").read_text().splitlines()]
    assert [r["verdict"] for r in rows] == ["allow", "block"]
    assert rows[1]["target"] == "acme/docs"
