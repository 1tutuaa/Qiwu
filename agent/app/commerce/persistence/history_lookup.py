"""在已压缩的对话原文中做 SQLite 字面匹配，复用现有归档，无需另建索引或回填。"""
import json

from ..errors import BusinessError

EXCERPT_CHARS = 600


def find_history_match(db, owner, session, query):
    # 买家/会话内基于 instr 精确匹配并取最近一条，仅展开真实对话归档，
    # 不搜摘要、工具入参或回查工具自己的返回，避免刚才输入的查询词变成“历史证据”。
    # 若旧工具结果在图中被缩短，沿该消息的已保存引用搜索同一会话的完整业务结果。
    match = db.execute("""
        SELECT archive.id AS archive_id, CAST(msg.key AS INTEGER) AS position, original.id AS tool_ref,
               json_extract(msg.value, '$.type') AS role
        FROM tool_evidence AS archive
        JOIN json_each(archive.payload, '$.messages') AS msg
        LEFT JOIN tool_evidence AS original
          ON json_extract(msg.value, '$.type') = 'tool'
         AND original.owner = archive.owner AND original.session = archive.session
         AND original.id = json_extract(msg.value, '$.data.artifact.evidence_ref')
        WHERE archive.owner = ? AND archive.session = ?
          AND json_type(archive.payload, '$.previous_ref') IS NOT NULL
          AND json_type(archive.payload, '$.messages') = 'array'
          AND json_extract(msg.value, '$.type') IN ('human', 'ai', 'tool')
          AND (original.id IS NOT NULL OR json_type(msg.value, '$.data.content') = 'text')
          AND COALESCE(json_extract(msg.value, '$.data.name'), '') NOT IN ('search_history','read_tool_evidence')
          AND instr(COALESCE(original.payload, json_extract(msg.value, '$.data.content')), ?) > 0
        ORDER BY archive.rowid DESC, CAST(msg.key AS INTEGER) DESC LIMIT 1
    """, (owner, session, query)).fetchone()
    if match is not None:
        return match
    # 刚查询过的原始工具证据可能已经落盘，但该轮还未进入聊天归档。仅在原话无命中时
    # 查这些记录，排除归档本身、历史回查的结果及错误信封，不把“曾搜过这个词”当作依据。
    return db.execute("""
        SELECT NULL AS archive_id, NULL AS position, id AS tool_ref, 'tool' AS role
        FROM tool_evidence
        WHERE owner = ? AND session = ?
          AND json_type(payload, '$.messages') IS NULL AND json_type(payload, '$.matches') IS NULL
          AND json_type(payload, '$.evidence_ref') IS NULL AND json_type(payload, '$.error') IS NULL
          AND instr(payload, ?) > 0
        ORDER BY rowid DESC LIMIT 1
    """, (owner, session, query)).fetchone()


def turn_text(payload, position):
    """定位原消息并带上同一问答的上下文。返回命中消息正文的起点，供截取与续页共用。"""
    archive = json.loads(payload)
    messages = archive.get("messages") if isinstance(archive, dict) and "previous_ref" in archive else None
    if not isinstance(messages, list) or not 0 <= position < len(messages):
        raise BusinessError("EVIDENCE_NOT_FOUND", "归档中没有这条历史消息")
    anchor = messages[position]
    if anchor["type"] == "tool":
        return anchor["data"]["content"], 0
    start = position
    while start > 0 and messages[start]["type"] != "human":
        start -= 1
    end = position + 1
    while end < len(messages) and messages[end]["type"] != "human":
        end += 1

    parts, length, anchor_offset = [], 0, 0
    for i in range(start, end):
        msg = messages[i]
        content = msg["data"]["content"]
        if msg["type"] not in {"human", "ai"} or not isinstance(content, str) or not content:
            continue
        prefix = "买家：" if msg["type"] == "human" else "导购："
        if i == position:
            anchor_offset = length + len(prefix)
        parts.append(prefix + content)
        length += len(prefix) + len(content) + 1
    return "\n".join(parts), anchor_offset


def excerpt(text, match_at, ref):
    # 只送关键词前最多 160 字起的一小段。游标按 Unicode 字符计，和 read_tool_evidence 一致。
    start = max(0, match_at - 160)
    end = min(len(text), start + EXCERPT_CHARS)
    return {"evidence_ref": ref, "excerpt": text[start:end], "offset": start,
            "next_offset": end if end < len(text) else None}
