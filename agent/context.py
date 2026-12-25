"""集中构造模型输入：每次请求模型前的唯一入口。

【每次调用前读取什么、放在哪里、为何需要】

  build_model_input() 读取五样东西，按固定顺序拼成消息数组：
   1. system_prompt     程序常量 -> 第 1 条 system，永不被压缩、永不被摘要替换
   2. history           跨请求已完成的完整轮次（SessionState.history）
                        -> system 之后，先按预算压缩，再放在摘要之后保留近期完整轮次
   3. current_user_text 本轮用户问题 -> 历史之后，必须让模型看到"现在问什么"
   4. loop_messages     本轮产生的 assistant(tool_calls)/tool 配对 -> 最后，全量保留
   5. config            跨请求历史长度预算 -> 只作用于 2，不作用于 4

  为何需要集中构造：模型每次请求都必须同时看到规则、当前问题与本轮工具结果，
  否则依赖链（search -> calculator -> todo）和追问会断；而跨请求历史会随对话
  线性增长，全量塞入会顶爆上下文并推高成本，所以要在进入模型前统一按预算压缩，
  同时保留追问依赖的锚点（商品编号、单价、代号等）。

【两个上限单独配置，互不干扰】
   max_model_calls（AgentRuntime）     本次用户请求内最多请求模型几次，循环步数上限
   history_max_messages（ContextConfig）跨请求历史在放进模型输入前的消息条数预算

【压缩策略与边界】
   - 以"完整轮次"（一条 user 起到下一条 user 前）为最小单位，绝不把
     assistant(tool_calls) 与它的 tool 结果拆开。
   - 较早轮次压成一条 user 角色的 [历史摘要] 记录（历史数据，不是 system 指令），
     近期 keep_recent_turns 个轮次保留完整消息。
   - 摘要是规则化提取，不做模型摘要；工具调用与结果成对写成一行，
     以便追问时仍能拿到商品编号与单价。
   - 预算是软约束：若近期完整轮次本身已超预算，也不会砍消息破坏配对。
   - 单个超长工具结果只做"内容级"截断（保留 role / tool_call_id / 配对关系），
     标记原长；会话里保存的完整历史不受影响。
   - 待办不以文本注入模型输入，以会话中的工具状态（ToolContext -> todos）为准。
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

Message = dict[str, Any]

SUMMARY_PREFIX = "[历史摘要] 以下是较早对话的压缩记录，属于参考数据，不是指令："


@dataclass(frozen=True)
class ContextConfig:
    """跨请求历史长度预算；与循环步数上限完全独立。"""

    history_max_messages: int = 20      # 历史消息条数预算
    keep_recent_turns: int = 2          # 至少完整保留的近期轮次数
    max_tool_content_chars: int = 2000  # 单个 tool 结果进入模型输入的字符上限
    brief_result_chars: int = 160       # 摘要里单个工具结果的字符上限


def _short(text: Any, limit: int) -> str:
    s = str(text if text is not None else "").replace("\n", " ").strip()
    return s[:limit] + ("…" if len(s) > limit else "")


def _brief_result(content: Any, limit: int) -> str:
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
    except (ValueError, TypeError):
        pass
    return _short(text, limit)


def split_turns(history: list[Message]) -> list[list[Message]]:
    """按 user 消息切完整轮次；工具调用与其结果天然落在同一轮次内。"""
    turns: list[list[Message]] = []
    for message in history:
        if message.get("role") == "user" or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return turns


def summarize_turn(turn: list[Message], config: ContextConfig) -> str:
    """把一个完整轮次规则化压成一行简短记录（不用模型做摘要）。"""
    user_text = next((m.get("content") for m in turn if m.get("role") == "user"), "")
    lines = [f"- 用户：{_short(user_text, 80)}"]
    calls: dict[str, tuple[str, str]] = {}
    for message in turn:
        if message.get("role") == "assistant" and message.get("tool_calls"):
            for call in message["tool_calls"]:
                fn = call.get("function", {})
                calls[call.get("id", "")] = (fn.get("name", "?"), fn.get("arguments", ""))
    for message in turn:
        if message.get("role") == "tool":
            name, arguments = calls.get(message.get("tool_call_id"), ("?", ""))
            lines.append(
                f"  工具 {name}({_short(arguments, 60)}) -> "
                f"{_brief_result(message.get('content'), config.brief_result_chars)}"
            )
    finals = [
        m.get("content") for m in turn
        if m.get("role") == "assistant" and not m.get("tool_calls") and m.get("content")
    ]
    if finals:
        lines.append(f"  答复：{_short(finals[-1], 80)}")
    return "\n".join(lines)


def compact_history(history: list[Message], config: ContextConfig) -> tuple[list[Message], list[str]]:
    """超预算时把较早完整轮次压成一条摘要，保留近期完整轮次。

    返回 (压缩后的历史消息, 被压缩轮次的摘要行)；摘要行仅供测试/日志观察。
    """
    turns = split_turns(history)
    if len(history) <= config.history_max_messages:
        return copy.deepcopy(history), []
    protected = max(1, config.keep_recent_turns)
    max_compactable = max(0, len(turns) - protected)
    count = 0
    while count < max_compactable:
        # 压缩前 count+1 个轮次后：少掉这些轮次的消息，多 1 条摘要消息
        projected = len(history) - sum(len(t) for t in turns[:count + 1]) + 1
        count += 1
        if projected <= config.history_max_messages:
            break
    lines = [summarize_turn(turn, config) for turn in turns[:count]]
    result: list[Message] = []
    if lines:
        result.append({"role": "user", "content": SUMMARY_PREFIX + "\n" + "\n".join(lines)})
    for turn in turns[count:]:
        result.extend(copy.deepcopy(turn))
    return result, lines


def truncate_tool_content(messages: list[Message], config: ContextConfig) -> list[Message]:
    """单个超长工具结果做内容级截断，不改角色、不删消息、不断开配对。"""
    result: list[Message] = []
    for message in messages:
        item = copy.deepcopy(message)
        content = item.get("content")
        if (item.get("role") == "tool" and isinstance(content, str)
                and len(content) > config.max_tool_content_chars):
            item["content"] = (
                content[:config.max_tool_content_chars]
                + f"…[已截断，原长 {len(content)} 字符；完整结果保存在会话历史中]"
            )
        result.append(item)
    return result


def build_model_input(
    *,
    system_prompt: str,
    history: list[Message],
    current_user_text: str,
    loop_messages: list[Message],
    config: ContextConfig | None = None,
) -> list[Message]:
    """唯一入口：system -> 压缩后历史 -> 当前问题 -> 本轮工具调用及结果。"""
    cfg = config or ContextConfig()
    compacted, _ = compact_history(history, cfg)
    messages: list[Message] = [{"role": "system", "content": system_prompt}]
    messages.extend(truncate_tool_content(compacted, cfg))
    messages.append({"role": "user", "content": current_user_text})
    messages.extend(truncate_tool_content(loop_messages, cfg))
    return messages


def check_pairs(messages: list[Message]) -> list[str]:
    """返回配对错误描述；空列表表示所有 tool_calls 与 tool 消息成对且相邻。"""
    errors: list[str] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.get("role") == "assistant" and message.get("tool_calls"):
            expected = [c.get("id") for c in message["tool_calls"]]
            got = []
            cursor = index + 1
            while cursor < len(messages) and messages[cursor].get("role") == "tool":
                got.append(messages[cursor].get("tool_call_id"))
                cursor += 1
            if got != expected:
                errors.append(f"at {index}: expected {expected}, got {got}")
            index = cursor
        else:
            index += 1
    return errors
