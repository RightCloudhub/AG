"""Researcher terminal outcomes survive final progress and use safe, localized copy."""

import ast
import re

import pytest
from test_web_wizard_ui import _js, _module, _run, needs_node

from agentic_graphrag.config import ROOT_DIR
from agentic_graphrag.core.enums import RequirementStatus, StreamEvent


@needs_node
@pytest.mark.parametrize("outcome", ["token_budget", "tool_budget", "call_budget"])
@pytest.mark.parametrize("started", [True, False])
def test_budget_hop_stays_stopped_after_answer(outcome, started):
    _run(
        f"const outcome = {outcome!r}, started = {str(started).lower()};"
        + r"""
let m = progress.emptyProgress(0);
if (started) m = progress.applySubQuestion(m, { hop: 1, branch_id: 'a' }, 10);
m = progress.applyHopDone(m, { hop: 1, branch_id: 'a', req_id: 'need-a', outcome }, 30);
assert.equal(m.hops[0].state, 'stopped');
const done = progress.finishProgress(m, { steps: [] });
assert.equal(done.hops[0].state, 'stopped');
assert.equal(done.hops[0].outcome, outcome);
assert.equal(done.hops[0].reqId, 'need-a');
assert.equal(done.hops[0].branchId, 'a');
assert.equal(done.state, 'done');
assert.equal(done.phase, 'answer');
"""
    )


@needs_node
@pytest.mark.parametrize("outcome", ["error", "rejected"])
def test_failed_hop_survives_finish(outcome):
    _run(
        f"const outcome = {outcome!r};"
        + r"""
const m = progress.applyHopDone(progress.emptyProgress(0), { hop: 1, outcome }, 30);
assert.equal(m.hops[0].state, 'failed');
const done = progress.finishProgress(m, { steps: [] });
assert.equal(done.hops[0].state, 'failed');
assert.equal(done.hops[0].outcome, outcome);
"""
    )


@needs_node
def test_interleaved_hops_keep_terminal_states_and_requirement_ids():
    _run(r"""
let m = progress.emptyProgress(0);
for (const branch_id of ['a', 'b', 'c']) {
  m = progress.applySubQuestion(m, { hop: 1, branch_id, sub_question: branch_id }, 10);
}
m = progress.applyHopDone(m, { hop: 1, branch_id: 'b', req_id: 'need-b', outcome: 'error' }, 20);
m = progress.applyHopDone(m, { hop: 1, branch_id: 'a',
  req_id: 'need-a', outcome: 'tool_budget' }, 30);
m = progress.applyHopDone(m, { hop: 1, branch_id: 'c', req_id: 'need-c', outcome: 'resolved' }, 40);
const answer = parseAnswer({ query_id: 'q', answer: 'answer', route: 'agentic', cost: {},
  steps: ['c', 'a', 'b'].map(sub_question => ({
  hop: 1, sub_question, evidence_ids: [sub_question], tool_calls: [{ hits: ['extra'] }],
})) });
const done = progress.finishProgress(m, answer);
assert.deepEqual(done.hops.map(h => h.state), ['stopped', 'failed', 'done']);
assert.deepEqual(done.hops.map(h => h.outcome), ['tool_budget', 'error', 'resolved']);
assert.deepEqual(done.hops.map(h => h.reqId), ['need-a', 'need-b', 'need-c']);
assert.deepEqual(done.hops.map(h => h.hits), [2, 2, 2]);
assert.deepEqual(rail.railFromProgress(done).slice(0, 3).map(h => h.state),
  ['stopped', 'failed', 'done']);
""")


@needs_node
def test_unknown_outcomes_and_hops_without_terminal_events_finish_as_before():
    _run(r"""
for (const outcome of ['future_outcome', 'constructor', '<img src=x onerror=alert(1)>', '']) {
  const m = progress.applyHopDone(progress.emptyProgress(0), { hop: 1, outcome }, 10);
  assert.equal(m.hops[0].state, 'done');
  assert.equal(progress.finishProgress(m, { steps: [] }).hops[0].state, 'done');
}
const m = progress.applySubQuestion(progress.emptyProgress(0), { hop: 1 }, 10);
for (const pending of [m, progress.stopProgress(m), progress.failProgress(m)]) {
  const answer = parseAnswer({ query_id: 'q', answer: 'answer', route: 'agentic',
    cost: {}, steps: [{ hop: 2 }] });
  const done = progress.finishProgress(pending, answer);
  assert.deepEqual(done.hops.map(h => h.state), ['done', 'done']);
}
""")


@needs_node
def test_budget_reasons_are_visible_and_accessible_on_live_rail():
    _run(
        f"import {{railMeta, railAria}} from {_module('chat/presenters.js')!r};\n"
        + r"""
const reasons = {
  token_budget: '令牌预算已用尽', tool_budget: '工具调用预算已用尽',
  call_budget: '模型调用预算已用尽',
};
for (const [outcome, reason] of Object.entries(reasons)) {
  const m = progress.applyHopDone(progress.emptyProgress(0), { hop: 1, outcome }, 10);
  const item = rail.railFromProgress(m)[0];
  assert.ok(railMeta(item).includes(reason), railMeta(item));
  assert.ok(railAria(item).includes('已停止，' + reason), railAria(item));
}
const ordinary = progress.applyHopDone(progress.emptyProgress(0), { hop: 1 }, 10);
const item = rail.railFromProgress(ordinary)[0];
assert.equal(railMeta(item), '');
assert.equal(railAria(item), '第 1 跳，已完成，0 条证据');
"""
    )


def _literal_outcomes(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _literal_outcomes(node.body) | _literal_outcomes(node.orelse)
    return set()


def test_hop_outcome_contract_matches_backend_sources():
    # Researcher.finish also emits RequirementStatus; error is a legacy client outcome.
    expected = {status.value for status in RequirementStatus} | {StreamEvent.ERROR.value}
    for name in ("researcher.py", "multi_verifier.py"):
        source = ROOT_DIR / "src" / "agentic_graphrag" / "agent" / name
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "outcome":
                expected.update(_literal_outcomes(node.value))
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == "outcome":
                        expected.update(_literal_outcomes(value))
    contract = re.search(
        r"export const HopOutcome = Object.freeze\(\{(.*?)\}\);", _js("contracts.js"), re.S
    )
    assert contract is not None, "HopOutcome must name the backend hop outcomes"
    assert set(re.findall(r"[A-Z_]+: '([^']+)'", contract[1])) == expected
