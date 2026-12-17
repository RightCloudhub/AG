// @ts-check
/** Typed, bounded document projections. Full text is fetched only for a selected chunk. */
import { record, text, number, strings, rows } from '../responses.js';

/** @param {unknown} value */
export function parseStage(value) {
  const row = record(value);
  return { state: text(row.state), indexed: number(row.indexed), total: number(row.total),
    error: text(row.error), model: text(row.model), generation: number(row.generation) };
}
/** @param {unknown} value */
function stages(value) {
  return Object.fromEntries(Object.entries(record(value)).map(([name, row]) => [name, parseStage(row)]));
}
/** @param {unknown} value */
export function parseDocument(value) {
  const row = record(value), parse = record(row.parse), counts = record(row.chunks);
  const source = record(row.source_artifact);
  const pending = row.pending_operation ? record(row.pending_operation) : null;
  return {
    doc_id: text(row.doc_id), title: text(row.title), source: text(row.source), version: number(row.version),
    created_at: text(row.created_at), updated_at: text(row.updated_at),
    parse: { state: text(parse.state), error: text(parse.error), task_id: text(parse.task_id) },
    chunks: { total: number(counts.total), enabled: number(counts.enabled) }, indexes: stages(row.indexes),
    source_available: source.available === true,
    pending: pending ? { kind: text(pending.kind), state: text(pending.state), task_id: text(pending.task_id) } : null,
  };
}
/** @param {unknown} value */
export function parseChunk(value) {
  const row = record(value);
  return {
    doc_id: text(row.doc_id), chunk_id: text(row.chunk_id), ordinal: number(row.ordinal),
    revision: number(row.revision), enabled: row.enabled === true, breadcrumb: strings(row.breadcrumb),
    token_count: number(row.token_count), text_preview: text(row.text_preview), text: text(row.text),
    text_sha256: text(row.text_sha256), stages: stages(row.stages),
    provenance: row.provenance ? record(row.provenance) : {},
  };
}
/** @template T @param {unknown} value @param {(row: unknown) => T} parse */
export function parsePage(value, parse) {
  const row = record(value);
  return { items: rows(row.items, parse), total: number(row.total), limit: number(row.limit), offset: number(row.offset) };
}
/** @typedef {ReturnType<typeof parseDocument>} DocumentSummary */
/** @typedef {ReturnType<typeof parseChunk>} Chunk */
/** @typedef {{doc_id: string, chunk_id: string}} EvidenceTarget */
