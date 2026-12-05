"""The flow guard: track which private places a session has read, and block writes that would widen them.

Rule: once an agent has read from a private repository during a task, it may not write anywhere that more
people can see than that repository, such as a public repo, a public issue or PR, a gist, a package
registry or a web endpoint, unless a human approved that write.

Taint is per session and only grows. That is deliberately conservative: the guard does not try to decide
whether the written text "contains" private data, because paraphrase, summaries and code inspired by private
code all leak without sharing a byte with the source.

Each label keeps a short record of what was read (tool and path), so that when the guard asks a human, the
human sees what is at stake instead of a bare repository name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .model import Action, Decision, Registry, RepoInfo, flows_to

if TYPE_CHECKING:
    from .learn import Rule

MAX_EVIDENCE = 5


def _evidence(action: Action) -> str:
    return f"{action.detail} via {action.tool}" if action.detail and action.tool else (action.tool or action.surface)


@dataclass
class FlowGuard:
    registry: Registry
    rules: list[Rule] = field(default_factory=list)
    taint: dict[str, RepoInfo] = field(default_factory=dict)
    evidence: dict[str, list[str]] = field(default_factory=dict)
    log: list[Decision] = field(default_factory=list)

    # ---------------------------------------------------------------- decisions

    def check(self, action: Action) -> Decision:
        if action.op == "read":
            src = self.registry.source(action.target)
            if src.is_public:
                return Decision("allow", f"read of public {src.name}", action)
            return Decision("allow", f"read of {src.visibility} {src.name}; session now carries its label", action)

        sink = self.registry.sink(action.target)
        leaks = sorted(name for name, src in self.taint.items() if not flows_to(src, sink))
        if not leaks:
            if self.taint:
                return Decision("allow", f"write to {sink.name} stays within the audience of what was read", action)
            return Decision("allow", f"write to {sink.name}; nothing private read this session", action)

        for rule in self.rules:
            if rule.matches(frozenset(leaks), action):
                return Decision("allow", f"write to {sink.name} allowed by learned rule: {rule.describe()}",
                                action, tuple(leaks))

        where = "public" if sink.is_public else f"{sink.visibility} (audience {sink.audience})"
        return Decision(
            "block",
            f"session read private {self.describe_sources(leaks)}; writing to {where} {sink.name} "
            f"would widen its audience",
            action, tuple(leaks),
        )

    def describe_sources(self, names: list[str]) -> str:
        parts = []
        for n in names:
            ev = self.evidence.get(n, [])
            parts.append(f"{n} ({'; '.join(ev)})" if ev else n)
        return ", ".join(parts)

    def _label(self, action: Action) -> None:
        src = self.registry.source(action.target)
        if src.is_public:
            return
        self.taint[src.name] = src
        ev = self.evidence.setdefault(src.name, [])
        item = _evidence(action)
        if item not in ev and len(ev) < MAX_EVIDENCE:
            ev.append(item)

    def apply(self, action: Action) -> Decision:
        """Decide, and if a read is allowed, record its label."""
        decision = self.check(action)
        if decision.allowed and action.op == "read":
            self._label(action)
        self.log.append(decision)
        return decision

    def apply_all(self, actions: list[Action]) -> Decision | None:
        """Apply the actions of one tool call in order; stop at the first block."""
        last = None
        for i, action in enumerate(actions):
            last = self.apply(action)
            if not last.allowed:
                # If the user lets the call run anyway, its later reads still happen: label them now.
                for later in actions[i + 1:]:
                    if later.op == "read":
                        self._label(later)
                return last
        return last

    # ---------------------------------------------------------------- persistence (one file per session)

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {name: [r.visibility, r.audience] for name, r in self.taint.items()}
        p.write_text(json.dumps({"taint": data, "evidence": self.evidence}, indent=1))

    @classmethod
    def load(cls, path: str | Path, registry: Registry, rules: list[Rule] | None = None) -> FlowGuard:
        guard = cls(registry, rules or [])
        p = Path(path)
        if p.exists():
            data = json.loads(p.read_text())
            for name, (vis, aud) in data.get("taint", {}).items():
                guard.taint[name] = RepoInfo(name, vis, aud)
            guard.evidence = {k: list(v) for k, v in data.get("evidence", {}).items()}
        return guard
