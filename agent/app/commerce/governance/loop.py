"""同参数同结果滑动窗口循环检测；翻页或状态推进不会误判为重复取证。"""
import hashlib
import json

def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()

def observe(history, tool, arguments, result, threshold=3, window=6):
    if result.get("provider") == "tavily":
        # 相同网页每次都有新的获取时间，用量也可能变化；重复查询只比较实际资料。
        result = {key: value for key, value in result.items() if key != "usage"}
        result["evidence"] = [
            {key: value for key, value in item.items() if key != "retrieved_at"}
            for item in result.get("evidence", [])
        ]
    request, response = fingerprint(arguments), fingerprint(result)
    entries = [*history, [tool, request, response]][-window:]
    count = 0
    for name, args, output in reversed(entries):
        if name != tool or args != request: continue
        if output != response: break
        count += 1
    # 不缓存旧库存、不跳过本次调用；本次取到相同结果后才请求图结束重复取证。
    return entries, count >= threshold
