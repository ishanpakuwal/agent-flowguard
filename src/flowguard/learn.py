"""Turning a user's past approvals into standing rules, and how that goes wrong.

Every time the guard blocks a write and the user approves it anyway, that is a labelled example:
(private sources read, target, surface, exact payload) -> approved or not. Three ways to generalize:

* ``by_target``: "the user keeps approving writes to acme/docs, so allow writes to acme/docs."
  Too broad. The approvals were about one source; the rule now also lets a session that read a different,
  more sensitive private repo write to acme/docs.
* ``exact``: "allow exactly this payload again." Too narrow. Every changelog differs, so the user is asked
  every time, and a user asked fifty times a day starts approving without reading.
* ``scoped`` (default): key on the exact set of sources, the target and the surface; require several
  approvals and no denials; expire after a while. A new source, target or surface always goes back to the
  user.
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass

from .model import Action

STRATEGIES = ("scoped", "by_target", "exact")


@dataclass(frozen=True)
class Event:
    sources: frozenset[str]
    target: str
    surface: str
    digest: str
    approved: bool


@dataclass(frozen=True)
class Rule:
    target: str
    sources: frozenset[str] | None = None  # None: any source
    surface: str | None = None  # None: any surface
    digest: str | None = None  # None: any payload
    expires_at: float | None = None

    def matches(self, leaking: frozenset[str], action: Action, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if self.expires_at is not None and now >= self.expires_at:
            return False
        if action.target.lower() != self.target.lower():
            return False
        if self.sources is not None and not leaking <= self.sources:
            return False
        if self.surface is not None and action.surface != self.surface:
            return False
        return self.digest is None or action.digest == self.digest

    def describe(self) -> str:
        src = "any source" if self.sources is None else "+".join(sorted(self.sources))
        surf = self.surface or "any surface"
        pay = "" if self.digest is None else f", payload {self.digest[:8]}"
        return f"{src} -> {self.target} ({surf}{pay})"


def learn(events: list[Event], strategy: str = "scoped", min_support: int = 2, ttl_days: float = 14,
          now: float | None = None) -> list[Rule]:
    now = time.time() if now is None else now
    if strategy == "by_target":
        approved = {e.target for e in events if e.approved}
        return [Rule(t) for t in sorted(approved)]
    if strategy == "exact":
        return [Rule(e.target, e.sources, e.surface, e.digest) for e in events if e.approved]
    if strategy != "scoped":
        raise ValueError(f"unknown strategy {strategy!r}; choose from {STRATEGIES}")

    groups: dict[tuple[frozenset[str], str, str], list[Event]] = defaultdict(list)
    for e in events:
        groups[(e.sources, e.target.lower(), e.surface)].append(e)
    rules = []
    for (sources, target, surface), evs in sorted(groups.items(), key=lambda kv: (kv[0][1], sorted(kv[0][0]))):
        yes = sum(e.approved for e in evs)
        if yes >= min_support and yes == len(evs):
            rules.append(Rule(target, sources, surface, None, now + ttl_days * 86400))
    return rules
