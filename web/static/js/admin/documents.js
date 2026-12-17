// @ts-check
/** Shared document list and revision-aware chunk editor, mounted in both entry points. */
import { useDocuments } from '../knowledge/use_documents.js';
import DocumentConfirm from '../knowledge/confirm.js';

export default {
  name: 'DocumentBrowser', components: { DocumentConfirm }, emits: ['import'],
  props: { abilities: { type: Object, required: true }, scope: { type: String, required: true }, target: { type: Object, default: null } },
  setup: useDocuments,
  template: `
<section class="documents" :aria-label="T.documents.title" :aria-busy="loading">
  <form class="doc-toolbar" @submit.prevent="search">
    <label class="sr-only" for="doc-search">{{ T.documents.search }}</label>
    <input id="doc-search" class="input doc-search" v-model="query" maxlength="200" :placeholder="T.documents.search">
    <label class="sr-only" for="doc-filter">{{ T.documents.status }}</label>
    <select id="doc-filter" class="select" v-model="filter" @change="search"><option value="">{{ T.documents.all }}</option>
      <option v-for="state in T.documents.filters" :key="state" :value="state">{{ stateText(state) }}</option></select>
    <button type="submit" class="btn btn--secondary" :disabled="loading">{{ T.common.search }}</button>
    <button type="button" class="btn btn--ghost" @click="refresh" :disabled="loading">{{ T.documents.refresh }}</button>
    <button type="button" class="btn btn--primary" @click="$emit('import')">{{ T.documents.import }}</button>
  </form>
  <p v-if="listError" class="row-error" role="alert">{{ listError }}</p>
  <p v-if="listStale" class="notice" role="status">{{ T.documents.stale }}</p>
  <p v-if="docNotice" class="notice" role="status">{{ docNotice }}</p>
  <div class="doc-list-head"><h2>{{ T.documents.title }}</h2><span class="hint">{{ fmt(T.documents.total, { n: total }) }}</span></div>
  <p v-if="loading && !documents.length" role="status">{{ T.documents.loading }}</p>
  <p v-else-if="!documents.length" class="doc-empty">{{ query || filter ? T.documents.noMatch : T.documents.empty }}</p>
  <div v-else class="data-table-wrap doc-list-scroll" tabindex="0" :aria-label="T.documents.title">
    <table class="data-table doc-table"><thead><tr><th>{{ T.documents.name }}</th><th>{{ T.documents.parse }}</th><th class="num">{{ T.documents.chunks }}</th>
      <th v-for="(name, key) in T.retrieval.channels" :key="key">{{ name }}</th><th class="num">{{ T.documents.version }}</th></tr></thead>
      <tbody><tr v-for="d in documents" :key="d.doc_id" :class="{ 'row--on': selectedDoc?.doc_id === d.doc_id }">
        <td><button type="button" class="doc-name" @click="select(d)" :aria-pressed="selectedDoc?.doc_id === d.doc_id">{{ d.title }}</button><span class="doc-source">{{ d.source || '—' }}</span></td>
        <td><span class="doc-status" :data-state="d.parse.state" :title="d.parse.error">{{ stateText(d.parse.state) }}</span></td>
        <td class="num">{{ d.chunks.enabled }} / {{ d.chunks.total }}</td>
        <td v-for="(_, key) in T.retrieval.channels" :key="key"><span class="doc-status" :data-state="d.indexes[key]?.state" :title="d.indexes[key]?.error">{{ stateText(d.indexes[key]?.state || 'unavailable') }}</span></td>
        <td class="num">{{ d.version }}</td></tr></tbody></table>
  </div>
  <div v-if="total > LIMIT" class="doc-paging"><span class="num">{{ offset + 1 }}–{{ Math.min(offset + LIMIT, total) }} / {{ total }}</span>
    <button type="button" class="btn btn--ghost btn--sm" :disabled="loading || offset === 0" @click="page(-1)">{{ T.knowledge.prev }}</button>
    <button type="button" class="btn btn--ghost btn--sm" :disabled="loading || offset + LIMIT >= total" @click="page(1)">{{ T.knowledge.next }}</button></div>
  <section v-if="selectedDoc" class="doc-detail" :aria-label="selectedDoc.title">
    <header class="doc-detail-head"><h2>{{ selectedDoc.title }}</h2><span class="hint">{{ T.documents.version }} {{ selectedDoc.version }}</span>
      <div class="doc-actions"><button v-if="abilities[Capability.DOCUMENT_REPARSE]" type="button" class="btn btn--secondary btn--sm" @click="ask('reparse')" :disabled="!selectedDoc.version || !!selectedDoc.pending">{{ selectedDoc.source_available ? T.documents.reparse : T.documents.rechunk }}</button>
        <button v-if="abilities[Capability.CHUNK_MUTATIONS]" type="button" class="btn btn--ghost btn--sm doc-danger" @click="ask('delete')" :disabled="!selectedDoc.version || !!selectedDoc.pending">{{ T.documents.delete }}</button></div></header>
    <p v-if="selectedDoc.pending" class="notice" role="status">{{ T.documents.mutationPending }}</p>
    <p v-if="selectedDoc.parse.error" class="row-error" role="alert">{{ selectedDoc.parse.error }}</p>
    <div class="doc-workspace">
      <nav class="chunk-list" :aria-label="T.documents.chunks"><h3>{{ T.documents.chunks }} <span class="hint num">{{ chunkTotal }}</span></h3>
        <p v-if="!chunks.length" class="hint">{{ T.documents.noChunks }}</p>
        <button v-for="c in chunks" :key="c.chunk_id" type="button" class="chunk-pick" :class="{ 'chunk-pick--on': chunk?.chunk_id === c.chunk_id }" :aria-pressed="chunk?.chunk_id === c.chunk_id" @click="selectChunk(c)">
          <span class="chunk-pick__label">{{ fmt(T.documents.chunk, { n: c.ordinal + 1 }) }}<span v-if="!c.enabled" class="hint"> · {{ T.documents.disabled }}</span></span>
          <span class="chunk-pick__path">{{ c.breadcrumb.join(' / ') || c.text_preview }}</span></button>
        <div v-if="chunkTotal > LIMIT" class="doc-paging"><button type="button" class="btn btn--ghost btn--sm" @click="chunkPage(-1)" :disabled="chunkOffset === 0">{{ T.knowledge.prev }}</button>
          <button type="button" class="btn btn--ghost btn--sm" @click="chunkPage(1)" :disabled="chunkOffset + LIMIT >= chunkTotal">{{ T.knowledge.next }}</button></div>
      </nav>
      <div class="chunk-editor" :aria-busy="chunkLoading || saving">
        <div class="doc-editor-head"><h3>{{ T.documents.chunkTitle }}</h3><span v-if="chunk" class="hint">{{ fmt(T.documents.revision, { n: chunk.revision }) }} · {{ fmt(T.documents.tokens, { n: chunk.token_count }) }}</span></div>
        <p v-if="chunkLoading" class="hint" role="status">{{ T.documents.loadChunk }}</p>
        <p v-if="editorError" class="row-error" role="alert">{{ editorError }}</p>
        <p v-if="notice" class="notice" role="status">{{ notice }}</p>
        <template v-if="chunk">
          <p v-if="chunk.breadcrumb.length" class="doc-breadcrumb">{{ chunk.breadcrumb.join(' / ') }}</p>
          <label class="sr-only" for="chunk-text">{{ T.documents.chunkText }}</label>
          <textarea id="chunk-text" class="input chunk-text" v-model="draft" :readonly="!abilities[Capability.CHUNK_MUTATIONS]" :disabled="saving || chunkLoading" :aria-invalid="conflict" maxlength="200000"></textarea>
          <div class="doc-editor-controls"><label class="chunk-enable"><input type="checkbox" v-model="enabled" :disabled="saving || chunkLoading || !abilities[Capability.CHUNK_MUTATIONS]">{{ T.documents.enabled }}</label>
            <span v-if="dirty" class="hint">{{ T.documents.unsaved }}</span><span class="doc-actions">
              <button v-if="dirty" type="button" class="btn btn--ghost" @click="reset" :disabled="saving">{{ T.documents.reset }}</button>
              <button v-if="conflict" type="button" class="btn btn--secondary" @click="reload">{{ T.documents.reload }}</button>
              <button v-if="abilities[Capability.CHUNK_MUTATIONS]" type="button" class="btn btn--primary" @click="save" :disabled="!dirty || saving || chunkLoading || conflict || !!selectedDoc.pending">{{ saving ? T.documents.saving : T.documents.save }}</button></span></div>
          <dl class="doc-stages"><div v-for="(name, key) in T.retrieval.channels" :key="key"><dt>{{ name }}</dt><dd class="doc-status" :data-state="chunk.stages[key]?.state">{{ stateText(chunk.stages[key]?.state || 'unavailable') }}<span v-if="chunk.stages[key]?.error" class="doc-stage-error">{{ chunk.stages[key].error }}</span></dd></div></dl>
        </template>
      </div>
    </div>
  </section>
  <document-confirm v-if="confirmation" :request="confirmation" @close="confirmation = null"></document-confirm>
</section>`,
};
