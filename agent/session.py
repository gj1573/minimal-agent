"""内存会话：用 (userId, sessionId) 同时隔离对话历史与待办两类数据。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .tools import ToolContext

Message = dict[str, Any]
SessionKey = tuple[str, str]


@dataclass
class SessionState:
    history: list[Message] = field(default_factory=list)
    todos: list[dict] = field(default_factory=list)
    last_request: tuple[str, str] | None = None  # 请求 ID 和原文，供本窗口 /retry


class SessionStore:
    def __init__(self) -> None:
        self._states: dict[SessionKey, SessionState] = {}

    def state(self, user_id: str, session_id: str) -> SessionState:
        """取（或惰性创建）某个窗口的状态；切回时原对象仍在，历史与待办都保留。"""
        key = (user_id, session_id)
        if key not in self._states:
            self._states[key] = SessionState()
        return self._states[key]

    def context(self, user_id: str, session_id: str) -> ToolContext:
        """程序侧注入：把会话标识与待办列表引用交给工具层，模型无从指定。"""
        state = self.state(user_id, session_id)
        return ToolContext(user_id=user_id, session_id=session_id, todos=state.todos)

    def keys(self) -> list[SessionKey]:
        return list(self._states)
