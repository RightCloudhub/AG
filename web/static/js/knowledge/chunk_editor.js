// @ts-check
import { ref, computed } from '../../vendor/vue.esm-browser.prod.js';
import { ApiError } from '../http.js';
import { text as T, fmt } from '../i18n.js';
import { fetchChunk, saveChunk } from './document_api.js';
/** @typedef {import('./document_models.js').Chunk} Chunk */
/** @template T @typedef {import('../../vendor/vue.esm-browser.prod.js').Ref<T>} Ref */

function editorState() {
  /** @type {Ref<Chunk | null>} */
  const chunk = ref(null);
  const draft = ref(''), enabled = ref(true), chunkLoading = ref(false), saving = ref(false);
  const editorError = ref(''), notice = ref(''), conflict = ref(false);
  const dirty = computed(() => !!chunk.value && (draft.value !== chunk.value.text || enabled.value !== chunk.value.enabled));
  return { chunk, draft, enabled, chunkLoading, saving, editorError, notice, conflict, dirty };
}
export class ChunkEditor {
  /** @param {() => boolean} alive @param {() => string} scope @param {() => Promise<void>} refreshed */
  constructor(alive, scope, refreshed) {
    this.s = editorState(); this.alive = alive; this.scope = scope; this.refreshed = refreshed;
    this.sequence = 0;
  }
  canLeave() {
    if (!this.s.dirty.value && !this.s.saving.value) return true;
    this.s.editorError.value = T.documents.draftNotice;
    return false;
  }
  /** @param {Chunk | null} chunk */
  apply(chunk) {
    this.s.chunk.value = chunk; this.s.draft.value = chunk?.text || '';
    this.s.enabled.value = chunk?.enabled ?? true; this.s.conflict.value = false;
  }
  clear() { this.sequence += 1; this.apply(null); this.s.chunkLoading.value = false; this.s.editorError.value = ''; this.s.notice.value = ''; }
  /** @param {string} docId @param {string} chunkId @param {boolean} [refresh] */
  async load(docId, chunkId, refresh = false) {
    const sequence = ++this.sequence;
    this.s.chunkLoading.value = true;
    if (!refresh) { this.s.editorError.value = ''; this.s.notice.value = ''; }
    try {
      const chunk = await fetchChunk(docId, chunkId);
      if (!this.alive() || sequence !== this.sequence) return null;
      if (refresh && this.s.dirty.value) {
        this.s.conflict.value = chunk.revision !== this.s.chunk.value?.revision;
        if (this.s.conflict.value) this.s.editorError.value = T.documents.conflict;
      } else this.apply(chunk);
      return chunk;
    } catch (e) {
      if (this.alive() && sequence === this.sequence) this.failed(e);
      return null;
    } finally { if (this.alive() && sequence === this.sequence) this.s.chunkLoading.value = false; }
  }
  reset() { this.apply(this.s.chunk.value); this.s.editorError.value = ''; }
  async reload() {
    const chunk = this.s.chunk.value;
    if (chunk && await this.load(chunk.doc_id, chunk.chunk_id)) this.s.editorError.value = '';
  }
  /** @param {unknown} e */
  failed(e) {
    if (e instanceof ApiError && e.status === 409) {
      this.s.conflict.value = true; this.s.editorError.value = T.documents.conflict;
    } else if (e instanceof ApiError && e.status === 404) this.s.editorError.value = T.documents.unavailable;
    else this.s.editorError.value = fmt(T.documents.saveFailed, { msg: e instanceof Error ? e.message : String(e) });
  }
  async save() {
    const chunk = this.s.chunk.value;
    if (!chunk || !this.s.dirty.value || this.s.saving.value || this.s.conflict.value) return;
    this.s.saving.value = true; this.s.editorError.value = ''; this.s.notice.value = '';
    try {
      await saveChunk(chunk, { text: this.s.draft.value, enabled: this.s.enabled.value }, this.scope());
      if (!this.alive()) return;
      if (await this.load(chunk.doc_id, chunk.chunk_id)) this.s.notice.value = T.documents.saved;
      await this.refreshed();
    } catch (e) { if (this.alive()) this.failed(e); }
    finally { if (this.alive()) this.s.saving.value = false; }
  }
}
