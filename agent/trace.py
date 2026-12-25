"""脱敏 trace 日志：每次用户请求生成一个 traceId，按事件记录元数据。

【记录什么】
    trace_id    本次用户请求唯一标识（run() 开头生成）
    session     会话标识的脱敏值：sha256(userId|sessionId) 前 12 位，形如 sess:xxxxxxxxxxxx
    step        本轮循环步数
    call_id     工具调用 ID（仅 tool 事件）
    tool_name   工具名（仅 tool 事件）
    elapsed_ms  模型请求 / 工具执行耗时
    status      ok / error / timeout（事件级），或本次 run 的最终状态（end 事件）
    uncertain   该工具结果是否不确定（写入类超时的副作用未确认）

【刻意不记录】
    密钥、完整用户消息（连长度都不记）、模型私有推理（reasoning_content / thought）、
    工具参数与结果内容、任何会话标识明文。日志只描述"发生了什么、花了多久、结果状态"，
    不描述"内容是什么"。trace 是内存中的结构化记录，log_lines 是可读的脱敏单行。
"""
from __future__ import annotations

import hashlib
import uuid

MASK_PREFIX = "sess:"


class TraceLogger:
    def __init__(self) -> None:
        self.records: list[dict] = []
        self.log_lines: list[str] = []

    @staticmethod
    def new_trace_id() -> str:
        return "tr_" + uuid.uuid4().hex[:12]

    @staticmethod
    def mask_session(user_id: str, session_id: str) -> str:
        digest = hashlib.sha256(
            f"{user_id}|{session_id}".encode("utf-8")
        ).hexdigest()[:12]
        return MASK_PREFIX + digest

    def emit(
        self,
        *,
        trace_id: str,
        event: str,                 # model / tool / end
        session: str,
        step: int,
        status: str,
        call_id: str | None = None,
        tool_name: str | None = None,
        elapsed_ms: float | None = None,
        uncertain: bool = False,
    ) -> dict:
        elapsed = round(elapsed_ms, 3) if elapsed_ms is not None else None
        record = {
            "trace_id": trace_id,
            "event": event,
            "session": session,
            "step": step,
            "call_id": call_id,
            "tool_name": tool_name,
            "elapsed_ms": elapsed,
            "status": status,
            "uncertain": uncertain,
        }
        self.records.append(record)
        self.log_lines.append(
            f"[trace] trace_id={trace_id} event={event} session={session} "
            f"step={step} call_id={call_id or '-'} tool_name={tool_name or '-'} "
            f"elapsed_ms={elapsed if elapsed is not None else '-'} "
            f"status={status} uncertain={str(uncertain).lower()}"
        )
        return record
