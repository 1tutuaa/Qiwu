"""向量适配：Embedding、Qdrant 建库、版本过滤与候选召回。"""
import asyncio
import hashlib
import json
from urllib.parse import urlsplit
from openai import AsyncOpenAI
from qdrant_client import AsyncQdrantClient, models
from .local_embedding import load_encoder
from .sync import sync_points


class VectorIndex:
    def __init__(self, config, passages, *, namespace="knowledge", payload_indexes=None):
        self.config = config
        self.passages = passages
        self.directory = "qdrant" if namespace == "knowledge" else "qdrant_products"
        self.mode = "keyword_fallback"
        self.degraded_reason = "embedding_not_configured"
        self.vector = None
        self.embedder = None
        self.local = None
        self.local_dir = config.local_embedding_dir or config.data_dir / "models" / "bge-small-zh-v1.5"
        self.has_local = all((self.local_dir / f).is_file() for f in ("model_quantized.onnx", "tokenizer.json"))
        self.embedding_source = "local_bge_small_zh_v1.5_75c43b0" if self.has_local else config.embedding_model
        self.namespace = namespace
        self.collection = None
        self.payload_indexes = payload_indexes or {}

    def _embedding_key(self):
        # 目录内容只影响各点的指纹。只有编码空间变化才换集合，避免混用不同模型的向量。
        if self.has_local:
            identity = ["local-bge-cls-l2-v1"]
            for name in ("model_quantized.onnx", "tokenizer.json"):
                with (self.local_dir / name).open("rb") as stream:
                    identity.append(hashlib.file_digest(stream, "sha256").hexdigest())
        else:
            identity = ["api-v1", self.config.embedding_url.rstrip("/"), self.config.embedding_model]
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
        return key

    async def start(self):
        c = self.config
        if not self.has_local and (not c.embedding_key or not c.embedding_model):
            return
        c.data_dir.mkdir(parents=True, exist_ok=True)
        self.mode = "keyword_fallback"
        try:
            model_key = await asyncio.to_thread(self._embedding_key)
            self.collection = f"{c.qdrant_prefix}_{self.namespace}_{model_key}"
            if self.vector is None:
                if c.qdrant_url:
                    # 直连本机 Qdrant，避免系统代理把本地请求转发到外网。
                    local_host = urlsplit(c.qdrant_url).hostname in {"127.0.0.1", "localhost", "::1"}
                    self.vector = AsyncQdrantClient(url=c.qdrant_url, api_key=c.qdrant_api_key or None,
                                                    timeout=10, trust_env=not local_host)
                else:
                    self.vector = AsyncQdrantClient(path=str(c.data_dir / self.directory))
            if self.has_local:
                self.local = await asyncio.to_thread(load_encoder, self.local_dir, model_key)
            else:
                self.embedder = self.embedder or AsyncOpenAI(api_key=c.embedding_key, base_url=c.embedding_url, timeout=12, max_retries=0)
            # 只在整轮同步成功后开放向量检索；失败时使用本次源文件的关键词索引。
            deadline = max(65, len(self.passages)) if self.has_local else 65
            async with asyncio.timeout(deadline):
                # 本地模式仍能执行字段过滤，但没有服务端 payload 索引的加速能力。
                await sync_points(self.vector, self.collection, self.passages, self._encode,
                                  payload_indexes=self.payload_indexes if c.qdrant_url else None)
                if not self.passages:
                    self.degraded_reason = "empty_index"
                    return
                self.mode = "hybrid"
                self.degraded_reason = None
        except Exception as error:
            self.mode = "keyword_fallback"
            # 仅保留状态码/类型，不把供应商响应、地址或凭据写入健康信息。
            status = getattr(error, "status_code", None)
            self.degraded_reason = (
                f"embedding_http_{status}" if status else type(error).__name__
            )

    async def close(self):
        if self.vector:
            await self.vector.close()
        if self.embedder:
            await self.embedder.close()

    async def _encode(self, texts, *, query=False):
        if self.local is not None:
            return await self.local.encode(texts, query=query)
        response = await self.embedder.embeddings.create(
            model=self.config.embedding_model, input=texts
        )
        ordered = sorted(response.data, key=lambda item: item.index)
        if [x.index for x in ordered] != list(range(len(texts))):
            raise ValueError("embedding 返回数量不符")
        return [x.embedding for x in ordered]

    async def search(self, query, category, policy_version, *, query_filter=None, limit=12):
        vector, = await self._encode([query], query=True)
        filters = [
            models.FieldCondition(
                key="versions", match=models.MatchValue(value=policy_version)
            )
        ]
        if category != "ALL":
            filters.append(
                models.FieldCondition(
                    key="category",
                    match=models.MatchAny(any=["ALL", category]),
                )
            )
        # 商品传入完整字段条件；知识检索继续使用上面的版本和类别条件。
        # 不支持按合格 SKU 展开长名单，防止再次引入本地逐条匹配的开销。
        result = await self.vector.query_points(
            self.collection,
            query=vector,
            query_filter=query_filter if query_filter is not None else models.Filter(must=filters),
            limit=limit,
        )
        return result.points
