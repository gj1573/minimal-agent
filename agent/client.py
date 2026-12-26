"""模型客户端层：可替换的协议适配器。

约定：complete() 返回 OpenAI-compatible 的 choices[0].message（一个 dict）。
客户端不做任何 Agent 决策——解析、工具分发、循环全部在 agent.loop 里自写，
因此脚本替身与真实适配器走的是同一条解析与循环链路。
"""
from __future__ import annotations

import copy
import json
import math
import os
import urllib.request
from abc import ABC, abstractmethod
from typing import Any

Message = dict[str, Any]


class ModelClientError(RuntimeError):
    """适配器层错误（配置缺失、网络、协议、脚本耗尽）。"""


class ModelClient(ABC):
    @abstractmethod
    def complete(self, messages: list[Message], tools: list[dict]) -> Message:
        """按接口协议请求模型，返回一条 assistant message。"""


class ScriptedModelClient(ModelClient):
    """测试替身：按脚本逐条返回响应。

    script 中每一项都是一个协议层的 assistant message dict，与真实适配器
    返回的结构完全一致。calls 记录每次实际收到的模型输入（深拷贝），
    供测试断言"发给模型的消息里真的有什么"。
    """

    def __init__(self, script: list[Message]) -> None:
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []

    def complete(self, messages: list[Message], tools: list[dict]) -> Message:
        self.calls.append({
            "messages": copy.deepcopy(messages),
            "tools": copy.deepcopy(tools),
        })
        if not self._script:
            raise ModelClientError("script exhausted: no more scripted responses")
        return copy.deepcopy(self._script.pop(0))


class RoutingScriptedClient(ModelClient):
    """测试替身：按 (当前用户消息, 本请求内已回写的工具调用批数) 路由的脚本表。

    scripts: { user_text: [assistant message, ...] }
    step 由最后一条 user 消息之后带 tool_calls 的 assistant 消息数得出，对应本轮第几次
    请求模型。它不读取任何会话标识——同一段脚本可在不同窗口复用，读写哪个窗口
    完全由程序注入的 ToolContext 决定。calls 同样记录实际模型输入。
    """

    def __init__(self, scripts: dict[str, list[Message]]) -> None:
        self._scripts = {key: list(seq) for key, seq in scripts.items()}
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _last_user_index(messages: list[Message]) -> int:
        for index in range(len(messages) - 1, -1, -1):
            if messages[index].get("role") == "user":
                return index
        return -1

    def complete(self, messages: list[Message], tools: list[dict]) -> Message:
        self.calls.append({
            "messages": copy.deepcopy(messages),
            "tools": copy.deepcopy(tools),
        })
        index = self._last_user_index(messages)
        if index < 0:
            raise ModelClientError("no user message in model input")
        text = messages[index].get("content")
        step = sum(1 for m in messages[index + 1:]
                   if m.get("role") == "assistant" and m.get("tool_calls"))
        sequence = self._scripts.get(text)
        if sequence is None:
            raise ModelClientError(f"no script for user text: {text!r}")
        if step >= len(sequence):
            raise ModelClientError(f"script exhausted for {text!r} at step {step}")
        return copy.deepcopy(sequence[step])


class HttpModelClient(ModelClient):
    """真实模型适配器：OpenAI-compatible /chat/completions + tools。

    配置只从环境读取，密钥只出现在请求头里，不打印、不写日志、不入仓。
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 30.0,
    ) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ModelClientError("AGENT_TIMEOUT must be a finite positive number")
        if not base_url or not api_key or not model:
            raise ModelClientError(
                "missing model config: AGENT_API_BASE / AGENT_API_KEY / AGENT_MODEL"
            )
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout

    def complete(self, messages: list[Message], tools: list[dict]) -> Message:
        url = (
            self._base_url
            if self._base_url.endswith("/chat/completions")
            else self._base_url + "/chat/completions"
        )
        payload = {
            "model": self._model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            # 只带异常类型与消息，绝不把密钥拼进错误文本
            raise ModelClientError(
                f"model request failed: {type(exc).__name__}: {exc}"
            ) from exc
        try:
            message = body["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelClientError("model response missing choices[0].message") from exc
        return message


def client_from_env() -> ModelClient:
    """从环境变量构造真实模型适配器（变量名见 .env.example）。"""
    try:
        timeout = float(os.environ.get("AGENT_TIMEOUT", "30"))
    except ValueError as exc:
        raise ModelClientError("AGENT_TIMEOUT must be a number") from exc
    return HttpModelClient(
        base_url=os.environ.get("AGENT_API_BASE", "").strip(),
        api_key=os.environ.get("AGENT_API_KEY", "").strip(),
        model=os.environ.get("AGENT_MODEL", "").strip(),
        timeout=timeout,
    )
