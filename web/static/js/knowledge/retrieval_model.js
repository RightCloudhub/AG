// @ts-check
/** Retrieval tester presentation: stage rows, rank movement and honest score text. Pure helpers. */
import { ChannelStatus, UiPolicy } from '../contracts.js';
import { text as T } from '../i18n.js';

/** @typedef {import('../responses.js').RetrievalRun} RetrievalRun */
/** @typedef {RetrievalRun['channels'][number]} ChannelResult */

/** A score the stage did not produce stays unknown; it is never borrowed from another stage. @param {number | null} score */
export function scoreText(score) { return score === null ? T.retrieval.unknownScore : score.toFixed(UiPolicy.SCORE_PRECISION); }

/** Positive when reranking moved a hit up. @param {number | null} inputRank @param {number} rank */
export function rankDelta(inputRank, rank) { return inputRank === null ? 0 : inputRank - rank; }

/** @param {number | null} inputRank @param {number} rank */
export function rankDeltaText(inputRank, rank) {
  const delta = rankDelta(inputRank, rank);
  if (delta === 0) return T.retrieval.rankSame;
  return delta > 0 ? `↑${delta}` : `↓${Math.abs(delta)}`;
}

/** @param {ChannelResult} channel */
export function channelNote(channel) {
  if (channel.status === ChannelStatus.OK) return channel.hits.length ? '' : T.retrieval.noHits;
  const notes = /** @type {Record<string, string>} */ (T.retrieval.channelStates);
  return notes[channel.status] ?? channel.status;
}

/** @param {RetrievalRun} run */
export function rerankNote(run) {
  if (run.rerank.fallback) return `${T.retrieval.rerankFallback}: ${run.rerank.fallback}`;
  return run.rerank.applied ? '' : T.retrieval.rerankOff;
}
