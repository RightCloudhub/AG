// @ts-check
/** Stage-specific retrieval snapshot parsing. */
import { record, text, number, strings, rows } from '../responses.js';

/** @param {unknown} value @returns {number | null} */
function optionalNumber(value) { return typeof value === 'number' ? value : null; }

/** @param {unknown} value */
function parseHit(value) {
  const data = record(value);
  return {
    id: text(data.id), preview: text(data.preview), rank: number(data.rank), score: optionalNumber(data.score),
    doc_id: text(data.doc_id), chunk_id: text(data.chunk_id),
    doc_version: optionalNumber(data.doc_version), chunk_revision: optionalNumber(data.chunk_revision),
    breadcrumb: Array.isArray(data.breadcrumb) ? strings(data.breadcrumb) : [text(data.breadcrumb)].filter(Boolean),
    canonical_passage_id: text(data.canonical_passage_id),
  };
}

/** @param {unknown} value */
function parseChannelResult(value) {
  const data = record(value);
  return {
    channel: text(data.channel), status: text(data.status), error: text(data.error),
    duration_ms: number(data.duration_ms), hits: rows(data.hits ?? [], parseHit),
  };
}

/** @param {unknown} value */
function parseContribution(value) {
  const data = record(value);
  return { channel: text(data.channel), rank: number(data.rank) };
}

/** @param {unknown} value */
function parseRrfRow(value) {
  const data = record(value);
  return { ...parseHit(data), rrf_score: optionalNumber(data.rrf_score), contributions: rows(data.contributions ?? [], parseContribution) };
}

/** @param {unknown} value */
function parseRerankRow(value) {
  const data = record(value);
  return { ...parseHit(data), input_rank: optionalNumber(data.input_rank), rerank_score: optionalNumber(data.rerank_score) };
}

/** @param {unknown} value */
export function parseRetrievalRun(value) {
  const data = record(value);
  const rerank = record(data.rerank);
  return {
    channels: rows(data.channels ?? [], parseChannelResult), rrf: rows(data.rrf ?? [], parseRrfRow),
    rerank: {
      kind: text(rerank.kind), applied: rerank.applied === true, fallback: text(rerank.fallback),
      model: text(rerank.model), duration_ms: number(rerank.duration_ms),
      results: rows(rerank.results ?? [], parseRerankRow),
    },
    hidden_by_visibility: number(data.hidden_by_visibility),
    query: text(data.query), index_generation: text(data.index_generation), cache_state: text(data.cache_state),
    stale: data.stale === true, config: data.config ? record(data.config) : {},
  };
}
