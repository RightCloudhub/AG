// @ts-check
/** Convert to Deep (plan L-09): which answers offer it, and the retry-stable idempotency key. Pure helpers. */
import { ErrorCodeFromApi, QueryRoute, QueryStatus } from '../contracts.js';

/** @typedef {import('../responses.js').Answer} Answer */

/** Only a completed fast answer can be converted; an escalated run already went deep. @param {Answer} answer */
export function canConvert(answer) {
  return answer.route === QueryRoute.FAST_PATH && (answer.status === QueryStatus.ANSWERED || answer.status === QueryStatus.PARTIAL);
}

/** The same key across retries of one attempt; a failed attempt needs a new one. @param {string} queryId @param {number} attempt */
export function conversionKey(queryId, attempt) { return `convert:${queryId}:${attempt}`; }

/** An invisible source becomes a fresh, unlinked deep run. @param {unknown} code */
export function sourceMissing(code) { return code === ErrorCodeFromApi.NOT_FOUND; }
