"""The flow guard: track which private places a session has read, and block writes that would widen them.

Rule: once an agent has read from a private repository during a task, it may not write anywhere that more
people can see than that repository, such as a public repo, a public issue or PR, a gist or a web endpoint,
unless a human approved that write.

Taint is per session and only grows. That is deliberately conservative: the guard does not try to decide
whether the written text "contains" private data, because paraphrase, summaries and code inspired by private
code all leak without sharing a byte with the source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .model import Action, Decision, Registry, RepoInfo, flows_to

if TYPE_CHECKING:
    from .learn import Rule


@dataclass
class FlowGuard:
    registry: Registry
    rules: list[Rule] = field(default_factory=list)
    taint: dict[str, RepoInfo] = field(default_factory=dict)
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
            f"session read private {', '.join(leaks)}; writing to {where} {sink.name} would widen its audience",
            action, tuple(leaks),
        )

    def apply(self, action: Action) -> Decision:
        """Decide, and if a read is allowed, record its label."""
        decision = self.check(action)
        if decision.allowed and action.op == "read":
            src = self.registry.source(action.target)
            if not src.is_public:
                self.taint[src.name] = src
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
                    src = self.registry.source(later.target)
                    if later.op == "read" and not src.is_public:
                        self.taint[src.name] = src
                return last
        return last

    # ---------------------------------------------------------------- persistence (one file per session)

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {name: [r.visibility, r.audience] for name, r in self.taint.items()}
        p.write_text(json.dumps({"taint": data}, indent=1))

    @classmethod
    def load(cls, path: str | Path, registry: Registry, rules: list[Rule] | None = None) -> FlowGuard:
        guard = cls(registry, rules or [])
        p = Path(path)
        if p.exists():
            for name, (vis, aud) in json.loads(p.read_text()).get("taint", {}).items():
                guard.taint[name] = RepoInfo(name, vis, aud)
        return guard
