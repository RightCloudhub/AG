// @ts-check
/** Native modal focus handling, with named consequences and inline command failures. */
import { ref, onMounted, onUnmounted } from '../../vendor/vue.esm-browser.prod.js';
import { text as T } from '../i18n.js';
/** @typedef {{title: string, subject: string, body: string, action: () => Promise<void>}} Confirmation */
export default {
  props: { request: { type: Object, required: true } }, emits: ['close'],
  /** @param {{request: Confirmation}} props @param {{emit: (name: string) => void}} ctx */
  setup(props, ctx) {
    /** @type {import('../../vendor/vue.esm-browser.prod.js').Ref<HTMLDialogElement | null>} */
    const dialog = ref(null);
    const busy = ref(false), error = ref('');
    const previous = document.activeElement;
    function close() { if (!busy.value) ctx.emit('close'); }
    async function submit() {
      if (busy.value) return;
      busy.value = true; error.value = '';
      try { await props.request.action(); ctx.emit('close'); }
      catch (e) { error.value = e instanceof Error ? e.message : String(e); }
      finally { busy.value = false; }
    }
    onMounted(() => dialog.value?.showModal());
    onUnmounted(() => { dialog.value?.close(); if (previous instanceof HTMLElement) previous.focus(); });
    return { dialog, busy, error, close, submit, T };
  },
  template: `<dialog ref="dialog" class="doc-confirm" aria-labelledby="doc-confirm-title" aria-describedby="doc-confirm-body" @cancel.prevent="close">
    <h2 id="doc-confirm-title">{{ request.title }}</h2><p class="doc-confirm__subject">{{ request.subject }}</p><p id="doc-confirm-body">{{ request.body }}</p>
    <p v-if="error" class="row-error" role="alert">{{ error }}</p>
    <div class="doc-actions"><button type="button" class="btn btn--secondary" autofocus @click="close" :disabled="busy">{{ T.documents.cancel }}</button>
      <button type="button" class="btn btn--danger" @click="submit" :disabled="busy">{{ busy ? T.documents.saving : T.documents.confirm }}</button></div>
  </dialog>`,
};
