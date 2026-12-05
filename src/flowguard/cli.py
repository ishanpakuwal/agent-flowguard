"""flowguard replay | learn | hook."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .classify import classify
from .guard import FlowGuard
from .hook import history_events, home, load_rules, main as hook_main, read_history, rule_to_dict
from .learn import STRATEGIES, learn
from .model import Action, Registry


def replay(registry: Path, trace: Path, rules_path: Path | None = None) -> int:
    """Run a recorded session through the guard. Each line is a hook event or a bare action."""
    from .hook import rule_from_dict

    rules = [rule_from_dict(d) for d in json.loads(rules_path.read_text())] if rules_path else []
    guard = FlowGuard(Registry.from_json(registry), rules)
    blocked = 0
    print(f"== {trace.name}")
    for n, line in enumerate(trace.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        ev = json.loads(line)
        if "op" in ev:
            actions = [Action(ev["op"], ev["target"], ev.get("surface", "code"), ev.get("tool", ""))]
        else:
            origin = ev.get("origin")
            actions = classify(ev["tool_name"], ev.get("tool_input", {}), ev.get("cwd"),
                               resolve=lambda _cwd, _remote: origin)
        for a in actions:
            d = guard.apply(a)
            blocked += not d.allowed
            print(f"{n:>3} {d.verdict.upper():5} {a.op:5} {a.target:28} [{a.tool or a.surface}] {d.reason}")
    return blocked


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="flowguard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="run recorded sessions through the guard")
    r.add_argument("--registry", type=Path, required=True)
    r.add_argument("--rules", type=Path)
    r.add_argument("traces", type=Path, nargs="+")
    lr = sub.add_parser("learn", help="propose standing rules from past approvals")
    lr.add_argument("--history", type=Path)
    lr.add_argument("--strategy", choices=STRATEGIES, default="scoped")
    lr.add_argument("--min-support", type=int, default=2)
    lr.add_argument("--ttl-days", type=float, default=14)
    lr.add_argument("--install", action="store_true", help="write the proposed rules to $FLOWGUARD_HOME/rules.json")
    h = sub.add_parser("hook", help="Claude Code hook entry point (reads the event on stdin)")
    h.add_argument("which", choices=["pre", "post"])
    args = ap.parse_args(argv)

    if args.cmd == "replay":
        for t in args.traces:
            replay(args.registry, t, args.rules)
            print()
        return 0
    if args.cmd == "learn":
        rules = learn(history_events(read_history(args.history)), args.strategy, args.min_support, args.ttl_days)
        for rule in rules:
            print(rule.describe())
        if not rules:
            print("no rule proposed")
        if args.install:
            existing = [rule_to_dict(x) for x in load_rules()]
            p = home() / "rules.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(existing + [rule_to_dict(x) for x in rules], indent=1))
            print(f"installed {len(rules)} rule(s) in {p}")
        return 0
    return hook_main(args.which)


if __name__ == "__main__":
    sys.exit(main())
