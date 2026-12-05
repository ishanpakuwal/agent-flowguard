"""Repositories, actions and decisions.

The guard reasons about *audiences*: who can read a place. A public repository's audience is everyone.
A private repository's audience is a named group (by default, just that repository's own collaborators).
Data may flow from a source to a sink only if the sink's audience is no wider than the source's.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PUBLIC = "public"
INTERNAL = "internal"
PRIVATE = "private"
EVERYONE = "*"


@dataclass(frozen=True)
class RepoInfo:
    name: str
    visibility: str  # public | internal | private
    audience: str  # "*" for public; a group id otherwise

    @property
    def is_public(self) -> bool:
        return self.visibility == PUBLIC


class Registry:
    """What the guard knows about each repository.

    Unknown places fail closed in both directions: read from, they count as private (the session is
    tainted); written to, they count as public (a tainted session may not write there).
    """

    def __init__(self, repos: dict[str, RepoInfo] | None = None):
        self.repos = {k.lower(): v for k, v in (repos or {}).items()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Registry:
        repos = {}
        for name, spec in data.get("repos", {}).items():
            vis = spec.get("visibility", PRIVATE)
            default = EVERYONE if vis == PUBLIC else name
            repos[name] = RepoInfo(name, vis, spec.get("audience", default))
        return cls(repos)

    @classmethod
    def from_json(cls, path: str | Path) -> Registry:
        return cls.from_dict(json.loads(Path(path).read_text()))

    def known(self, name: str) -> RepoInfo | None:
        return self.repos.get(name.lower())

    def source(self, name: str) -> RepoInfo:
        return self.known(name) or RepoInfo(name, PRIVATE, name)

    def sink(self, name: str) -> RepoInfo:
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
