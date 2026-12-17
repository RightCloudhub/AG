// @ts-check
import { ref, watch, onMounted, onUnmounted } from '../../vendor/vue.esm-browser.prod.js';
import { Capability, UiPolicy } from '../contracts.js';
import { ApiError } from '../http.js';
import { text as T, fmt } from '../i18n.js';
import { useViewLifetime } from '../view_lifetime.js';
import { ChunkEditor } from './chunk_editor.js';
import { fetchDocuments, fetchDocument, fetchChunks, reparseDocument, deleteDocument } from './document_api.js';
/** @template T @typedef {import('../../vendor/vue.esm-browser.prod.js').Ref<T>} Ref */
/** @typedef {import('./document_models.js').DocumentSummary} Doc */
/** @typedef {import('./document_models.js').Chunk} Chunk */
/** @typedef {{abilities: Record<string, boolean>, scope: string, target?: import('./document_models.js').EvidenceTarget | null}} Props */
const LIMIT = UiPolicy.TABLE_PAGE_SIZE;
const ACTIVE_STATES = new Set(['pending', 'queued', 'running']);
/** @param {Doc | null} doc */
function pending(doc) {
  return !!doc && (!!doc.pending || ACTIVE_STATES.has(doc.parse.state)
    || Object.values(doc.indexes).some(stage => ACTIVE_STATES.has(stage.state)));
}

function documentState() {
  /** @type {Ref<Doc[]>} */ const documents = ref([]);
  /** @type {Ref<Doc | null>} */ const selectedDoc = ref(null);
  /** @type {Ref<Chunk[]>} */ const chunks = ref([]);
  /** @type {Ref<import('./confirm.js').Confirmation | null>} */ const confirmation = ref(null);
  return { documents, selectedDoc, chunks, confirmation, query: ref(''), filter: ref(''),
    offset: ref(0), total: ref(0), chunkOffset: ref(0), chunkTotal: ref(0),
    loading: ref(false), listError: ref(''), listStale: ref(false), docNotice: ref('') };
}
class Documents {
  /** @param {Props} props @param {() => boolean} alive */
  constructor(props, alive) {
    this.props = props; this.alive = alive; this.s = documentState(); this.sequence = 0; this.refreshing = false;
    this.editor = new ChunkEditor(alive, () => props.scope, () => this.refresh());
  }
  /** @param {unknown} e */
  failed(e) {
    this.s.listError.value = e instanceof ApiError && e.status === 403 ? T.documents.forbidden
      : fmt(T.documents.failed, { msg: e instanceof Error ? e.message : String(e) });
  }
  async load() {
    const sequence = ++this.sequence;
    this.s.loading.value = true; this.s.listError.value = '';
    this.s.listStale.value = this.s.documents.value.length > 0;
    try {
      const page = await fetchDocuments({ query: this.s.query.value.trim(), status: this.s.filter.value, offset: this.s.offset.value });
      if (!this.alive() || sequence !== this.sequence) return;
      this.s.documents.value = page.items; this.s.total.value = page.total; this.s.listStale.value = false;
      if (!this.s.selectedDoc.value && page.items[0] && !this.props.target) await this.select(page.items[0]);
    } catch (e) { if (this.alive() && sequence === this.sequence) this.failed(e); }
    finally { if (this.alive() && sequence === this.sequence) this.s.loading.value = false; }
  }
  async refresh() {
    if (this.refreshing) return;
    this.refreshing = true;
    try {
      await this.load();
      const doc = this.s.selectedDoc.value;
      if (!doc || !this.alive()) return;
      const current = await fetchDocument(doc.doc_id);
      if (!this.alive() || this.s.selectedDoc.value?.doc_id !== doc.doc_id) return;
      this.s.selectedDoc.value = current;
      if (current.version !== doc.version) this.s.chunkOffset.value = 0;
      await this.loadChunks();
      if (!this.alive() || this.s.selectedDoc.value?.doc_id !== doc.doc_id) return;
      if ((!this.editor.s.chunk.value || current.version !== doc.version) && !this.editor.s.dirty.value) {
        this.editor.clear();
        const first = this.s.chunks.value[0];
        if (first) await this.editor.load(doc.doc_id, first.chunk_id);
        return;
      }
      const chunk = this.editor.s.chunk.value;
      if (chunk) await this.editor.load(doc.doc_id, chunk.chunk_id, true);
    } catch (e) { if (this.alive()) this.failed(e); }
    finally { this.refreshing = false; }
  }
  async search() { this.s.offset.value = 0; await this.load(); }
  /** @param {number} delta */
  async page(delta) { this.s.offset.value = Math.max(0, this.s.offset.value + delta * LIMIT); await this.load(); }
  /** @param {number} delta */
  async chunkPage(delta) { this.s.chunkOffset.value = Math.max(0, this.s.chunkOffset.value + delta * LIMIT); await this.loadChunks(); }
  /** @param {Doc} doc @param {string} [chunkId] */
  async select(doc, chunkId = '') {
    if (!this.editor.canLeave()) return;
    this.s.selectedDoc.value = doc; this.s.chunkOffset.value = 0; this.editor.clear();
    this.s.chunks.value = []; this.s.chunkTotal.value = 0;
    await this.loadChunks();
    if (!this.alive() || this.s.selectedDoc.value?.doc_id !== doc.doc_id) return;
    const id = chunkId || this.s.chunks.value[0]?.chunk_id;
    if (id) {
      const chunk = await this.editor.load(doc.doc_id, id);
      if (chunk && chunk.ordinal >= LIMIT) {
        this.s.chunkOffset.value = Math.floor(chunk.ordinal / LIMIT) * LIMIT; await this.loadChunks();
      }
    }
  }
  async loadChunks() {
    const doc = this.s.selectedDoc.value;
    if (!doc || !doc.version) { this.s.chunks.value = []; this.s.chunkTotal.value = 0; return; }
    const offset = this.s.chunkOffset.value;
    try {
      const page = await fetchChunks(doc.doc_id, offset);
      if (!this.alive() || this.s.selectedDoc.value?.doc_id !== doc.doc_id || this.s.chunkOffset.value !== offset) return;
      this.s.chunks.value = page.items; this.s.chunkTotal.value = page.total;
    } catch (e) { if (this.alive()) this.failed(e); }
  }
  /** @param {Chunk} chunk */
  async selectChunk(chunk) { if (this.editor.canLeave()) await this.editor.load(chunk.doc_id, chunk.chunk_id); }
  async openTarget() {
    const target = this.props.target;
    if (!target || !this.editor.canLeave()) return;
    try {
      const doc = await fetchDocument(target.doc_id);
      if (this.alive() && this.props.target === target) await this.select(doc, target.chunk_id);
    } catch (e) { if (this.alive()) this.failed(e); }
  }
  /** @param {'reparse' | 'delete'} action */
  ask(action) {
    const doc = this.s.selectedDoc.value;
    if (!doc || !this.editor.canLeave()) return;
    const reparse = action === 'reparse';
    this.s.confirmation.value = {
      title: reparse ? (doc.source_available ? T.documents.reparse : T.documents.rechunk) : T.documents.delete,
      subject: doc.title, body: reparse ? (doc.source_available ? T.documents.reparseBody : T.documents.rechunkBody) : T.documents.deleteBody,
      action: () => this.mutate(doc, action),
    };
  }
  /** @param {Doc} doc @param {'reparse' | 'delete'} action */
  async mutate(doc, action) {
    try {
      if (action === 'reparse') await reparseDocument(doc, this.props.scope);
      else await deleteDocument(doc.doc_id);
    } catch (e) {
      if (action !== 'delete' || !(e instanceof ApiError) || e.status !== 503) throw e;
      this.s.docNotice.value = T.documents.deletePending; await this.refresh(); return;
    }
    if (!this.alive()) return;
    this.s.docNotice.value = action === 'reparse' ? T.documents.reparsing : T.documents.deleted;
    if (action === 'delete') { this.s.selectedDoc.value = null; this.editor.clear(); }
    await this.refresh();
  }
  poll() {
    const doc = this.s.selectedDoc.value;
    if (this.s.loading.value || this.editor.s.saving.value || document.visibilityState !== 'visible') return;
    if (pending(doc) || this.s.documents.value.some(pending)) this.refresh();
  }
}
/** @param {Props} props */
export function useDocuments(props) {
  const controller = new Documents(props, useViewLifetime());
  const editor = controller.editor;
  let timer = 0;
  /** @param {BeforeUnloadEvent} event */
  function beforeUnload(event) { if (editor.s.dirty.value) { event.preventDefault(); event.returnValue = ''; } }
  onMounted(() => {
    controller.load(); controller.openTarget();
    timer = window.setInterval(() => controller.poll(), UiPolicy.POLL_INTERVAL_MS);
    window.addEventListener('beforeunload', beforeUnload);
  });
  onUnmounted(() => { clearInterval(timer); window.removeEventListener('beforeunload', beforeUnload); });
  watch(() => props.target, () => controller.openTarget());
  return {
    ...controller.s, ...editor.s, T, fmt, Capability, LIMIT, abilities: props.abilities,
    refresh: () => controller.refresh(), search: () => controller.search(),
    page: controller.page.bind(controller), chunkPage: controller.chunkPage.bind(controller),
    select: controller.select.bind(controller), selectChunk: controller.selectChunk.bind(controller), ask: controller.ask.bind(controller),
    save: () => editor.save(), reset: () => editor.reset(), reload: () => editor.reload(),
    /** @param {string} state */
    stateText: state => /** @type {Record<string, string>} */ (T.documents.states)[state] || state,
  };
}
