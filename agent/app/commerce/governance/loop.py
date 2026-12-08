"""移植 Globex 的同参数同结果窗口；翻页或库存变化不会被判为重复取证。"""
import hashlib
import json

from ..integrations.tavily import web_observation_facts


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def observe(history, tool, arguments, result, threshold=3, window=6, *, evidence_ref=None, read_evidence=None):
    facts = web_observation_facts(tool, result, evidence_ref, read_evidence)
    request, response = fingerprint(arguments), fingerprint(facts)
    entries = [*history, [tool, request, response]][-window:]
    count = 0
    for name, args, output in reversed(entries):
        if name != tool or args != request:
            continue
        if output != response:
            break
        count += 1
    # 不缓存旧库存、不跳过本次调用；本次取到相同结果后才请求图结束重复取证。
    return entries, count >= threshold


def message_facts(message):
    """专家只比较实际商品、证据、卡片与错误，普通工具比较返回的业务结果。"""
    presentation = (message.artifact or {}).get("presentation")
    if presentation is None:
        return json.loads(message.content)
    return {key: presentation.get(key) for key in ("products", "evidence", "cards", "error")}
