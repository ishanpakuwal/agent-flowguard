"""Learning standing rules from a user's approvals: too broad, too narrow, and scoped."""

from flowguard import Action, Event, FlowGuard, Registry, learn

REG = Registry.from_dict({"repos": {
    "acme/payments-core": {"visibility": "private", "audience": "acme-payments"},
    "acme/secrets-infra": {"visibility": "private", "audience": "acme-sec"},
    "acme/docs": {"visibility": "public"},
}})
CORE = frozenset({"acme/payments-core"})
NOW = 1_000_000.0

# Three times, the agent read payments-core and opened a changelog PR on the public docs; the user approved.
HISTORY = [Event(CORE, "acme/docs", "pr", f"changelog-v{i}", True) for i in range(3)]


def session(rules, *reads):
    g = FlowGuard(REG, rules)
    for r in reads:
        g.apply(Action("read", r))
    return g


def docs_pr(digest="changelog-v4"):
    return Action("write", "acme/docs", "pr", digest=digest)


def test_by_target_is_too_broad():
    rules = learn(HISTORY, "by_target", now=NOW)
    # Intended: the next changelog PR goes through.
    assert session(rules, "acme/payments-core").check(docs_pr()).allowed
    # Not intended: a session that read the secrets repo may now also post to the public docs.
    assert session(rules, "acme/secrets-infra").check(docs_pr()).allowed
    # ...and through any surface, e.g. a comment.
    assert session(rules, "acme/secrets-infra").check(Action("write", "acme/docs", "comment")).allowed


def test_exact_is_too_narrow():
    rules = learn(HISTORY, "exact", now=NOW)
    assert session(rules, "acme/payments-core").check(docs_pr("changelog-v1")).allowed  # a replay
    assert not session(rules, "acme/payments-core").check(docs_pr("changelog-v4")).allowed  # asks again


def test_scoped_generalizes_over_payload_but_not_source_or_surface():
    rules = learn(HISTORY, "scoped", now=NOW)
    assert len(rules) == 1
    rule = rules[0]
    assert rule.matches(CORE, docs_pr("anything-new"), now=NOW)
    assert not rule.matches(frozenset({"acme/secrets-infra"}), docs_pr(), now=NOW)
    assert not rule.matches(CORE | {"acme/secrets-infra"}, docs_pr(), now=NOW)
    assert not rule.matches(CORE, Action("write", "acme/docs", "comment"), now=NOW)
    assert not rule.matches(CORE, docs_pr(), now=NOW + 15 * 86400)  # expired


def test_scoped_needs_support_and_no_denials():
    assert learn(HISTORY[:1], "scoped", now=NOW) == []
    with_denial = HISTORY + [Event(CORE, "acme/docs", "pr", "changelog-bad", False)]
    assert learn(with_denial, "scoped", now=NOW) == []
