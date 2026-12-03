"""账号级购物偏好。每个维度保留一个当前值，聊天历史仍属于各自的窗口。"""
import time

from ..errors import BusinessError


# 清单会进入本轮模型输入。限制条数和字段长度，确保用户总能看到完整清单。
MAX_PREFERENCES = 24


class ShoppingPreferences:
    def __init__(self, store, owner):
        self.store = store
        self.owner = owner

    def all(self):
        """在买家发来新消息时读取一次。固定排序也让相同内容的输入保持一致。"""
        with self.store.db() as db:
            rows = db.execute("""
                SELECT scope, attribute, value FROM shopping_preferences
                WHERE owner = ? ORDER BY scope, attribute
            """, (self.owner,))
            return [dict(row) for row in rows]

    def change(self, session, call_id, scope, attribute, value):
        """value 为 None 时删除。一次事务同时提交偏好和调用记录。"""
        if not call_id:
            raise ValueError("缺少本次工具调用标识")
        key = (self.owner, scope, attribute)
        with self.store.db() as db:
            # 两个窗口可能同时改偏好。先取得写锁，再检查重复调用和容量。
            db.execute("BEGIN IMMEDIATE")
            inserted = db.execute("INSERT OR IGNORE INTO preference_calls VALUES (?, ?, ?)",
                                  (self.owner, session, call_id))
            if inserted.rowcount == 0:
                # 图恢复会重放已提交的调用。即使其他窗口随后改口，也不能重新覆盖。
                return
            if value is None:
                db.execute("DELETE FROM shopping_preferences WHERE owner=? AND scope=? AND attribute=?", key)
                return

            existing = db.execute(
                "SELECT 1 FROM shopping_preferences WHERE owner=? AND scope=? AND attribute=?", key
            ).fetchone()
            if not existing:
                count = db.execute("SELECT count(*) FROM shopping_preferences WHERE owner=?",
                                   (self.owner,)).fetchone()[0]
                if count >= MAX_PREFERENCES:
                    raise BusinessError("PREFERENCES_FULL", f"已保存 {MAX_PREFERENCES} 项购物偏好，请先删除不再需要的偏好。")
            db.execute("""
                INSERT INTO shopping_preferences(owner, scope, attribute, value, source_session, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner, scope, attribute) DO UPDATE SET
                    value=excluded.value, source_session=excluded.source_session, updated_at=excluded.updated_at
            """, (*key, value, session, time.time()))
