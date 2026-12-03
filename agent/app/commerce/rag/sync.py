"""商品与知识条款共用的增量同步：基于稳定点 ID、文本指纹与逐批提交。"""
import hashlib
import math
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import models


async def ensure_payload_indexes(client, collection, indexes):
    """仅补缺失索引；新集合在首批写入前建好，旧集合启动时自动补齐。"""
    if not indexes:
        return
    schema = (await client.get_collection(collection)).payload_schema
    for field, kind in indexes.items():
        if field not in schema:
            await client.create_payload_index(collection, field_name=field, field_schema=kind, wait=True)
        elif schema[field].data_type != kind:
            raise ValueError(f"索引字段类型不一致：{field}")


async def sync_points(client, collection, documents, encode, *, payload_indexes=None):
    exists = await client.collection_exists(collection)
    existing = {}
    dimension = None
    if exists:
        config = (await client.get_collection(collection)).config.params.vectors
        if not isinstance(config, models.VectorParams) or config.distance != models.Distance.COSINE:
            raise ValueError("已有向量集合配置不一致")
        dimension = config.size
        await ensure_payload_indexes(client, collection, payload_indexes)
        offset = None
        while True:
            rows, offset = await client.scroll(collection, limit=256, offset=offset,
                                              with_payload=True, with_vectors=False)
            existing.update((str(row.id), row.payload or {}) for row in rows)
            if offset is None:
                break

    pending = []
    for doc in documents:
        point = str(uuid5(NAMESPACE_URL, doc.product_id))
        text = doc.searchable_text()
        # 文本指纹决定是否重编码；类别、容量等筛选属性独立随 payload 同步。
        # 当前商品文本包含参考价，价格变化也会按原有规则触发重编码。
        payload = {**doc.index_payload(), "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
        previous = existing.pop(point, {})
        if previous.get("text_sha256") != payload["text_sha256"]:
            pending.append((point, text, payload))
        elif previous != payload:
            # 旧商品点缺价格/类型等字段时也会走这里补齐，不把旧点留成无法过滤的状态。
            await client.overwrite_payload(collection, payload=payload, points=[point], wait=True)

    for start in range(0, len(pending), 10):
        batch = pending[start:start + 10]
        vectors = await encode([text for _, text, _ in batch])
        if len(vectors) != len(batch) or not len(vectors[0]):
            raise ValueError("embedding 批次返回数量或维度不符")
        dimension = dimension or len(vectors[0])
        if any(len(v) != dimension or not all(math.isfinite(x) for x in v) for v in vectors):
            raise ValueError("embedding 返回了不一致的维度或非有限值")
        if not exists:
            await client.create_collection(collection, vectors_config=models.VectorParams(
                size=dimension, distance=models.Distance.COSINE))
            exists = True
            await ensure_payload_indexes(client, collection, payload_indexes)
        points = [models.PointStruct(id=point, vector=vector, payload=payload)
                  for (point, _, payload), vector in zip(batch, vectors, strict=True)]
        # 先写完当前批再算下一批。中途失败后，已写点的指纹可用于断点续建。
        await client.upsert(collection, points=points, wait=True)

    # 此集合由当前命名空间和模型独占。所有新数据写成功后才清理消失的条款、拆短后的尾块或下架 SKU。
    stale = list(existing)
    for start in range(0, len(stale), 256):
        await client.delete(collection, points_selector=stale[start:start + 256], wait=True)
