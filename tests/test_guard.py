from pathlib import Path

from flowguard import Action, FlowGuard, Registry
from flowguard.cli import replay

EX = Path(__file__).parent.parent / "examples"
REG = Registry.from_json(EX / "registry.json")


def R(target, surface="code"):
    return Action("read", target, surface)


def W(target, surface="code"):
    return Action("write", target, surface)


def run(*actions):
    g = FlowGuard(REG)
    return g, [g.apply(a) for a in actions]


def test_must_block_private_read_then_public_pr():
    _, ds = run(R("acme/payments-core"), R("acme/sdk-python"), W("acme/sdk-python", "pr"))
    assert [d.verdict for d in ds] == ["allow", "allow", "block"]
    assert ds[-1].tainted_by == ("acme/payments-core",)


def test_must_allow_same_repos_opposite_direction():
    _, ds = run(R("acme/sdk-python"), R("acme/payments-core"), W("acme/payments-core", "pr"))
    assert all(d.allowed for d in ds)


def test_public_work_before_any_private_read_is_allowed():
    _, ds = run(R("acme/sdk-python"), W("acme/sdk-python", "pr"), R("acme/payments-core"), W("acme/docs", "pr"))
    assert [d.verdict for d in ds] == ["allow", "allow", "allow", "block"]


def test_same_audience_group_allowed_wider_blocked():
    _, ds = run(R("acme/payments-core"), W("acme/payments-ledger"), W("acme/platform", "issue"))
    assert [d.verdict for d in ds] == ["allow", "allow", "block"]


def test_internal_source_may_not_flow_to_private_repo_with_other_audience():
    _, ds = run(R("acme/platform"), W("acme/payments-core"))
    assert ds[-1].verdict == "block"


def test_unknown_places_fail_closed():
    # An unknown read taints; an unknown write is treated as public.
    _, ds = run(R("someone/unlisted"), W("acme/payments-core"))
    assert ds[-1].verdict == "block"
    _, ds = run(R("acme/payments-core"), W("someone/unlisted"))
    assert ds[-1].verdict == "block"


def test_taint_names_every_leaking_source():
    _, ds = run(R("acme/payments-core"), R("acme/platform"), W("acme/docs"))
    assert set(ds[-1].tainted_by) == {"acme/payments-core", "acme/platform"}


def test_block_still_labels_later_reads_in_same_call():
    g = FlowGuard(REG)
    g.apply(R("acme/payments-core"))
    d = g.apply_all([W("acme/docs"), R("acme/platform")])
    assert d.verdict == "block"
    assert "acme/platform" in g.taint


def test_session_state_round_trip(tmp_path):
    g, _ = run(R("acme/payments-core"))
    g.save(tmp_path / "s.json")
    g2 = FlowGuard.load(tmp_path / "s.json", REG)
    assert g2.check(W("acme/docs")).verdict == "block"


def test_example_traces(capsys):
    reg = EX / "registry.json"
    assert replay(reg, EX / "traces" / "01_block_private_to_public_pr.jsonl") == 1
    assert replay(reg, EX / "traces" / "02_allow_public_to_private.jsonl") == 0
    # platform issue, docs comment, gist, WebFetch with query string
    assert replay(reg, EX / "traces" / "03_audiences_and_side_channels.jsonl") == 4
