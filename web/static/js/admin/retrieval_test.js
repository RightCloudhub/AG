// @ts-check
/** Retrieval tester (plan U-03): each channel's hits side by side, then RRF and rerank with rank changes. */
import { ref } from '../../vendor/vue.esm-browser.prod.js';
import { postRetrievalTest } from '../api.js';
import { RetrievalRerank, UiPolicy } from '../contracts.js';
import { text as T, fmt } from '../i18n.js';
import { channelNote, rankDelta, rankDeltaText, rerankNote, scoreText } from '../knowledge/retrieval_model.js';
import { useViewLifetime } from '../view_lifetime.js';

/** @template T @typedef {import('../../vendor/vue.esm-browser.prod.js').Ref<T>} Ref */
/** @typedef {import('../responses.js').RetrievalRun} RetrievalRun */

export default {
  name: 'RetrievalTest',
  props: { canOpen: { type: Boolean, default: false } }, emits: ['open'],
  /** @param {{canOpen: boolean}} props @param {{emit: (event: string, target: object) => void}} ctx */
  setup(props, ctx) {
    const alive = useViewLifetime();
    const question = ref('');
    const topK = ref(UiPolicy.RETRIEVAL_TOP_K);
    const rerank = ref(RetrievalRerank.CONFIGURED);
    const running = ref(false);
    const error = ref('');
    const stale = ref(false);
    /** @type {Ref<RetrievalRun | null>} */
    const run = ref(null);
    /** @type {Ref<string>} */
    const selected = ref('');
    const channels = ref(['vector', 'fulltext', 'graph']), rrfK = ref(60), anchors = ref('');
    /** @type {Ref<RetrievalRun['channels'][number]['hits'][number] | null>} */
    const preview = ref(null);

    async function submit() {
      const q = question.value.trim();
      if (!q || running.value) return;
      running.value = true;
      error.value = '';
      stale.value = run.value !== null;
      try {
        const { data } = await postRetrievalTest({ question: q, top_k: topK.value, final_k: topK.value, rerank: rerank.value,
          channels: channels.value, rrf_k: rrfK.value, graph_anchors: anchors.value.split(/[,，]/).map(s => s.trim()).filter(Boolean) });
        if (!alive()) return;
        run.value = data;
        stale.value = data.stale;
      } catch (e) {
        if (alive()) error.value = fmt(T.retrieval.failed, { msg: e instanceof Error ? e.message : String(e) });
      } finally { if (alive()) running.value = false; }
    }
    /** @param {RetrievalRun['channels'][number]['hits'][number]} hit */
    function select(hit) {
      selected.value = hit.id; preview.value = hit;
      if (props.canOpen && hit.doc_id && hit.chunk_id) ctx.emit('open', { doc_id: hit.doc_id, chunk_id: hit.chunk_id });
    }

    return {
      question, topK, rerank, running, error, stale, run, selected, submit, select, channelNote, rerankNote,
      channels, rrfK, anchors, preview,
      rankDelta, rankDeltaText, scoreText, T, RetrievalRerank, UiPolicy,
    };
  },

  template: `
<section class="retrieval" :aria-label="T.retrieval.title" :aria-busy="running">
  <form class="retrieval__form" @submit.prevent="submit">
    <label class="sr-only" for="retrieval-q">{{ T.retrieval.question }}</label>
    <input id="retrieval-q" v-model="question" class="input retrieval__input" maxlength="2000" :placeholder="T.retrieval.placeholder">
    <label class="retrieval__option">{{ T.retrieval.topK }}<input v-model.number="topK" class="input retrieval__num" type="number" min="1" :max="UiPolicy.RETRIEVAL_MAX_TOP_K"></label>
    <label class="retrieval__option">{{ T.retrieval.rerank }}<select v-model="rerank" class="select">
      <option v-for="id in Object.values(RetrievalRerank)" :key="id" :value="id">{{ T.retrieval.rerankModes[id] }}</option></select></label>
    <button type="submit" class="btn btn--primary" :disabled="running || !question.trim() || !channels.length">{{ running ? T.retrieval.running : T.retrieval.run }}</button>
    <details class="retrieval__options"><summary>{{ T.retrieval.options }}</summary><div class="doc-toolbar">
      <label v-for="(name, key) in T.retrieval.channels" :key="key"><input type="checkbox" v-model="channels" :value="key"> {{ name }}</label>
      <label>{{ T.retrieval.rrfK }} <input class="input retrieval__num" type="number" v-model.number="rrfK" min="1" max="1000"></label>
      <label>{{ T.retrieval.anchors }}<input class="input" v-model="anchors"></label>
    </div></details>
  </form>
  <p v-if="error" class="row-error" role="alert"><ag-icon name="warning" :size="14"></ag-icon><span>{{ error }}</span></p>
  <div v-if="!run && !running && !error" class="empty-state empty-state--slot"><div class="empty-state__text">{{ T.retrieval.empty }}</div></div>
  <template v-if="run">
    <p v-if="stale" class="notice" role="status"><ag-icon name="info" :size="14"></ag-icon><span>{{ run.stale ? T.retrieval.indexChanged : T.retrieval.stale }}</span></p>
    <p class="hint">{{ T.retrieval.generation }} {{ run.index_generation || '—' }}<template v-if="run.rerank.model"> · {{ T.retrieval.model }} {{ run.rerank.model }}</template></p>
    <p v-if="run.hidden_by_visibility" class="hint">{{ T.retrieval.hidden }} {{ run.hidden_by_visibility }}</p>
    <div class="retrieval__channels">
      <section v-for="c in run.channels" :key="c.channel" class="retrieval__channel" :aria-label="T.retrieval.channels[c.channel] || c.channel">
        <header class="retrieval__head"><h3>{{ T.retrieval.channels[c.channel] || c.channel }}</h3><span class="hint num">{{ c.duration_ms.toFixed(0) }} ms</span></header>
        <p v-if="channelNote(c)" class="hint">{{ channelNote(c) }}<template v-if="c.error"> · {{ c.error }}</template></p>
        <ol class="retrieval__hits">
          <li v-for="h in c.hits" :key="h.id"><button type="button" class="retrieval__hit" :class="{ 'retrieval__hit--on': selected === h.id }" :aria-pressed="selected === h.id" @click="select(h)">
            <span class="num">{{ h.rank }}</span><span class="retrieval__preview">{{ h.preview }}</span><span class="num">{{ scoreText(h.score) }}</span></button></li>
        </ol>
      </section>
    </div>
    <h3 class="section-title">{{ T.retrieval.rrfTitle }}</h3>
    <div class="data-table-wrap" tabindex="0" :aria-label="T.retrieval.rrfTitle"><table class="data-table">
      <thead><tr><th class="num">{{ T.retrieval.rank }}</th><th>{{ T.retrieval.evidence }}</th><th>{{ T.retrieval.contributions }}</th><th class="num">{{ T.retrieval.rrfScore }}</th></tr></thead>
      <tbody><tr v-for="r in run.rrf" :key="r.id" :class="{ 'row--on': selected === r.id }">
        <td class="num">{{ r.rank }}</td><td class="cell-clip"><button type="button" class="doc-name" @click="select(r)">{{ r.preview }}</button></td>
        <td><span v-for="o in r.contributions" :key="o.channel" class="tag">{{ T.retrieval.channels[o.channel] || o.channel }} #{{ o.rank }}</span></td>
        <td class="num">{{ scoreText(r.rrf_score) }}</td></tr></tbody>
    </table></div>
    <h3 class="section-title">{{ T.retrieval.rerankTitle }}</h3>
    <p v-if="rerankNote(run)" class="hint">{{ rerankNote(run) }}</p>
    <div class="data-table-wrap" tabindex="0" :aria-label="T.retrieval.rerankTitle"><table class="data-table">
      <thead><tr><th class="num">{{ T.retrieval.rank }}</th><th class="num">{{ T.retrieval.change }}</th><th>{{ T.retrieval.evidence }}</th><th class="num">{{ T.retrieval.rerankScore }}</th></tr></thead>
      <tbody><tr v-for="r in run.rerank.results" :key="r.id" :class="{ 'row--on': selected === r.id }">
        <td class="num">{{ r.rank }}</td><td class="num">{{ rankDeltaText(r.input_rank, r.rank) }}</td><td class="cell-clip"><button type="button" class="doc-name" @click="select(r)">{{ r.preview }}</button></td>
        <td class="num">{{ scoreText(r.rerank_score) }}</td></tr></tbody>
    </table></div>
  </template>
  <aside v-if="preview && (!canOpen || !preview.doc_id || !preview.chunk_id)" class="retrieval__source">
    <h3>{{ T.retrieval.source }}</h3><p class="hint">{{ T.retrieval.sourceUnavailable }}</p><p>{{ preview.preview }}</p>
  </aside>
</section>`,
};
