"""会话内商品证据：记录实际检索返回过的 SKU，重启后仍可核验模型选择。"""
import time
from ..errors import BusinessError

class CatalogEvidence:
    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS catalog_evidence(
                owner TEXT NOT NULL, session TEXT NOT NULL, sku TEXT NOT NULL, seen REAL NOT NULL,
                PRIMARY KEY(owner,session,sku))""")

    def remember(self, owner, session, products):
        with self.store.db() as db:
            db.executemany("INSERT INTO catalog_evidence VALUES(?,?,?,?) ON CONFLICT(owner,session,sku) DO UPDATE SET seen=excluded.seen",
                           [(owner, session, p["skuId"], time.time()) for p in products])

    def require(self, owner, session, items):
        # 证据只证明该 SKU 曾实际展示，不能代替 Java 的实时库存和价格检查。
        with self.store.db() as db:
            known = {r[0] for r in db.execute("SELECT sku FROM catalog_evidence WHERE owner=? AND session=?",
                                            (owner, session))}
        if any(i.skuId not in known for i in items):
            raise BusinessError("SKU_NOT_VERIFIED", "请先搜索并展示这些商品，再准备订单确认单")
