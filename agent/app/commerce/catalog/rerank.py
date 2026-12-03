"""商品精排适配器，支持两种 HTTP 协议；超时或结果缺项时回退保留原召回顺序。"""
import math

import httpx


class ProductReranker:
    def __init__(self, config):
        self.url = config.reranker_url.rstrip("/")
        if not self.url.endswith(("/rerank", "/reranker", "/reranks", "/text-rerank")):
            self.url += "/rerank"
        self.model = config.reranker_model
        self.protocol = config.reranker_protocol
        if self.protocol not in {"flat", "dashscope"}:
            raise ValueError("RERANKER_PROTOCOL 只支持 flat 和 dashscope")
        headers = {"Authorization": f"Bearer {config.reranker_key}"} if config.reranker_key else {}
        self.client = httpx.AsyncClient(timeout=6, headers=headers, follow_redirects=False)

    async def rank(self, query, candidates):
        documents = [doc.searchable_text() for doc in candidates]
        inputs = {"query": query, "documents": documents}
        if self.protocol == "dashscope":
            body = {"model": self.model, "input": inputs, "parameters": {"top_n": len(documents)}}
        else:
            body = {"model": self.model, **inputs, "top_n": len(documents)}
        response = await self.client.post(self.url, json=body)
        response.raise_for_status()
        payload = response.json()
        if payload.get("success") is False or payload.get("error") or payload.get("code"):
            raise ValueError("精排服务返回业务错误")
        results = (payload["output"] if self.protocol == "dashscope" else payload)["results"]
        # 用服务返回的 index 对回原 SKU。拒绝缺项、重复或非有限分数，不能默默丢商品。
        scores = {}
        for item in results:
            index, score = item["index"], item["relevance_score"]
            if type(index) is not int or type(score) not in (float, int) or not math.isfinite(score):
                raise ValueError("精排返回无效索引或分数")
            if index in scores:
                raise ValueError("精排返回重复索引")
            scores[index] = score
        if set(scores) != set(range(len(candidates))):
            raise ValueError("精排没有覆盖全部候选")
        return [candidates[i] for i in sorted(scores, key=lambda i: (-scores[i], i))]

    async def close(self):
        await self.client.aclose()
