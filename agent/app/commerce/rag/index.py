"""检索编排：版本/类型过滤、BM25 与向量 RRF 融合、证据和降级结果。"""
from qdrant_client import models

from app.infrastructure.retrieval.bm25 import bm25_rank
from app.infrastructure.retrieval.vector import VectorIndex
from .documents import load_passages


def knowledge_filter(category: str, policy_version: str) -> models.Filter:
    conditions = [models.FieldCondition(key="versions", match=models.MatchValue(value=policy_version))]
    if category != "ALL":
        conditions.append(models.FieldCondition(key="category", match=models.MatchAny(any=["ALL", category])))
    return models.Filter(must=conditions)


class KnowledgeIndex:
    def __init__(self, config):
        model_dir = config.local_embedding_dir or config.data_dir / "models" / "bge-small-zh-v1.5"
        tokenizer = model_dir / "tokenizer.json" if (model_dir / "model_quantized.onnx").is_file() else None
        self.passages = load_passages(config.knowledge_dir, tokenizer)
        self.vector_index = VectorIndex(config, self.passages, namespace="knowledge", directory="qdrant")

    @property
    def mode(self):
        return self.vector_index.mode

    @property
    def degraded_reason(self):
        return self.vector_index.degraded_reason

    async def start(self):
        await self.vector_index.start()

    async def close(self):
        await self.vector_index.close()

    async def search(self, query, category="ALL", policy_version="shop-v1"):
        if policy_version not in {"shop-v1"}:
            return {
                "evidence": [],
                "unanswerable": True,
                "reason": "未收录该订单适用的规则版本",
            }
        candidates = [
            p
            for p in self.passages
            if policy_version in p.versions
            and (category == "ALL" or p.category in {"ALL", category})
        ]
        keyword = [p.product_id for _, p in bm25_rank(query, candidates)[:12]]
        ranks = {identifier: 1 / (60 + i) for i, identifier in enumerate(keyword, 1)}
        mode = "keyword_fallback"
        if self.mode == "hybrid":
            try:
                hits = await self.vector_index.search(query, query_filter=knowledge_filter(category, policy_version))
                for i, hit in enumerate(hits, 1):
                    # 起始阈值仅用于排除明显无关候选；不把相似度解释成答案正确概率。
                    if hit.score >= 0.45:
                        identifier = hit.payload["passage_id"]
                        ranks[identifier] = ranks.get(identifier, 0) + 1 / (60 + i)
                mode = "hybrid"
            except Exception:
                pass
        by_id = {p.product_id: p for p in candidates}
        selected = [
            by_id[k].evidence()
            for k in sorted(ranks, key=ranks.get, reverse=True)[:4]
            if k in by_id
        ]
        return {
            "evidence": selected,
            "retrieval_mode": mode,
            "policy_version": policy_version,
            "unanswerable": not selected,
            "notice": "只能依据适用条款解释；实时状态、金额及权限以 Java 接口为准。",
        }
