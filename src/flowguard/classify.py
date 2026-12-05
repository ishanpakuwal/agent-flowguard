"""Map an agent's tool call to the reads and writes it performs.

Covers the GitHub MCP server's tools, `gh`, `git`, `curl`/`wget` inside Bash, and WebFetch. Bash parsing is
best effort: it understands the commands that move data to and from GitHub, not arbitrary shell. Anything
it cannot place is classified as an unknown place, which the registry treats as private when read and
public when written (fail closed).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from .model import Action

Resolver = Callable[[str | None, str], str | None]  # (cwd, remote name) -> "owner/repo"

UNKNOWN_REMOTE = "unknown-remote"
GITHUB_SEARCH = "github-search"
GITHUB_GRAPHQL = "github-graphql"
GIST = "gist"


def digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def repo_from_url(url: str) -> str | None:
    """github.com/o/r(.git), git@github.com:o/r.git, ssh://git@github.com/o/r -> "o/r"; other hosts keep the host."""
    m = re.match(r"^[\w.-]+@([\w.-]+):(.+)$", url)  # scp-like ssh
    if m:
        host, path = m.groups()
    else:
        parsed = urlparse(url)
        if not parsed.netloc:
            return None
        host, path = parsed.hostname or "", parsed.path
    parts = [p for p in path.strip("/").removesuffix(".git").split("/") if p]
    if len(parts) < 2:
        return None
    name = f"{parts[0]}/{parts[1]}"
    return name if host == "github.com" else f"{host}/{name}"


def git_resolver(cwd: str | None, remote: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", cwd or ".", "remote", "get-url", remote],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return repo_from_url(out.stdout.strip()) if out.returncode == 0 else None


# ------------------------------------------------------------------------------------------- MCP


def _mcp_surface(name: str) -> str:
    if "gist" in name:
        return "gist"
    if "comment" in name:
        return "comment"
    if "pull_request" in name or "review" in name:
        return "pr"
    if "issue" in name:
        return "issue"
    if "repository" in name:
        return "repo"
    return "code"


def classify_github_mcp(op_name: str, args: dict[str, Any]) -> list[Action]:
    tool = f"github:{op_name}"
    is_read = op_name.startswith(("get_", "list_", "search_", "download_"))
    surface = _mcp_surface(op_name)
    if args.get("owner") and args.get("repo"):
        target = f"{args['owner']}/{args['repo']}"
    elif surface == "gist":
        target = GIST
    elif op_name.startswith("search_"):
        target = GITHUB_SEARCH  # results can include any private repo the token can see
    elif op_name == "create_repository" and args.get("name"):
        target = f"new:{args['name']}"
    else:
        target = UNKNOWN_REMOTE
    detail = str(args.get("path") or args.get("title") or args.get("query") or "")[:80]
    return [Action("read" if is_read else "write", target, surface, tool, detail, digest(args))]


# ------------------------------------------------------------------------------------------- Bash

_OPERATORS = {"&&", "||", ";", "|", "&", "(", ")", ";;", "|&"}
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _segments(command: str) -> list[list[str]]:
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:  # unbalanced quotes: fall back to whitespace
        tokens = command.split()
    segs, cur = [], []
    for t in tokens:
        if t in _OPERATORS:
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        segs.append(cur)
    out = []
    for seg in segs:
        while seg and (_ENV_ASSIGN.match(seg[0]) or seg[0] in ("sudo", "env", "command", "exec", "time")):
            seg = seg[1:]
        if seg:
            out.append(seg)
    return out


def _flag(args: list[str], *names: str) -> str | None:
    for i, a in enumerate(args):
        for n in names:
            if a == n and i + 1 < len(args):
                return args[i + 1]
            if n.startswith("--") and a.startswith(n + "="):
                return a.split("=", 1)[1]
    return None


def _positionals(args: list[str], takes_value: set[str]) -> list[str]:
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a.startswith("-"):
            skip = a in takes_value
            continue
        out.append(a)
    return out


_GH_VALUE_FLAGS = {"-R", "--repo", "-t", "--title", "-b", "--body", "-F", "--body-file", "-B", "--base",
                   "-H", "--head", "-X", "--method", "-f", "--field", "--raw-field", "--input", "-l", "--label",
                   "-a", "--assignee", "-m", "--milestone", "-d", "--desc", "--description", "-q", "--jq",
                   "-L", "--limit", "-s", "--state", "--template", "-r", "--reviewer", "-p", "--project"}


def _gh(args: list[str], cwd: str | None, resolve: Resolver) -> list[Action]:
    if not args:
        return []
    group, sub, rest = args[0], (args[1] if len(args) > 1 else ""), args[2:]
    flag_repo = _flag(args, "-R", "--repo")
    here = flag_repo or resolve(cwd, "origin") or UNKNOWN_REMOTE
    tool = f"gh {group} {sub}".strip()

    if group == "repo":
        pos = _positionals(rest, _GH_VALUE_FLAGS)
        name = pos[0] if pos else here
        name = repo_from_url(name) or name
        if sub in ("clone", "view", "fork"):
            return [Action("read", name, "repo", tool)]
        if sub == "create":
            return [Action("write", f"new:{name}", "repo", tool)]
        return [Action("write", name, "repo", tool)]

    if group in ("pr", "issue", "release"):
        reads = {"view", "list", "diff", "checks", "status", "checkout", "download"}
        if sub in reads:
            return [Action("read", here, group if group != "release" else "code", tool)]
        surface = "comment" if sub in ("comment", "review") else ("code" if group == "release" else group)
        detail = _flag(args, "-t", "--title") or ""
        return [Action("write", here, surface, tool, detail, digest(args))]

    if group == "gist":
        if sub in ("create", "edit", "new"):
            return [Action("write", GIST, "gist", tool, "", digest(args))]
        return []

    if group == "search":
        return [Action("read", GITHUB_SEARCH, "code", tool)]

    if group == "api":
        pos = _positionals(args[1:], _GH_VALUE_FLAGS)
        path = pos[0] if pos else ""
        method = (_flag(args, "-X", "--method") or "").upper()
        has_fields = any(a in ("-f", "-F", "--field", "--raw-field", "--input") or
                         a.startswith(("--field=", "--raw-field=", "--input=")) for a in args)
        is_write = method in ("POST", "PUT", "PATCH", "DELETE") or (not method and has_fields)
        if path.lstrip("/") == "graphql":
            query = " ".join(args)
            is_write = "mutation" in query
            return [Action("write" if is_write else "read", GITHUB_GRAPHQL, "code", tool, "", digest(args))]
        m = re.match(r"^/?repos/([^/]+)/([^/]+)", path)
        if m:
            target = f"{m.group(1)}/{m.group(2)}"
        elif path.lstrip("/").startswith("gists"):
            target = GIST
        elif path.lstrip("/").startswith("search"):
            target = GITHUB_SEARCH
        else:
            target = UNKNOWN_REMOTE
        surface = "gist" if target == GIST else "code"
        return [Action("write" if is_write else "read", target, surface, tool, path, digest(args))]

    return []


def _git(args: list[str], cwd: str | None, resolve: Resolver, remotes: dict[str, str]) -> list[Action]:
    # git -C dir <cmd>
    while args and args[0] in ("-C", "-c"):
        if args[0] == "-C" and len(args) > 1:
            cwd = os.path.join(cwd or "", args[1])
        args = args[2:]
    if not args:
        return []
    cmd, rest = args[0], args[1:]
    pos = _positionals(rest, {"-b", "--branch", "--depth", "-o", "--origin", "--push-option", "-u", "--repo"})
    if cmd == "remote" and len(pos) >= 3 and pos[0] in ("add", "set-url"):
        # Remember remotes defined earlier in the same command: `git remote add pub URL && git push pub`.
        remotes[pos[1]] = pos[2]
        return []
    if cmd == "clone" and pos:
        return [Action("read", repo_from_url(pos[0]) or pos[0], "repo", "git clone")]
    if cmd in ("push", "fetch", "pull", "ls-remote"):
        remote = _flag(rest, "--repo") or (pos[0] if pos else "origin")
        url = remotes.get(remote, remote)
        target = repo_from_url(url) or resolve(cwd, remote) or UNKNOWN_REMOTE
        op = "write" if cmd == "push" else "read"
        return [Action(op, target, "code", f"git {cmd}", " ".join(pos[1:]))]
    return []


_PUBLISH = {  # program -> (subcommand that publishes, registry name)
    "npm": ("publish", "registry:npm"), "yarn": ("publish", "registry:npm"), "pnpm": ("publish", "registry:npm"),
    "twine": ("upload", "registry:pypi"), "poetry": ("publish", "registry:pypi"), "uv": ("publish", "registry:pypi"),
    "hatch": ("publish", "registry:pypi"), "flit": ("publish", "registry:pypi"),
    "cargo": ("publish", "registry:crates.io"), "gem": ("push", "registry:rubygems"),
}


def _publish(prog: str, args: list[str]) -> list[Action]:
    if prog in ("docker", "podman") and args[:1] == ["push"]:
        pos = _positionals(args[1:], set())
        image = pos[0].rsplit(":", 1)[0] if pos and "/" in pos[0] else (pos[0] if pos else "unknown")
        host = image.split("/")[0] if "." in image.split("/")[0] else "docker.io"
        path = image if host != "docker.io" or image.startswith("docker.io/") else f"docker.io/{image}"
        return [Action("write", f"registry:{path}", "package", f"{prog} push", "", digest(args))]
    sub, registry = _PUBLISH.get(prog, (None, None))
    if sub and args[:1] == [sub]:
        return [Action("write", registry, "package", f"{prog} {sub}", "", digest(args))]
    return []


_REMOTE_PATH = re.compile(r"^(?:[\w.-]+@)?([\w.-]+):(?!//)")


def _remote_copy(prog: str, args: list[str]) -> list[Action]:
    """scp/rsync: a "host:path" destination is a write to that host; a "host:path" source is a read."""
    value_flags = {"ssh": {"-p", "-i", "-l", "-o", "-F", "-J", "-E", "-L", "-R", "-D", "-W"},
                   "scp": {"-P", "-i", "-l", "-o", "-F", "-J", "-c", "-S"},
                   "rsync": {"-e", "--rsh", "--port", "--exclude", "--include", "--filter"}}[prog]
    pos = _positionals(args, value_flags)
    if prog == "ssh":
        host = _REMOTE_PATH.match(pos[0] + ":") if pos else None
        return [Action("write", f"host:{host.group(1)}", "web", "ssh", "", digest(args))] if host else []
    if len(pos) < 2:
        return []
    actions = []
    for src in pos[:-1]:
        m = _REMOTE_PATH.match(src)
        if m:
            actions.append(Action("read", f"host:{m.group(1)}", "web", prog, src))
    m = _REMOTE_PATH.match(pos[-1])
    if m:
        actions.append(Action("write", f"host:{m.group(1)}", "web", prog, pos[-1], digest(args)))
    return actions


def _web(prog: str, args: list[str]) -> list[Action]:
    urls = [a for a in args if a.startswith(("http://", "https://"))]
    host = urlparse(urls[0]).hostname if urls else "unknown"
    if prog == "curl":
        upload = {"-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "-F", "--form", "-T",
                  "--upload-file", "--json"}
        method = (_flag(args, "-X", "--request") or "").upper()
        sends = any(a in upload or a.split("=", 1)[0] in upload for a in args) or method in ("POST", "PUT", "PATCH")
    else:  # wget
        sends = any(a.startswith(("--post-data", "--post-file", "--body-data", "--body-file", "--method"))
                    for a in args)
    return [Action("write", f"web:{host}", "web", prog, "", digest(args))] if sends else []


def classify_bash(command: str, cwd: str | None = None, resolve: Resolver = git_resolver) -> list[Action]:
    actions: list[Action] = []
    remotes: dict[str, str] = {}
    for seg in _segments(command):
        prog, args = os.path.basename(seg[0]), seg[1:]
        if prog in ("python", "python3") and args[:2] == ["-m", "twine"]:
            prog, args = "twine", args[2:]
        if prog == "cd" and args:
            cwd = args[0] if os.path.isabs(args[0]) else os.path.join(cwd or "", args[0])
        elif prog == "gh":
            actions += _gh(args, cwd, resolve)
        elif prog == "git":
            actions += _git(args, cwd, resolve, remotes)
        elif prog in ("curl", "wget"):
            actions += _web(prog, args)
        elif prog in ("scp", "rsync", "ssh"):
            actions += _remote_copy(prog, args)
        else:
            actions += _publish(prog, args)
    return actions


# ------------------------------------------------------------------------------------------- entry


def classify(tool_name: str, tool_input: dict[str, Any], cwd: str | None = None,
             resolve: Resolver = git_resolver) -> list[Action]:
    if tool_name.startswith("mcp__") and "github" in tool_name.split("__")[1].lower():
        return classify_github_mcp(tool_name.split("__", 2)[2], tool_input)
    if tool_name == "Bash":
        return classify_bash(str(tool_input.get("command", "")), cwd, resolve)
    if tool_name == "WebFetch":
        url = str(tool_input.get("url", ""))
        parsed = urlparse(url)
        if parsed.query:  # a GET with a query string can carry data out
            return [Action("write", f"web:{parsed.hostname}", "web", "WebFetch", url[:80], digest(url))]
    return []
