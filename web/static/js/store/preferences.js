// @ts-check
/** Persisted UI preferences: the inspector fold and width, the tier preference, plan preview, the hop budget. */
import { ref } from '../../vendor/vue.esm-browser.prod.js';
import { LegacyQueryMode, QueryMode, StorageKey, UiPolicy, isRecord } from '../contracts.js';

/**
 * @typedef {object} Preferences
 * @property {boolean} inspectorCollapsed
 * @property {number} inspectorWidth
 * @property {import('../contracts.js').QueryModeName} mode
 * @property {boolean} planConfirm
 * @property {number} maxHops
 */

/** @returns {Preferences} */
function defaults() {
  return {
    inspectorCollapsed: false, inspectorWidth: UiPolicy.INSPECTOR_DEFAULT_PX,
    mode: QueryMode.FAST, planConfirm: false, maxHops: UiPolicy.DEFAULT_MAX_HOPS,
  };
}

/** @param {unknown} value @param {number} lo @param {number} hi @param {number} fallback */
function bounded(value, lo, hi, fallback) {
  return typeof value === 'number' && Number.isFinite(value) ? Math.min(hi, Math.max(lo, Math.round(value))) : fallback;
}

/** Saved `auto` becomes Fast Answer; saved `agentic`/`plan_confirm` become Deep Reasoning. @param {unknown} saved @param {Preferences['mode']} fallback */
export function migrateMode(saved, fallback) {
  if (saved === LegacyQueryMode.AUTO) return QueryMode.FAST;
  if (saved === LegacyQueryMode.AGENTIC || saved === LegacyQueryMode.PLAN_CONFIRM) return QueryMode.DEEP;
  return Object.values(QueryMode).find(m => m === saved) ?? fallback;
}

/** @returns {Preferences} */
function load() {
  const base = defaults();
  try {
    /** @type {unknown} */
    const parsed = JSON.parse(localStorage.getItem(StorageKey.PREFERENCES) || '{}');
    if (!isRecord(parsed)) return base;
    return {
      inspectorCollapsed: typeof parsed.inspectorCollapsed === 'boolean' ? parsed.inspectorCollapsed : base.inspectorCollapsed,
      inspectorWidth: bounded(parsed.inspectorWidth, UiPolicy.INSPECTOR_MIN_PX, UiPolicy.INSPECTOR_MAX_PX, base.inspectorWidth),
      mode: migrateMode(parsed.mode, base.mode),
      planConfirm: parsed.planConfirm === true || parsed.mode === LegacyQueryMode.PLAN_CONFIRM,
      maxHops: bounded(parsed.maxHops, UiPolicy.MIN_MAX_HOPS, UiPolicy.MAX_MAX_HOPS, base.maxHops),
    };
  } catch { return base; }
}

/** @type {import('../../vendor/vue.esm-browser.prod.js').Ref<Preferences>} */
export const preferences = ref(load());

/** @param {Partial<Preferences>} patch */
export function setPreferences(patch) {
  preferences.value = { ...preferences.value, ...patch };
  try { localStorage.setItem(StorageKey.PREFERENCES, JSON.stringify(preferences.value)); } catch { /* storage unavailable */ }
}
