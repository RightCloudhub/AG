"""LightRAG aaebfe1: one native query_llm call, explicit providers and no replay."""

import asyncio
import json

from native_common import check_index, index_identity, load_corpus, version_info
from native_provider import Provider


class LightRAGBackend:
    name = "lightrag"

    def __init__(self):
        self.version, self.revision = version_info("lightrag-hku")
        self.loop = asyncio.new_event_loop()
        self.rag = None
        self.provider = None

    def prepare(self, request):
        from lightrag import LightRAG
        from lightrag.utils import EmbeddingFunc

        marker = check_index(request)
        self.config = request["config"]
        self.provider = Provider(self.config)
        self.mode = self.config["mode"]
        self.passages = load_corpus(request["corpus_path"])
        self.ids = {p["passage_id"] for p in self.passages}
        dimensions = self.config["models"]["embedding"]["dimensions"]
        init = dict(self.config.get("init") or {})
        init.update(
            working_dir=request["workdir"],
            llm_model_func=self.chat,
            embedding_func=EmbeddingFunc(
                embedding_dim=dimensions, max_token_size=8192, func=self.embed
            ),
            llm_model_name=self.config["models"]["generator"]["id"],
            enable_llm_cache=False,
            enable_llm_cache_for_entity_extract=False,
            llm_model_max_async=1,
            embedding_func_max_async=1,
        )
        self.rag = LightRAG(**init)
        self.loop.run_until_complete(self.rag.initialize_storages())
        if not request.get("load_only"):
            self.provider.begin(request, indexing=True)
            self.loop.run_until_complete(
                self.rag.ainsert(
                    [p["title"] + "\n" + p["text"] for p in self.passages],
                    ids=[p["passage_id"] for p in self.passages],
                    file_paths=[p["passage_id"] for p in self.passages],
                )
            )
            statuses = self.loop.run_until_complete(
                self.rag.doc_status.get_by_ids([p["passage_id"] for p in self.passages])
            )
            if len(statuses) != len(self.passages) or any(
                not row or row.get("status") != "processed" for row in statuses
            ):
                raise RuntimeError("LightRAG failed to prepare every permitted passage")
            marker.write_text(json.dumps(index_identity(request)), encoding="utf-8")
        return {"passages": len(self.passages), "usage": None}

    async def chat(self, prompt, system_prompt=None, history_messages=None, **kwargs):
        messages = [{"role": "system", "content": system_prompt}] if system_prompt else []
        messages += list(history_messages or []) + [{"role": "user", "content": prompt}]
        role = "extraction" if self.provider.indexing else "generator"
        data = await asyncio.to_thread(self.provider.chat, messages, role=role, **kwargs)
        return data["choices"][0]["message"]["content"]

    async def embed(self, texts, **kwargs):
        import numpy as np

        return np.asarray(await asyncio.to_thread(self.provider.embed, texts))

    def answer(self, request):
        from lightrag import QueryParam

        self.provider.begin(request)
        param = QueryParam(
            mode=self.mode,
            top_k=request["top_k"],
            chunk_top_k=request["top_k"],
            stream=False,
            enable_rerank=False,
            max_total_tokens=self.config["max_context_tokens"],
        )
        result = self.loop.run_until_complete(self.rag.aquery_llm(request["question"], param))
        content = (result.get("llm_response") or {}).get("content")
        if content is None:
            raise RuntimeError(result.get("message", "native query failed"))
        context = [
            {"passage_id": row["file_path"], "text": row.get("content", "")}
            for row in result.get("data", {}).get("chunks", [])
        ]
        # The public structured API exposes final context, not the complete pre-truncation ranking.
        return {
            "prediction": content,
            "retrieved": None,
            "context": context,
            "usage": self.provider.usage(),
            "score": None,
            "seed_control": "provider"
            if self.config["models"]["generator"].get("supports_seed")
            else "independent_repeat",
        }

    def close(self):
        if self.rag is not None:
            self.loop.run_until_complete(self.rag.finalize_storages())
        self.loop.close()
