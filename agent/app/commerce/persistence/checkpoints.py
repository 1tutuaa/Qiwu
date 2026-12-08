"""会话检查点的 SQLite 连接、线程标识和列表读取。"""
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from langchain_core.messages import BaseMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .store import Store


def checkpoint_path(store: Store) -> Path:
    return store.path.parent / "checkpoints.sqlite3"


def thread_id(owner: str, session: str) -> str:
    return f"shop:{owner}:{session}"


def open_checkpointer(store: Store):
    return AsyncSqliteSaver.from_conn_string(str(checkpoint_path(store)))


@dataclass(frozen=True)
class SessionCheckpoint:
    session_id: str
    timestamp: str
    messages: list[BaseMessage]
    history_archives: list[str]


async def read_session_checkpoints(store: Store, owner: str, identifiers: Sequence[str]) -> AsyncIterator[SessionCheckpoint]:
    """一次打开连接，只读取已有窗口的主图检查点。"""
    if not identifiers or not checkpoint_path(store).is_file():
        return
    async with open_checkpointer(store) as saver:
        for identifier in identifiers:
            config = {"configurable": {"thread_id": thread_id(owner, identifier), "checkpoint_ns": ""}}
            checkpoint = await saver.aget(config)
            if checkpoint:
                state = checkpoint["channel_values"]
                yield SessionCheckpoint(
                    identifier, checkpoint["ts"], state.get("messages", []), state.get("history_archives", [])
                )
