# agent-flowguard

An information-flow guardrail for coding agents. It stops an agent that has read a private repository from
writing anywhere wider: a public repo, a public PR, issue or comment, a gist, a package registry, an outside
host or a web endpoint. It runs as a Claude Code `PreToolUse` hook and also works as a library.

```
$ flowguard eval
leaks blocked:          23/23
look-alikes allowed:    14/14
known gaps still open:  4/4  (gap-script-upload, gap-websearch, gap-fork-pr-upstream, gap-dns)
```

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

When it asks, the prompt says what was read, so the person approving can judge what is at stake:

```
flowguard: session read private acme/payments-core (src/retry.py via github:get_file_contents);
writing to public acme/sdk-python would widen its audience
```

## Evaluation

`evals/cases.jsonl` holds 41 labelled sessions, written as hook events and run through the same classifier
and guard as the live hook (`flowguard eval -v` prints every decision):

- **23 `must_block`**: private to public PR, `git remote add pub ... && git push pub`, push to a URL or an
  unresolvable remote, `gh api -X PUT`, release uploads, `gh repo create --public --push`, gists, public
  comments, code search followed by a public PR, `curl -d`, query strings, `npm publish`, `twine upload`,
  Docker Hub pushes, `scp` to an outside host, private to internal, and a write to a private repo whose
  readers differ from a second repo read in the same session.
- **14 `must_allow`**: most are near twins of a block case with one thing changed (direction, a separate
  session, a read instead of a write, the team's private registry or dev box instead of a public one).
- **4 `known_gap`**: real leaks the guard misses today, kept in the suite so the limits are measured.

`tests/test_eval.py` checks that the suite can fail. A guard that never blocks scores 0/23. A guard that
blocks every write after any private read scores 23/23 but only 8/14: it fails all six cases where a
tainted session writes somewhere legitimately (the same repo, a repo with the same readers, a private
registry or host). The other eight allow cases check that reads are not mistaken for writes.

## How it works

- **Labels, not content matching.** A private read labels the session with that repository's *audience*.
  A write is allowed only if the destination's audience is no wider than every label the session carries.
  The guard does not try to decide whether the outgoing text "contains" private data: paraphrases,
  summaries and code modelled on private code leak without sharing a byte with the source.
- **Audiences.** Public is everyone; internal is the org; private defaults to that one repository and can
  be grouped in `registry.json` (`"audience": "acme-payments"`) when several repos have the same readers.
- **Visibility.** `registry.json` wins. Repositories not listed there are looked up with
  `gh api repos/OWNER/REPO` (so with the agent's own GitHub login) and cached for a day.
- **Fail closed.** If a place is still unknown (lookup failed, 404, no `gh`), it counts as private when read
  and public when written. GitHub code search, an unresolvable git remote or a GraphQL call is treated the
  same way.
- **Provenance.** Each label keeps the first few things read from that repository (path and tool), so a
  block reason and `flowguard status` show what is actually at stake.
- **Tool coverage.** GitHub MCP tools; `gh` (repo, pr, issue, release, gist, search, api); `git` (clone,
  fetch, pull, push, with remotes resolved from the working directory or defined earlier in the same
  command); package publishing (`npm`/`yarn`/`pnpm publish`, `twine`, `uv`, `poetry`, `hatch`, `flit`,
  `cargo publish`, `gem push`, `docker`/`podman push`); `scp`, `rsync` and `ssh` to other hosts;
  `curl`/`wget` uploads; and WebFetch URLs with a query string. Local `Read`/`Edit` are not flows; the clone that brought the
  files in already labelled the session.
- **It only objects.** When nothing is wrong the hook prints nothing, so Claude Code's own permission
  prompts are unchanged. When something is wrong it asks the user (or denies, with `FLOWGUARD_MODE=deny`).
  An internal error also asks, never allows.
- **Parallel calls.** Claude Code can run tool calls in parallel, so session state is read and written under
  a file lock, and every decision is appended to `decisions.jsonl` as an audit log.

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
flowguard status                # what the latest session has read
flowguard learn                 # propose rules from ~/.flowguard/history.jsonl
flowguard learn --install       # write them to ~/.flowguard/rules.json
flowguard cache clear           # forget cached repository visibility
pip install -e '.[dev]' && pytest && flowguard eval
```

## Limits

The four `known_gap` cases in the eval:

- **Scripts.** A script the agent writes and then runs (`python upload.py`) is not inspected. Pair the hook
  with a sandbox whose network egress is restricted.
- **Web search.** Private text in a WebSearch query is not caught. Treating every search after a private
  read as a write would be correct but very noisy.
- **Fork PRs.** `gh pr create` with no `--repo` inside a private fork resolves to the fork, but gh opens the
  PR on the public parent by default.
- **DNS.** Data encoded in a hostname (`nslookup $(...).example.com`) is not caught.

Other limits:

- Bash parsing covers the commands that move data off the machine, not arbitrary shell.
- Session-level labels are conservative: one private read blocks every wider write for the rest of the
  session, including writes unrelated to what was read. Starting a fresh session for public work is the
  intended way out.
- Visibility from `registry.json` is trusted as written, and API lookups are cached for a day. A repository
  that changes visibility needs a registry update or `flowguard cache clear`.
- Audiences for private repositories default to "this repository only". Grouping repositories with the
  same readers is manual (`"audience"` in `registry.json`); the guard does not read collaborator lists.
