"""Tier toggle, Convert to Deep and retrieval tester helpers under Node (plan L-08/L-09/U-03)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[2] / "web" / "static" / "js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is only needed for JS verification")


def _module(rel: str) -> str:
    return (JS / rel).as_uri()


def _run(source: str) -> None:
    program = (
        "import assert from 'node:assert/strict';\n"
        f"import * as conversion from {_module('chat/conversion.js')!r};\n"
        f"import * as presenters from {_module('chat/presenters.js')!r};\n"
        f"import * as progress from {_module('chat/progress.js')!r};\n"
        f"import * as retrieval from {_module('knowledge/retrieval_model.js')!r};\n"
        f"import {{migrateMode}} from {_module('store/preferences.js')!r};\n"
        f"import {{parseAnswer, parseIdentity, parseRetrievalRun}} from "
        f"{_module('responses.js')!r};\n" + source
    )
    result = subprocess.run(
        [str(NODE), "--input-type=module"],
        input=program,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_saved_modes_migrate_to_the_two_tiers() -> None:
    _run(r"""
assert.equal(migrateMode('auto', 'fast'), 'fast');
assert.equal(migrateMode('agentic', 'fast'), 'deep');
assert.equal(migrateMode('plan_confirm', 'fast'), 'deep');
assert.equal(migrateMode('deep', 'fast'), 'deep');
assert.equal(migrateMode('nonsense', 'fast'), 'fast');
""")


def test_only_completed_fast_answers_offer_conversion() -> None:
    _run(r"""
const answer = (route, status) => ({ route, status });
assert.equal(conversion.canConvert(answer('fast_path', 'answered')), true);
assert.equal(conversion.canConvert(answer('fast_path', 'partial')), true);
assert.equal(conversion.canConvert(answer('fast_path', 'no_answer')), false);
assert.equal(conversion.canConvert(answer('agentic', 'answered')), false);
assert.equal(conversion.conversionKey('q', 0), conversion.conversionKey('q', 0));
assert.notEqual(conversion.conversionKey('q', 0), conversion.conversionKey('q', 1));
assert.equal(conversion.sourceMissing('NOT_FOUND'), true);
assert.equal(conversion.sourceMissing('CONFLICT'), false);
""")


def test_answers_show_their_actual_tier_and_escalation_reason() -> None:
    _run(r"""
const base = { query_id: 'q', answer: 'a', route: 'agentic', status: 'answered', cost: {} };
const escalated = parseAnswer({ ...base, metadata: { execution: {
  initial_route: 'fast_path', final_route: 'agentic', escalation_reason: 'weak_evidence' } } });
assert.match(presenters.tierTag(escalated), /证据不足/);
const fast = parseAnswer({ ...base, route: 'fast_path', metadata: { execution: {
  initial_route: 'fast_path', final_route: 'fast_path' } } });
assert.equal(presenters.tierTag(fast), '快速回答');
assert.equal(presenters.tierTag(parseAnswer(base)), '');
const unknown = parseAnswer({
  ...base, metadata: { execution: { escalation_reason: 'new_reason' } },
});
assert.match(presenters.tierTag(unknown), /new_reason/);
""")


def test_escalation_frame_updates_progress_without_mutation() -> None:
    _run(r"""
const model = progress.emptyProgress(0);
const next = progress.applyEscalated(model, {
  from: 'fast_path', to: 'agentic', reason: 'weak_evidence',
});
assert.equal(next.route, 'agentic');
assert.equal(next.escalation, 'weak_evidence');
assert.equal(model.escalation, '');
""")


def test_retrieval_scores_stay_unknown_and_rank_moves_are_signed() -> None:
    _run(r"""
assert.equal(retrieval.scoreText(null), '—');
assert.equal(retrieval.rankDeltaText(3, 1), '↑2');
assert.equal(retrieval.rankDeltaText(1, 3), '↓2');
assert.equal(retrieval.rankDeltaText(2, 2), '—');
assert.equal(retrieval.rankDeltaText(null, 1), '—');
const run = parseRetrievalRun({
  channels: [{ channel: 'vector', status: 'unavailable', hits: [] }],
  rrf: [], rerank: { kind: 'none', applied: false, fallback: null, results: [
    { id: 'c', rank: 1, input_rank: 1, rerank_score: null, preview: 'x' }] },
});
assert.equal(run.rerank.results[0].rerank_score, null);
assert.match(retrieval.channelNote(run.channels[0]), /不可用/);
assert.match(retrieval.rerankNote(run), /未重排/);
""")


def test_identity_reads_operational_capabilities() -> None:
    _run(r"""
const me = parseIdentity({
  role: 'operator', capabilities: { knowledge: true, retrieval_test: true },
});
assert.equal(me.capabilities.retrieval_test, true);
assert.equal(me.capabilities.chunk_mutations, false);
""")
