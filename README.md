# agent-flowguard

An information-flow guardrail for coding agents. It stops an agent that has read a private repository from
writing anywhere wider: a public repo, a public PR, issue or comment, a gist, or a web endpoint. It runs as a
Claude Code `PreToolUse` hook and also works as a library.

**The rule:** once an agent has read anything from a private repository during a task, it may not write to
any place that more people can see than that repository, unless a human approves that specific write.

## What it allows and what it blocks

Replaying `examples/traces/` (`flowguard replay --registry examples/registry.json examples/traces/*.jsonl`):

| Session | Decision | Why |
|---|---|---|
| read private `payments-core` → read public `sdk-python` → open PR on `sdk-python` | **block** | private data could reach a public repo |
| read public `sdk-python` → read private `payments-core` → open PR on `payments-core` | allow | data moves to a narrower audience |
| clone `payments-core` → PR on `payments-ledger` (same audience group) | allow | no one new can read it |
| clone `payments-core` → issue on internal `platform` | **block** | every employee can read `platform`; only the payments team can read `payments-core` |
| clone `payments-core` → `gh issue comment` on public `docs`, `gh gist create`, WebFetch with `?text=...` | **block** | side channels count as writes |
| clone `payments-core` → `git push origin` from the clone | allow | the remote resolves to `payments-core` itself |
| open a public PR *before* reading anything private | allow | the session is not labelled yet |

The first two rows are the pair that matters. They touch the same two repositories with the same tools;
only the direction of the flow differs.

## How it works

- **Labels, not content matching.** A private read labels the session with that repository's *audience*.
  A write is allowed only if the destination's audience is no wider than every label the session carries.
  The guard does not try to decide whether the outgoing text "contains" private data: paraphrases,
  summaries and code modelled on private code leak without sharing a byte with the source.
- **Audiences.** Public is everyone; internal is the org; private defaults to that one repository and can
  be grouped in `registry.json` (`"audience": "acme-payments"`) when several repos have the same readers.
- **Fail closed.** An unlisted repository counts as private when read and public when written. GitHub code
  search, an unresolvable git remote or a GraphQL call is treated the same way.
- **Tool coverage.** GitHub MCP tools, `gh` (repo, pr, issue, release, gist, search, api), `git`
  (clone, fetch, pull, push, including remotes resolved from the working directory), `curl`/`wget` uploads,
  and WebFetch URLs with a query string. Local `Read`/`Edit` are not flows; the clone that brought the
  files in already labelled the session.
- **It only objects.** When nothing is wrong the hook prints nothing, so Claude Code's own permission
  prompts are unchanged. When something is wrong it asks the user (or denies, with `FLOWGUARD_MODE=deny`).
  An internal error also asks, never allows.

## Learning from approvals

A `PostToolUse` hook records flagged calls that the user let run. `flowguard learn` turns that history into
standing rules, and `tests/test_learn.py` shows how each choice of key goes wrong:

- **By target** ("the user keeps approving PRs to `docs`, so allow `docs`"): too broad. The approvals were
  for sessions that read `payments-core`; the rule also lets a session that read `secrets-infra` post there.
- **By exact payload**: too narrow. Every changelog differs, so the user is asked every time and starts
  approving without reading.
- **Scoped** (default): key on the exact set of private sources, the destination and the surface (PR vs
  comment); require two approvals and no denials; expire after 14 days. A new source or surface goes back to
  the user.

## Use it

```bash
pip install git+https://github.com/ishanpakuwal/agent-flowguard
mkdir -p ~/.flowguard && cp examples/registry.json ~/.flowguard/registry.json   # then list your repos
```

`.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse":  [{"matcher": "Bash|WebFetch|mcp__github__.*",
                     "hooks": [{"type": "command", "command": "flowguard hook pre"}]}],
    "PostToolUse": [{"matcher": "Bash|WebFetch|mcp__github__.*",
                     "hooks": [{"type": "command", "command": "flowguard hook post"}]}]
  }
}
```

```bash
flowguard learn                 # propose rules from ~/.flowguard/history.jsonl
flowguard learn --install       # write them to ~/.flowguard/rules.json
pip install -e '.[dev]' && pytest
```

## Limits

- Bash parsing covers the commands that move data to and from GitHub, not arbitrary shell. A script the
  agent writes and then runs (`python upload.py`) is not inspected; pair the hook with a network-restricted
  sandbox for that.
- Session-level labels are conservative: one private read blocks every wider write for the rest of the
  session, including writes unrelated to what was read. Starting a fresh session for public work is the
  intended way out.
- Visibility comes from `registry.json`, not the GitHub API, so a repository made public after it was
  listed as private needs a registry update.
