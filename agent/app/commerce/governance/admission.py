"""把排队与执行分开计时；超时/断连只释放自己已经取得的锁和名额。"""
import asyncio
from contextlib import asynccontextmanager
from ..errors import BusinessError

class Admission:
    def __init__(self, slots, limit, timeout):
        if limit < 1 or timeout <= 0: raise ValueError("排队配置必须为正数")
        self.slots, self.limit, self.timeout = slots, limit, timeout
        self.waiting = 0

    @asynccontextmanager
    async def enter(self, lock):
        if self.waiting >= self.limit:
            raise BusinessError("AGENT_BUSY", "当前咨询较多，请稍后再试；已保存的确认卡仍可查看")
        self.waiting += 1
        locked = acquired = False
        try:
            try:
                async with asyncio.timeout(self.timeout):
                    await lock.acquire(); locked = True
                    await self.slots.acquire(); acquired = True
            except TimeoutError:
                raise BusinessError("QUEUE_TIMEOUT", "等待时间较长，请稍后重试；本次尚未开始模型执行") from None
            finally:
                self.waiting -= 1
            yield
        finally:
            if acquired: self.slots.release()
            if locked: lock.release()
