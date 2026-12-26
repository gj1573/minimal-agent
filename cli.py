"""CLI 入口：同一进程内切换用户与窗口，切回时保留对话历史和待办。

    python cli.py --script examples/script_conversation.json     # 离线多窗口 REPL
    python cli.py --script examples/script_12x7.json "算一下 12 乘 7"
    python cli.py                                               # 真实模型 REPL

REPL 命令（程序侧，不经过模型）：
    /switch A 1   切换用户与窗口（也可 /user A、/win 2）
    /todos        直接查看当前窗口的待办（程序状态）
    /retry        复用本窗口上次请求 ID，已写入或结果不确定时只显示记录
    /history      查看当前窗口历史条数与角色序列
    /quit         退出
配置只从环境变量读取；缺失时给出提示，绝不打印密钥值。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import uuid

from agent.client import (
    ModelClientError,
    RoutingScriptedClient,
    ScriptedModelClient,
    client_from_env,
)
from agent.context import ContextConfig
from agent.loop import AgentRuntime
from agent.session import SessionStore
from agent.tools import build_registry
from agent.trace import TraceLogger


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="最小可用 Agent（自写 Runtime）")
    parser.add_argument("--script", help="JSON 文件：脚本表（按用户消息路由）或一串 assistant message")
    parser.add_argument("--max-model-calls", type=int, default=8,
                        help="上限 A：本次用户请求内的循环步数上限")
    parser.add_argument("--history-budget", type=int, default=20,
                        help="上限 B：跨请求历史放进模型输入的消息条数预算")
    parser.add_argument("--summary-max-chars", type=int, default=3000,
                        help="历史摘要的总字符上限（含标题）")
    parser.add_argument("--context-max-chars", type=int, default=24000,
                        help="模型 messages 的紧凑 JSON 字符上限")
    parser.add_argument("--keep-recent-turns", type=int, default=2,
                        help="压缩时至少完整保留的近期轮次数")
    parser.add_argument("--max-tool-content-chars", type=int, default=2000,
                        help="单个工具结果进入模型输入的字符上限")
    parser.add_argument("--tool-timeout", type=float, default=5.0,
                        help="单次工具执行超时（秒）；写入类超时会停止循环以免重复写入")
    parser.add_argument("--trace", action="store_true", help="打印本轮脱敏 trace 日志")
    parser.add_argument("--user", default="A", help="初始用户")
    parser.add_argument("--win", default="1", help="初始窗口")
    parser.add_argument("text", nargs="*", help="一次性输入；省略则进入 REPL")
    args = parser.parse_args(argv)
    if args.max_model_calls < 1:
        parser.error("--max-model-calls 必须是正整数")
    if not math.isfinite(args.tool_timeout) or args.tool_timeout <= 0:
        parser.error("--tool-timeout 必须是有限正数")
    try:
        context_config = ContextConfig(
            history_max_messages=args.history_budget,
            summary_max_chars=args.summary_max_chars,
            context_max_chars=args.context_max_chars,
            keep_recent_turns=args.keep_recent_turns,
            max_tool_content_chars=args.max_tool_content_chars,
        )
    except ValueError as exc:
        parser.error(str(exc))

    registry = build_registry(timeout_s=args.tool_timeout)
    if args.script:
        try:
            with open(args.script, encoding="utf-8") as f:
                script = json.load(f)
        except (OSError, ValueError, RecursionError):
            parser.error("无法读取脚本，请检查路径和 JSON 格式")
        if isinstance(script, dict):
            if not all(isinstance(seq, list) for seq in script.values()):
                parser.error("脚本表各项必须是响应数组")
            client = RoutingScriptedClient(script)
            label = f"RoutingScriptedClient (offline, {len(script)} scripts)"
        elif isinstance(script, list):
            client = ScriptedModelClient(script)
            label = f"ScriptedModelClient (offline, {len(script)} responses)"
        else:
            parser.error("脚本必须是响应数组或脚本表")
        print(f"[client] {label}")
    else:
        try:
            client = client_from_env()
        except ModelClientError as exc:
            print(f"[配置错误] {exc}", file=sys.stderr)
            print("请按 README 设置环境变量，不要把密钥写进代码或提交。",
                  file=sys.stderr)
            return 2
        print("[client] HttpModelClient (real model)")

    trace = TraceLogger()
    runtime = AgentRuntime(client, registry, max_model_calls=args.max_model_calls,
                           context_config=context_config, trace=trace)
    print(f"[limits] A: max_model_calls={args.max_model_calls} | "
          f"B: history_budget={args.history_budget}, keep_recent_turns={args.keep_recent_turns} "
          f"summary_max_chars={args.summary_max_chars} context_max_chars={args.context_max_chars} "
          f"| tool_timeout={args.tool_timeout}s")
    store = SessionStore()
    user, win = args.user, args.win

    def show_session() -> None:
        state = store.state(user, win)
        print(f"[session] user={user} win={win} history={len(state.history)} todos={len(state.todos)}")

    def once(text: str, request_id: str | None = None) -> int:
        state = store.state(user, win)
        if request_id is None:
            request_id = uuid.uuid4().hex
            state.last_request = (request_id, text)
        ctx = store.context(user, win)  # 程序注入，模型参数里没有作用域信息
        mark = len(trace.log_lines)
        result = runtime.run(text, history=state.history, ctx=ctx, request_id=request_id)
        # 本轮完整消息写回该窗口自己的历史
        state.history = [m for m in result.messages if m["role"] != "system"]
        display = result.answer if result.answer is not None else (
            result.user_message or "[" + result.status + "]"
        )
        print(f"--> {display}")
        print(f"    status={result.status} model_calls={result.model_calls} "
              f"tool_executions={len(result.tool_executions)} trace_id={result.trace_id}")
        if args.trace:
            for line in trace.log_lines[mark:]:
                print("    " + line)
        return 0 if result.status == "ok" else 1

    show_session()
    if args.text:
        return once(" ".join(args.text))

    print("命令：/switch A 1 | /user A | /win 2 | /todos | /retry | /history | /quit")
    while True:
        try:
            line = input(f"{user}/{win}> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line or line in ("/quit", ":q", "quit", "exit"):
            break
        if line.startswith("/"):
            parts = line.split()
            if parts[0] == "/switch" and len(parts) == 3:
                user, win = parts[1], parts[2]
                show_session()
            elif parts[0] == "/user" and len(parts) == 2:
                user = parts[1]
                show_session()
            elif parts[0] == "/win" and len(parts) == 2:
                win = parts[1]
                show_session()
            elif line == "/retry":
                previous = store.state(user, win).last_request
                if previous:
                    once(previous[1], previous[0])
                else:
                    print("    当前窗口没有可重试的请求。")
            elif parts[0] == "/todos":
                for todo in store.state(user, win).todos:
                    print(f"    - {todo['text']}  [{todo['id']}]")
                if not store.state(user, win).todos:
                    print("    (空)")
            elif parts[0] == "/history":
                print("    " + " -> ".join(m["role"] for m in store.state(user, win).history))
            else:
                print("    未知命令")
            continue
        once(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
