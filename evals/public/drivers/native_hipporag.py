"""HippoRAG d5c8329: native PPR/QA with injected metered providers and no replay."""

import json

from native_common import check_index, index_identity, load_corpus, version_info
from native_provider import Provider


class NativeLLM:
    def __init__(self, provider, role):
        self.provider, self.role = provider, role

    def infer(self, messages, **kwargs):
        data = self.provider.chat(messages, role=self.role, **kwargs)
        return (
            data["choices"][0]["message"]["content"],
            {**data.get("usage", {}), "finish_reason": data["choices"][0].get("finish_reason")},
            False,
        )


class NativeEmbedding:
    query_instruction_mode = "ignored"

    def __init__(self, provider):
        self.provider = provider

    def batch_encode(self, texts, **kwargs):
        import numpy as np

        scalar = isinstance(texts, str)
        texts = [texts] if scalar else texts
        vectors = []
        for start in range(0, len(texts), 64):
            vectors.extend(
                self.provider.embed(
                    [t.replace("\n", " ") or " " for t in texts[start : start + 64]]
                )
            )
        result = np.asarray(vectors, dtype=np.float32)
        if kwargs.get("norm", True) and result.size:
            result /= np.maximum(np.linalg.norm(result, axis=-1, keepdims=True), 1e-12)
        return result[0] if scalar else result


class HippoRAG2Backend:
    name = "hipporag2"

    def __init__(self):
        self.version, self.revision = version_info("hipporag")
        self.rag = None
        self.provider = None

    def prepare(self, request):
        from hipporag import HippoRAG
        from hipporag.utils.config_utils import BaseConfig

        marker = check_index(request)
        self.config = request["config"]
        self.provider = Provider(self.config)
        passages = load_corpus(request["corpus_path"])
        models = self.config["models"]
        cfg = dict(self.config.get("init") or {})
        cfg.update(
            save_dir=request["workdir"],
            llm_name=models["generator"]["id"],
            embedding_model_name=models["embedding"]["id"],
            qa_top_k=self.config["top_k"],
            retrieval_top_k=self.config["candidate_pool"],
            dataset=self.config["dataset"],
            max_retry_attempts=0,
        )
        self.rag = HippoRAG(
            global_config=BaseConfig(**cfg),
            extraction_llm=NativeLLM(self.provider, "extraction"),
            qa_llm=NativeLLM(self.provider, "generator"),
            embedding_model=NativeEmbedding(self.provider),
            index_identity=json.dumps(index_identity(request), sort_keys=True),
        )
        if not request.get("load_only"):
            self.provider.begin(request, indexing=True)
            self.rag.index(docs=[p["title"] + "\n" + p["text"] for p in passages])
            if len(self.rag.chunk_embedding_store.get_all_ids()) != len(passages):
                raise RuntimeError("HippoRAG prepared passage count differs from the corpus")
            marker.write_text(json.dumps(index_identity(request)), encoding="utf-8")
        return {"passages": len(passages), "usage": None}

    def answer(self, request):
        self.provider.begin(request)
        self.rag.query_to_embedding = {"triple": {}, "passage": {}}
        solutions, raw, _metadata = self.rag.rag_qa(queries=[request["question"]])
        docs = list(solutions[0].docs)
        return {
            "prediction": raw[0],
            "retrieved": [{"text": d} for d in docs],
            "context": [{"text": d} for d in docs[: self.config["top_k"]]],
            "usage": self.provider.usage(),
            "score": None,
            "seed_control": "provider"
            if self.config["models"]["generator"].get("supports_seed")
            else "independent_repeat",
        }

    def close(self):
        if self.rag is not None:
            self.rag.close()
