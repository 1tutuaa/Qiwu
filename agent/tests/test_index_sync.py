"""切分边界和增量同步契约。使用临时源文件和真实的本地 Qdrant。"""
import pytest
from qdrant_client import AsyncQdrantClient

from app.commerce.rag.chunking import MAX_TOKENS, token_counter
from app.commerce.rag.documents import Passage, load_passages
from app.infrastructure.retrieval.sync import sync_points


def test_plain_body_preamble_and_fenced_headings(tmp_path):
    (tmp_path / "notice.md").write_text("整篇没有标题。", encoding="utf-8")
    (tmp_path / "rules.md").write_text(
        "---\ntitle: 规则\ncategory: ALL\nversions: [shop-v1]\n---\n"
        "全篇适用。\n## 取消 {#cancel}\n满足条件可取消。\n```md\n## 代码中的例子\n```", encoding="utf-8")
    rows = {p.product_id: p for p in load_passages(tmp_path)}
    assert set(rows) == {"notice:@intro", "rules:@intro", "rules:cancel"}
    assert rows["notice:@intro"].text == "整篇没有标题。"
    assert rows["rules:@intro"].text == "全篇适用。"
    assert rows["rules:cancel"].section == "取消" and "## 代码中的例子" in rows["rules:cancel"].text


def test_long_clauses_keep_endings_context_and_stable_parent(tmp_path):
    body = "".join(f"第{i}项有单独的条件。\n" for i in range(100)) + "尾部例外条款。"
    path = tmp_path / "rules.md"
    path.write_text(f"## 取消 {{#cancel}}\n{body}", encoding="utf-8")
    rows = load_passages(tmp_path)
    assert len(rows) > 1 and rows[0].product_id == "rules:cancel"
    assert {row.evidence()["clause_id"] for row in rows} == {"rules:cancel"}
    assert len({row.product_id for row in rows}) == len(rows)
    count = token_counter(None)
    covered = 0
    for row in rows:
        assert count(row.searchable_text()) <= MAX_TOKENS
        start = body.index(row.text)
        assert start <= covered < start + len(row.text)
        covered = start + len(row.text)
    assert covered == len(body)
    path.write_text(f"## 新规则\n新增。\n## 改过标题 {{#cancel}}\n{body}", encoding="utf-8")
    assert load_passages(tmp_path)[1].product_id == rows[0].product_id


def test_unanchored_heading_survives_reorder_and_ambiguous_key_fails(tmp_path):
    path = tmp_path / "policy.md"
    path.write_text("## 付款\n原文", encoding="utf-8")
    identifier = load_passages(tmp_path)[0].product_id
    path.write_text("## 新规则\n新文\n## 付款\n修改后的原文", encoding="utf-8")
    assert load_passages(tmp_path)[1].product_id == identifier
    path.write_text("## 付款\n原文\n## 另一个标题 {#付款}\n另一段", encoding="utf-8")
    with pytest.raises(ValueError, match="重复条款"):
        load_passages(tmp_path)
    with pytest.raises(ValueError, match="知识目录不存在"):
        load_passages(tmp_path / "missing")


@pytest.mark.asyncio
async def test_retry_reuses_committed_batches_then_updates_metadata_and_removes_stale(tmp_path):
    rows = [Passage(str(i), "规则", "条款", f"正文{i}", "ALL", ["v1"], "a.md", str(i)) for i in range(12)]
    encoded = []

    async def encode(texts):
        encoded.extend(texts)
        return [[float(len(text)), 1.0] for text in texts]

    async def fail_at_second_batch(texts):
        if encoded:
            raise RuntimeError("第二批服务不可用")
        return await encode(texts)

    client = AsyncQdrantClient(path=str(tmp_path / "qdrant"))
    try:
        with pytest.raises(RuntimeError, match="第二批"):
            await sync_points(client, "test", rows, fail_at_second_batch)
        assert len(encoded) == 10 and (await client.count("test")).count == 10
        encoded.clear()
        await sync_points(client, "test", rows, encode)
        assert encoded == [p.searchable_text() for p in rows[10:]]
        encoded.clear()
        rows[0].versions = ["v2"]
        await sync_points(client, "test", rows[:-1], encode)
        stored, _ = await client.scroll("test", limit=20, with_vectors=False)
        by_id = {row.payload["passage_id"]: row.payload for row in stored}
        assert not encoded and len(stored) == 11 and "11" not in by_id
        assert by_id["0"]["versions"] == ["v2"]
        await sync_points(client, "test", [], encode)
        assert not encoded and (await client.count("test")).count == 0
    finally:
        await client.close()
