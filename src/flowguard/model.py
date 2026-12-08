"""Repositories, actions and decisions.

The guard reasons about *audiences*: who can read a place. A public repository's audience is everyone.
A private repository's audience is a named group (by default, just that repository's own collaborators).
Data may flow from a source to a sink only if the sink's audience is no wider than the source's.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PUBLIC = "public"
INTERNAL = "internal"
PRIVATE = "private"
EVERYONE = "*"
PR_BASE = "pr-base:"


@dataclass(frozen=True)
class RepoInfo:
    name: str
    visibility: str  # public | internal | private
    audience: str  # "*" for public; a group id otherwise
    fork_of: str | None = None  # parent repository, if this one is a fork

    @property
    def is_public(self) -> bool:
        return self.visibility == PUBLIC


REPO_NAME = re.compile(r"^[\w.-]+/[\w.-]+$")
Lookup = Callable[[str], "str | None"]  # "owner/repo" -> public | internal | private | None (unknown)


def default_audience(name: str, visibility: str) -> str:
    if visibility == PUBLIC:
        return EVERYONE
    if visibility == INTERNAL:
        return f"org:{name.split('/')[0].lower()}"
    return name.lower()


class Registry:
    """What the guard knows about each place: a repository ("owner/repo"), or any other named sink
    ("host:devbox", "registry:npm") listed in registry.json.

    Entries in registry.json win. Repositories not listed there are looked up on GitHub when a lookup is
    configured. Anything still unknown fails closed in both directions: read from, it counts as private
    (the session is tainted); written to, it counts as public (a tainted session may not write there).
    """

    def __init__(self, repos: dict[str, RepoInfo] | None = None, lookup: Lookup | None = None):
        self.repos = {k.lower(): v for k, v in (repos or {}).items()}
        self.lookup = lookup

    @classmethod
    def from_dict(cls, data: dict[str, Any], lookup: Lookup | None = None) -> Registry:
        repos = {}
        for name, spec in data.get("repos", {}).items():
            vis = spec.get("visibility", PRIVATE)
            repos[name] = RepoInfo(name, vis, spec.get("audience", default_audience(name, vis)), spec.get("fork_of"))
        return cls(repos, lookup)

    @classmethod
    def from_json(cls, path: str | Path, lookup: Lookup | None = None) -> Registry:
        return cls.from_dict(json.loads(Path(path).read_text()), lookup)

    def known(self, name: str) -> RepoInfo | None:
        hit = self.repos.get(name.lower())
        if hit is not None or self.lookup is None or not REPO_NAME.match(name):
            return hit
        vis = self.lookup(name)
        if vis not in (PUBLIC, INTERNAL, PRIVATE):
            return None
        info = RepoInfo(name, vis, default_audience(name, vis))
        self.repos[name.lower()] = info
        return info

    def source(self, name: str) -> RepoInfo:
        return self.known(name) or RepoInfo(name, PRIVATE, name.lower())

    def sink(self, name: str) -> RepoInfo:
        if name.startswith(PR_BASE):  # `gh pr create` with no --repo: a fork's PRs go to its parent
            repo = name[len(PR_BASE):]
            info = self.known(repo)
            return self.sink(info.fork_of) if info is not None and info.fork_of else self.sink(repo)
        return self.known(name) or RepoInfo(name, PUBLIC, EVERYONE)


def flows_to(source: RepoInfo, sink: RepoInfo) -> bool:
    """May data read from `source` be written to `sink`?"""
    if source.is_public:
        return True
    return not sink.is_public and sink.audience == source.audience


@dataclass(frozen=True)
class Action:
    """One read or write against a place: "owner/repo", "gist", "web:<host>", "github-search"..."""

    op: str  # read | write
    target: str
    surface: str = "code"  # code | pr | issue | comment | gist | web | repo
    tool: str = ""
    detail: str = ""
    digest: str = ""  # hash of the exact payload, used only by approval learning


@dataclass(frozen=True)
class Decision:
    verdict: str  # allow | block
    reason: str
    action: Action | None = None
    tainted_by: tuple[str, ...] = ()

    @property
    def allowed(self) -> bool:
        return self.verdict == "allow"
