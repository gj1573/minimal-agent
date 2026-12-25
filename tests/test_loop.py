"""无需联网的离线测试：全部通过 ScriptedModelClient 驱动真实循环。

两个核心用例对应要求 5；其余为要求 3/4 的行为补充，同样离线。
"""
from __future__ import annotations

import json
import unittest

from agent.client import ScriptedModelClient
from agent.loop import AgentRuntime, FinalAnswer, InvalidResponse, parse_response
from agent.tools import ToolRegistry, calculator_spec


def tool_call_message(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        }],
    }


def make_runtime(script: list[dict], max_calls: int = 8):
    client = ScriptedModelClient(script)
    registry = ToolRegistry()
    registry.register(calculator_spec())
    return client, AgentRuntime(client, registry, max_model_calls=max_calls)


class TestRequiredCases(unittest.TestCase):
    def test_direct_answer_no_tool_execution(self):
        """要求 5-a：直接回答时工具执行 0 次。"""
        script = [{"role": "assistant", "content": "你好，可以直接回答。"}]
        client, runtime = make_runtime(script)
        result = runtime.run("你好")

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.model_calls, 1)
        self.assertEqual(result.tool_executions, [])
        self.assertEqual(result.answer, "你好，可以直接回答。")
        # 模型确实拿到了工具 Schema（工具选择交给模型，而非关键词匹配）
        schema = client.calls[0]["tools"][0]["function"]
        self.assertEqual(schema["name"], "calculator")
        self.assertIn("properties", schema["parameters"])

    def test_multiply_12x7_result_returned_to_model(self):
        """要求 5-b：第一轮发出调用；第二轮模型输入实际包含匹配 ID 的结果 84。"""
        call_id = "call_12x7_1"
        script = [
            tool_call_message(call_id, "calculator", {"op": "mul", "a": 12, "b": 7}),
            {"role": "assistant", "content": "12 × 7 = 84"},
        ]
        client, runtime = make_runtime(script)
        result = runtime.run("算一下 12 乘 7")

        # 第一轮：发出调用，模型输入里还没有 tool 结果
        first = client.calls[0]["messages"]
        self.assertFalse(any(m.get("role") == "tool" for m in first))
        self.assertEqual(len(client.calls), 2)  # 确实又请求了一次模型

        # 第二轮：真实链路断言，而不是只断言预设的最终文本
        second = client.calls[1]["messages"]
        assistant_calls = [
            m for m in second
            if m.get("role") == "assistant" and m.get("tool_calls")
        ]
        self.assertEqual(len(assistant_calls), 1)
        self.assertEqual(assistant_calls[0]["tool_calls"][0]["id"], call_id)
        matched = [
            m for m in second
            if m.get("role") == "tool" and m.get("tool_call_id") == call_id
        ]
        self.assertEqual(len(matched), 1)
        self.assertEqual(json.loads(matched[0]["content"]), {"result": 84})

        # 工具真实执行过一次、入参正确、结果成功
        self.assertEqual(len(result.tool_executions), 1)
        execution = result.tool_executions[0]
        self.assertEqual((execution.call_id, execution.tool_name), (call_id, "calculator"))
        self.assertEqual(execution.arguments, {"op": "mul", "a": 12, "b": 7})
        self.assertTrue(execution.ok)
        self.assertEqual(execution.result, {"result": 84})

        self.assertEqual(result.status, "ok")
        self.assertIn("84", result.answer)
        self.assertEqual(result.model_calls, 2)


class TestParsingAndLoopProtocols(unittest.TestCase):
    def test_parse_three_kinds_and_optional_thought(self):
        self.assertEqual(parse_response({"content": "答案"}).text, "答案")
        self.assertIsNone(parse_response({"content": "答案"}).thought)
        decision = parse_response({
            "content": None,
            "reasoning_content": "需要算一下",
            "tool_calls": [{"id": "c1", "function": {"name": "calculator",
                            "arguments": "{\"op\":\"add\",\"a\":1,\"b\":2}"}}],
        })
        self.assertEqual(decision.calls[0].id, "c1")
        self.assertEqual(decision.thought, "需要算一下")
        self.assertIsInstance(parse_response({"content": None}), InvalidResponse)
        self.assertIsInstance(parse_response("broken"), InvalidResponse)
        self.assertIsInstance(parse_response({"content": None, "tool_calls": [
            {"id": "c1", "function": {"name": "calculator", "arguments": "{bad json"}}
        ]}), InvalidResponse)

    def test_empty_tool_calls_list_falls_back_to_content(self):
        """部分兼容接口用 tool_calls:[] 表示无调用，应回落到 content 判最终回复。"""
        message = {"role": "assistant", "content": "答案是 84", "tool_calls": []}
        decision = parse_response(message)
        self.assertIsInstance(decision, FinalAnswer)
        self.assertEqual(decision.text, "答案是 84")

        client, runtime = make_runtime([message])
        result = runtime.run("算一下 12 乘 7")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.answer, "答案是 84")
        self.assertEqual(result.model_calls, 1)
        self.assertEqual(result.tool_executions, [])
        self.assertIsNone(result.user_message)

        # 空数组但没有内容，或非列表，仍是无效响应
        self.assertIsInstance(parse_response({"content": None, "tool_calls": []}), InvalidResponse)
        self.assertIsInstance(parse_response({"content": "答案", "tool_calls": "bad"}), InvalidResponse)

    def test_multiple_calls_written_back_in_order(self):
        """要求 4：同一响应多个调用按序执行，逐个写回且 ID 配对。"""
        script = [{
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {
                    "name": "calculator", "arguments": "{\"op\":\"mul\",\"a\":12,\"b\":7}"}},
                {"id": "c2", "type": "function", "function": {
                    "name": "calculator", "arguments": "{\"op\":\"add\",\"a\":84,\"b\":1}"}},
            ],
        }, {"content": "84 和 85"}]
        client, runtime = make_runtime(script)
        result = runtime.run("连着算两次")

        tools_in_second = [m for m in client.calls[1]["messages"] if m.get("role") == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tools_in_second], ["c1", "c2"])
        self.assertEqual([json.loads(m["content"])["result"] for m in tools_in_second], [84, 85])
        self.assertEqual([e.call_id for e in result.tool_executions], ["c1", "c2"])
        self.assertEqual(result.status, "ok")

    def test_invalid_response_terminates(self):
        client, runtime = make_runtime([{"content": None}])
        result = runtime.run("随便")
        self.assertEqual(result.status, "invalid_response")
        self.assertEqual(result.model_calls, 1)
        self.assertIsNone(result.answer)

    def test_max_model_calls_is_per_request(self):
        """要求 4：每次用户请求独立的上限；到上限后不再请求模型。"""
        endless = tool_call_message("c1", "calculator", {"op": "add", "a": 1, "b": 1})
        client, runtime = make_runtime([endless] * 20, max_calls=3)
        result = runtime.run("一直调用工具")
        self.assertEqual(result.status, "max_model_calls")
        self.assertEqual(result.model_calls, 3)
        self.assertEqual(len(client.calls), 3)
        self.assertEqual(len(result.tool_executions), 3)

    def test_tool_failure_is_not_masked_as_success(self):
        client, runtime = make_runtime([
            tool_call_message("c1", "calculator", {"op": "div", "a": 1, "b": 0}),
            {"content": "除零不成功"},
        ])
        result = runtime.run("1 除以 0")
        self.assertFalse(result.tool_executions[0].ok)
        self.assertIn("ZeroDivisionError", client.calls[1]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
