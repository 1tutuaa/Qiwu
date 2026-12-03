"""SSE 传输层：JSON 事件、注释心跳、有界队列，以及断连后的任务清理。"""
import asyncio
import json
import anyio


def encode(event):
    return f"event: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"


async def event_stream(produce, close, heartbeat=15):
    # 限制待发送事件数量；消费者退出时必须取消生产任务并等待连接释放。
    #定义一个event队列
    queue = asyncio.Queue(maxsize=64)
    #task是一个具体的执行任务，任务里往queue里面放event
    task = asyncio.create_task(produce(queue))
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=heartbeat)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if item is None:
                break
            yield encode(item)
    finally:
        # Starlette 断连使用取消域；屏蔽清理阶段的重复取消，确保数据库和 HTTP 连接关闭。
        with anyio.CancelScope(shield=True):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await close()
