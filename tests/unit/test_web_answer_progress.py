"""Finished-answer rails retain streamed terminal outcomes and branch identity."""

import pytest
from test_web_wizard_ui import _module, _run, needs_node


def _run_answer(source):
    _run(
        f"import {{railMeta, railAria}} from {_module('chat/presenters.js')!r};\n"
        + r"""
function answerWith(steps, mode = 'multi') {
  return parseAnswer({ query_id: 'q', answer: 'answer', status: 'answered',
    route: 'agentic', cost: {}, metadata: { agent_mode: mode }, steps });
}
function completed(outcomes) {
  let m = progress.emptyProgress(0);
  for (const [index, outcome] of outcomes.entries()) {
    const branch_id = `branch-${index}`;
    m = progress.applySubQuestion(m, { hop: 1, branch_id,
      sub_question: `q${index}`, branch_count: outcomes.length }, 10);
    m = progress.applyHopDone(m, { hop: 1, branch_id, outcome,
      req_id: `need-${index}`, critic_action: 'next_hop' }, 30 + index);
  }
  return m;
}
const reasons = {
  token_budget: '令牌预算已用尽', tool_budget: '工具调用预算已用尽',
  call_budget: '模型调用预算已用尽',
};
"""
        + source
    )


@needs_node
@pytest.mark.parametrize("outcome", ["token_budget", "tool_budget", "call_budget"])
def test_finished_answer_rail_keeps_budget_state_and_reason(outcome):
    _run_answer(
        f"const outcome = {outcome!r};"
        + r"""
const answer = answerWith([{ hop: 1, sub_question: 'q0', critic_action: 'next_hop' }]);
const m = progress.finishProgress(completed([outcome]), answer);
const item = rail.railFromAnswer(answer, m)[0];
assert.equal(item.state, 'stopped');
assert.equal(item.outcome, outcome);
assert.equal(item.branchId, 'branch-0');
assert.equal(item.elapsedMs, 20);
assert.ok(railMeta(item).includes(reasons[outcome]), railMeta(item));
assert.ok(railAria(item).includes('已停止，' + reasons[outcome]), railAria(item));
const history = rail.railFromAnswer(answer)[0];
assert.equal(history.state, 'done');
assert.equal(history.outcome, undefined);
assert.equal(history.key, 'step-0');
assert.equal(railMeta(history), '0 条证据');
assert.equal(railAria(history), '第 1 跳，已完成，0 条证据');
"""
    )


@needs_node
@pytest.mark.parametrize("outcome", ["error", "rejected"])
def test_finished_answer_rail_keeps_failed_outcome(outcome):
    _run_answer(
        f"const outcome = {outcome!r};"
        + r"""
const answer = answerWith([{ hop: 1, sub_question: 'q0', critic_action: 'next_hop' }]);
const m = progress.finishProgress(completed([outcome]), answer);
const items = rail.railFromAnswer(answer, m);
assert.equal(items[0].state, 'failed');
assert.equal(items[0].outcome, outcome);
assert.equal(items[1].state, 'failed');
assert.equal(railMeta(items[0]), '0 条证据 · 20 ms');
assert.equal(railAria(items[0]), '第 1 跳，失败，0 条证据');
assert.deepEqual(rail.railFromAnswer(answer).map(i => i.state), ['done', 'done']);
"""
    )


@needs_node
def test_finished_answer_matches_duplicate_questions_by_branch_id():
    _run_answer(r"""
let m = progress.emptyProgress(0);
for (const [branch_id, outcome, now] of [['a', 'tool_budget', 30], ['b', 'rejected', 40]]) {
  m = progress.applySubQuestion(m, { hop: 1, branch_id, sub_question: 'same' }, 10);
  m = progress.applyHopDone(m, { hop: 1, branch_id, outcome }, now);
}
const answer = answerWith(['b', 'a'].map(branch_id => ({
  hop: 1, branch_id, sub_question: 'same', critic_action: 'next_hop',
})));
m = progress.finishProgress(m, answer);
const items = rail.railFromAnswer(answer, m).slice(0, 2);
assert.deepEqual(items.map(i => i.branchId), ['b', 'a']);
assert.deepEqual(items.map(i => i.state), ['failed', 'stopped']);
assert.deepEqual(items.map(i => i.outcome), ['rejected', 'tool_budget']);
assert.deepEqual(items.map(i => i.elapsedMs), [30, 20]);
assert.ok(railMeta(items[1]).includes(reasons.tool_budget));
assert.ok(railAria(items[1]).includes(reasons.tool_budget));
assert.deepEqual(rail.railFromAnswer(answer).map(i => i.key), ['step-0', 'step-1', 'answer']);
""")


@needs_node
def test_finished_answer_does_not_borrow_another_branch_or_hop_outcome():
    _run_answer(r"""
const answer = answerWith([
  { hop: 1, branch_id: 'other', sub_question: 'q0', critic_action: 'next_hop' },
  { hop: 2, branch_id: 'branch-0', sub_question: 'q0', critic_action: 'next_hop' },
]);
const m = progress.finishProgress(completed(['tool_budget']), answer);
const items = rail.railFromAnswer(answer, m);
assert.deepEqual(items.map(i => i.state), ['done', 'done', 'done']);
assert.ok(items.every(i => i.outcome === undefined));
""")


@needs_node
@pytest.mark.parametrize(
    ("outcome", "state"),
    [
        ("token_budget", "stopped"),
        ("tool_budget", "stopped"),
        ("call_budget", "stopped"),
        ("error", "failed"),
        ("rejected", "failed"),
    ],
)
def test_finished_answer_collapsed_wave_keeps_terminal_state(outcome, state):
    _run_answer(
        f"const outcome = {outcome!r}, state = {state!r};"
        + r"""
const answer = answerWith([0, 1, 2, 3].map(index => ({
  hop: 1, sub_question: `q${index}`, critic_action: 'next_hop',
})));
const m = progress.finishProgress(completed(['resolved', outcome, 'resolved', 'resolved']),
  answer);
const items = rail.railFromAnswer(answer, m);
assert.equal(items.length, 2);
assert.equal(items[0].key, 'wave-1');
assert.equal(items[0].state, state);
assert.equal(items[0].outcome, undefined);
assert.equal(rail.railFromAnswer(answer)[0].state, 'done');
const mixed = progress.finishProgress(completed(['resolved', outcome, 'error', 'tool_budget']),
  answer);
assert.equal(rail.railFromAnswer(answer, mixed)[0].state, 'failed');
"""
    )


@needs_node
def test_finished_single_agent_rail_and_give_up_keep_existing_presentation():
    _run_answer(r"""
const step = { hop: 1, sub_question: 'q', conclusion: 'c', critic_action: 'next_hop',
  evidence_ids: ['a', 'b'] };
const answer = answerWith([step], 'single');
let m = progress.applySubQuestion(progress.emptyProgress(0), { hop: 1, sub_question: 'q' }, 10);
m = progress.applyHopDone(m, { hop: 1, critic_action: 'next_hop' }, 30);
m = progress.finishProgress(m, answer);
const items = rail.railFromAnswer(answer, m);
assert.deepEqual(items, [
  { key: 'hop-1', branchId: '', kind: 'hop', hop: 1, subQuestion: 'q', conclusion: 'c',
    evidenceCount: 2, elapsedMs: 20, state: 'done', criticAction: 'next_hop' },
  { key: 'answer', kind: 'answer', hop: 0, subQuestion: '', conclusion: 'answer',
    evidenceCount: 0, elapsedMs: 0, state: 'done', criticAction: '' },
]);
assert.equal(railMeta(items[0]), '2 条证据 · 20 ms');
assert.equal(railAria(items[0]), '第 1 跳，已完成，2 条证据');
const gaveUp = answerWith([{ ...step, critic_action: 'give_up' }], 'single');
for (const outcome of ['', 'tool_budget', 'rejected']) {
  const done = progress.finishProgress(progress.applyHopDone(m, { hop: 1, outcome }, 30),
    gaveUp);
  assert.deepEqual(rail.railFromAnswer(gaveUp, done).map(i => i.state), ['failed', 'failed']);
}
""")
