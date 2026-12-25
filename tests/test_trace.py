"""模板第 5 步：脱敏 trace 日志的失败测试 + 成功/失败实际日志展示。

要求记录的字段：traceId、会话标识脱敏值、循环步数、调用 ID、工具名、耗时、状态。
禁止记录：密钥、完整用户消息、私有推理（reasoning_content / thought）。
"""
from __future__ import annotations

import json
import unittest

from agent.client import ScriptedModelClient
from agent.loop import AgentRuntime
from agent.tools import ToolContext, build_registry
from agent.trace import TraceLogger

SECRET_USER_TEXT = "SECRET_USER_TEXT_请勿记录 sk-THISKEYMUSTNOTAPPEAR1234567890"
PRIVATE_THOUGHT = "PRIVATE_THOUGHT_DONT_LOG_内部推理"


def call_message(call_id: str, name: str, arguments: dict, **extra) -> dict:
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(arguments, ensure_ascii=False)},
        }],
    }
    message.update(extra)
    return message


def scenario() -> tuple[TraceLogger, ScriptedModelClient, object]:
    trace = TraceLogger()
    client = ScriptedModelClient([
        call_message("c_ok", "calculator", {"op": "mul", "a": 12, "b": 7},
                     reasoning_content=PRIVATE_THOUGHT),       # 成功调用，带私有推理
        call_message("c_bad", "calculator", {"op": "div", "a": 1, "b": 0}),  # 失败调用
        {"content": "处理完毕"},
    ])
    runtime = AgentRuntime(client, build_registry(), trace=trace)
    result = runtime.run(SECRET_USER_TEXT, ctx=ToolContext("A", "1", []))
    return trace, client, result


class TestTraceFieldsAndRedaction(unittest.TestCase):
    def test_tool_events_have_required_fields(self):
        trace, client, result = scenario()
        tools = [r for r in trace.records if r["event"] == "tool"]
        self.assertEqual(len(tools), 2)
        for record in tools:
            for field in ("trace_id", "session", "step", "call_id",
                          "tool_name", "elapsed_ms", "status"):
                self.assertIn(field, record, f"缺少字段 {field}")
        self.assertEqual(tools[0]["status"], "ok")
        self.assertEqual(tools[0]["call_id"], "c_ok")
        self.assertEqual(tools[0]["tool_name"], "calculator")
        self.assertEqual(tools[1]["status"], "error")
        self.assertEqual(tools[1]["call_id"], "c_bad")
        self.assertGreaterEqual(tools[0]["elapsed_ms"], 0)
        self.assertEqual(result.trace_id, tools[0]["trace_id"])
        self.assertEqual(len({r["trace_id"] for r in trace.records}), 1)

    def test_no_keys_full_user_text_or_private_reasoning(self):
        trace, client, result = scenario()
        blob = json.dumps(trace.records, ensure_ascii=False)
        self.assertNotIn("SECRET_USER_TEXT", blob)        # 完整用户消息
        self.assertNotIn("THISKEYMUSTNOTAPPEAR", blob)    # 密钥
        self.assertNotIn(PRIVATE_THOUGHT, blob)           # 私有推理
        self.assertNotIn("reasoning", blob)
        self.assertNotIn("thought", blob)
        self.assertNotIn("A|1", blob)                     # 会话标识明文
        sessions = {r["session"] for r in trace.records}
        self.assertTrue(all(s.startswith("sess:") for s in sessions))
        self.assertTrue(all(len(s) > len("sess:") for s in sessions))


class TestActualLogLines(unittest.TestCase):
    def test_print_one_success_and_one_failure_log_line(self):
        trace, client, result = scenario()
        tools = [r for r in trace.records if r["event"] == "tool"]
        ok_line = next(line for line, rec in zip(
            [l for l in trace.log_lines], [r for r in trace.records]
        ) if rec["event"] == "tool" and rec["status"] == "ok")
        bad_line = next(line for line, rec in zip(
            [l for l in trace.log_lines], [r for r in trace.records]
        ) if rec["event"] == "tool" and rec["status"] == "error")
        print("\n--- 一次成功调用的实际日志 ---")
        print(ok_line)
        print("--- 一次失败调用的实际日志 ---")
        print(bad_line)
        self.assertIn("status=ok", ok_line)
        self.assertIn("status=error", bad_line)
        self.assertIn("c_ok", ok_line)
        self.assertIn("c_bad", bad_line)
        self.assertEqual(len(tools), 2)


if __name__ == "__main__":
    unittest.main()
