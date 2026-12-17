// @ts-check
/** Document commands use revision-bound, retry-stable keys and the shared identity transport. */
import { request } from '../transport.js';
import { HttpHeader, UiPolicy } from '../contracts.js';
import { parseChunk, parseDocument, parsePage } from './document_models.js';
import { knowledgePath } from './scope.js';

const ROOT = '/v1/documents';
/** @param {string} id */
const documentPath = id => `${ROOT}/${encodeURIComponent(id)}`;
/** @param {string} doc @param {string} chunk */
const chunkPath = (doc, chunk) => `${documentPath(doc)}/chunks/${encodeURIComponent(chunk)}`;
/** @param {{query?: string, status?: string, offset?: number}} [params] */
export async function fetchDocuments(params = {}) {
  const query = new URLSearchParams({ query: params.query || '', status: params.status || '',
    offset: String(params.offset || 0), limit: String(UiPolicy.TABLE_PAGE_SIZE) });
  return parsePage((await request(knowledgePath(`${ROOT}?${query}`))).data, parseDocument);
}
/** @param {string} id */
export async function fetchDocument(id) { return parseDocument((await request(knowledgePath(documentPath(id)))).data); }
/** @param {string} id @param {number} [offset] */
export async function fetchChunks(id, offset = 0) {
  return parsePage((await request(knowledgePath(`${documentPath(id)}/chunks?limit=${UiPolicy.TABLE_PAGE_SIZE}&offset=${offset}`))).data, parseChunk);
}
/** @param {string} doc @param {string} chunk */
export async function fetchChunk(doc, chunk) { return parseChunk((await request(knowledgePath(chunkPath(doc, chunk)))).data); }

/** Hashing stores neither source text nor credentials in browser persistence. @param {string} identity */
async function commandKey(identity) {
  const bytes = new TextEncoder().encode(identity);
  if (globalThis.crypto?.subtle) {
    const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
    return `document:${Array.from(hash, byte => byte.toString(16).padStart(2, '0')).join('')}`;
  }
  // HTTP-only development hosts may lack WebCrypto. Collisions fail closed at
  // the server's canonical payload hash instead of replaying a different edit.
  let hash = 2166136261;
  for (const byte of bytes) hash = Math.imul(hash ^ byte, 16777619);
  return `document:${bytes.length}:${hash >>> 0}`;
}
/** @param {string} path @param {object} body @param {{scope: string, method: string}} options */
async function command(path, body, options) {
  const scoped = knowledgePath(path);
  const key = await commandKey(JSON.stringify([options.scope, options.method, scoped, body]));
  return request(scoped, { method: options.method, body: JSON.stringify(body), headers: { [HttpHeader.IDEMPOTENCY_KEY]: key } });
}
/** @param {import('./document_models.js').Chunk} chunk @param {{text: string, enabled: boolean}} draft @param {string} scope */
export function saveChunk(chunk, draft, scope) {
  return command(chunkPath(chunk.doc_id, chunk.chunk_id), { expected_revision: chunk.revision, ...draft }, { scope, method: 'PATCH' });
}
/** @param {import('./document_models.js').DocumentSummary} doc @param {string} scope */
export function reparseDocument(doc, scope) {
  return command(`${documentPath(doc.doc_id)}/reparse`, {
    expected_version: doc.version, mode: doc.source_available ? 'source' : 'rechunk',
  }, { scope, method: 'POST' });
}
/** @param {string} id */
export function deleteDocument(id) { return request(knowledgePath(documentPath(id)), { method: 'DELETE' }); }
