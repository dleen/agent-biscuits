"""In-memory event bus for demo SSE streaming."""

from __future__ import annotations

import asyncio
import uuid


MAX_QUEUE_SIZE = 1000

_sessions: dict[str, asyncio.Queue[dict]] = {}


def create_session() -> str:
    session_id = str(uuid.uuid4())
    _sessions[session_id] = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
    return session_id


def emit(session_id: str | None, event: dict) -> None:
    if session_id is None:
        return
    q = _sessions.get(session_id)
    if q is None:
        return
    if q.full():
        q.get_nowait()  # drop oldest event
    q.put_nowait(event)


def get_queue(session_id: str) -> asyncio.Queue[dict] | None:
    return _sessions.get(session_id)


def close_session(session_id: str) -> None:
    _sessions.pop(session_id, None)
