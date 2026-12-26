"""模板第 5 步：故障场景的可复现失败测试（先写测试，再做最小修复）。

覆盖 6 类故障：未知工具 / 参数不合法 / 除零 / 模型输出损坏 / 工具超时 /
模型连续要求调用工具直到达上限；另加"结果不确定的 todo 新增不自动重试"
与"达上限后同一会话的下一条正常请求仍能工作"。

全部离线：ScriptedModelClient / RoutingScriptedClient 驱动真实循环，
断言的是实际执行记录、写回模型的 tool 消息、用户可见返回与模型调用次数。
"""
from __future__ import annotations

import json
import time
import unittest
from dataclasses import replace

from agent.client import RoutingScriptedClient, ScriptedModelClient
from agent.context import check_pairs
from agent.loop import AgentRuntime
from agent.session import SessionStore
from agent.tools import ToolContext, ToolRegistry, calculator_spec, todo_spec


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


def final(text: str) -> dict:
    return {"content": text}


def make(script: list[dict], specs=None, *, max_model_calls: int = 8):
    client = ScriptedModelClient(script)
    registry = ToolRegistry()
    for spec in (specs or [calculator_spec()]):
        registry.register(spec)
    return client, AgentRuntime(client, registry, max_model_calls=max_model_calls)


def tool_payloads(client: ScriptedModelClient, call_index: int = 1) -> list[dict]:
    """取某次模型输入里所有 tool 消息的反序列化内容，看失败是否如实告知模型。"""
    return [json.loads(m["content"]) for m in client.calls[call_index]["messages"]
            if m.get("role") == "tool"]


class TestRecoverableToolErrors(unittest.TestCase):
    """工具失败不伪装成成功：写回 is_error，继续循环让模型自行纠正。"""

    def test_unknown_tool(self):
        client, runtime = make([
            call_message("c1", "not_registered", {"x": 1}),
            final("没有这个工具，已改用直接回答。"),
        ])
        result = runtime.run("做点什么")
        ex = result.tool_executions[0]
        self.assertFalse(ex.ok)
        self.assertEqual(ex.error_kind, "unknown_tool")
        payload = tool_payloads(client)[0]
        self.assertTrue(payload["is_error"])
        self.assertIn("unknown tool", payload["error"])
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.model_calls, 2)       # 继续循环
        self.assertEqual(result.answer, "没有这个工具，已改用直接回答。")
        self.assertIsNone(result.user_message)

    def test_invalid_arguments(self):
        client, runtime = make([
            call_message("c1", "calculator", {"op": "mul", "a": "十二", "b": 7}),
            final("参数不合法"),
        ])
        result = runtime.run("算一下")
        ex = result.tool_executions[0]
        self.assertFalse(ex.ok)
        self.assertEqual(ex.error_kind, "validation")
        payload = tool_payloads(client)[0]
        self.assertTrue(payload["is_error"])
        self.assertIn("must be a number", payload["error"])
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.model_calls, 2)

    def test_division_by_zero(self):
        client, runtime = make([
            call_message("c1", "calculator", {"op": "div", "a": 1, "b": 0}),
            final("除零不成功"),
        ])
        result = runtime.run("1 除以 0")
        ex = result.tool_executions[0]
        self.assertFalse(ex.ok)
        self.assertEqual(ex.error_kind, "handler")
        payload = tool_payloads(client)[0]
        self.assertTrue(payload["is_error"])
        self.assertIn("ZeroDivisionError", payload["error"])
        self.assertEqual(result.tool_executions[0].result, {"error": "ZeroDivisionError: division by zero"})
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.model_calls, 2)


class TestTerminatingFaults(unittest.TestCase):
    def test_corrupted_model_output(self):
        for broken in ("broken", {"content": None}):
            with self.subTest(broken=broken):
                client, runtime = make([broken])
                result = runtime.run("随便")
                self.assertEqual(result.status, "invalid_response")
                self.assertIsNone(result.answer)             # 不伪装成模型答案
                self.assertIsNotNone(result.user_message)     # 有明确的用户返回
                self.assertIn("模型", result.user_message)
                self.assertEqual(result.model_calls, 1)
                self.assertEqual(len(client.calls), 1)       # 不再请求模型

    def test_client_error(self):
        client, runtime = make([])                           # 脚本耗尽 -> ModelClientError
        result = runtime.run("随便")
        self.assertEqual(result.status, "client_error")
        self.assertIsNone(result.answer)
        self.assertIn("服务", result.user_message)
        self.assertEqual(len(client.calls), 1)


class TestToolTimeout(unittest.TestCase):
    def test_todo_timeout_depends_on_validated_operation(self):
        for op in ("list", "add"):
            with self.subTest(op=op):
                registry = ToolRegistry(timeout_s=0.01)
                registry.register(replace(todo_spec(), handler=lambda a, c: time.sleep(0.05)))
                client = ScriptedModelClient([
                    call_message("c", "todo", {"op": op, "item": "写"}),
                    final("超时"),
                ])
                result = AgentRuntime(client, registry).run("试")
                execution = result.tool_executions[0]
                self.assertEqual(execution.error_kind, "timeout")
                self.assertEqual(execution.uncertain, op == "add")
                self.assertEqual(execution.mutating, op == "add")
                if op == "list":
                    self.assertTrue(tool_payloads(client)[0]["is_error"])
                    self.assertEqual((result.status, result.model_calls), ("ok", 2))
                    self.assertIsNone(result.user_message)
                else:
                    self.assertEqual((result.status, result.model_calls), ("uncertain_write", 1))
                    self.assertIn("不确定", result.user_message)

    def test_successful_list_is_not_a_write_receipt(self):
        client, runtime = make([call_message("t", "todo", {"op": "list"}), final("新结果")],
                               [todo_spec()], max_model_calls=1)
        first = runtime.run("查", request_id="id")
        self.assertNotIn("已写入", first.user_message)
        self.assertEqual(runtime.run("查", request_id="id").answer, "新结果")
        self.assertEqual(len(client.calls), 2)

    def test_invalid_args_never_call_mutating_predicate(self):
        seen = []
        registry = ToolRegistry()
        registry.register(replace(todo_spec(), mutating=lambda args: seen.append(args) or True))
        result = registry.execute("todo", {}, "bad", ToolContext("A", "1", []))
        self.assertEqual(result.error_kind, "validation")
        self.assertFalse(result.mutating)
        self.assertEqual(seen, [])

    @staticmethod
    def slow_calculator(args, ctx):
        time.sleep(0.30)
        return {"result": args["a"] + args["b"]}

    def test_read_only_tool_timeout_is_reported_as_error(self):
        registry = ToolRegistry(timeout_s=0.02)
        registry.register(replace(calculator_spec(), handler=self.slow_calculator))
        client = ScriptedModelClient([
            call_message("c1", "calculator", {"op": "add", "a": 1, "b": 2}),
            final("工具超时了"),
        ])
        result = AgentRuntime(client, registry).run("慢慢算")
        ex = result.tool_executions[0]
        self.assertFalse(ex.ok)
        self.assertEqual(ex.error_kind, "timeout")
        self.assertFalse(ex.uncertain)                       # 纯计算无写入副作用
        payload = tool_payloads(client)[0]
        self.assertTrue(payload["is_error"])
        self.assertIn("ToolTimeout", payload["error"])
        self.assertEqual(result.status, "ok")                # 结果确定 -> 可继续循环
        self.assertEqual(result.model_calls, 2)

    @staticmethod
    def slow_add(args, ctx):
        # 写入已发生，但迟迟不返回：结果不确定，绝不能让循环"重试"再写一次
        ctx.todos.append({
            "id": f"todo_{ctx.user_id}_{ctx.session_id}_{len(ctx.todos) + 1}",
            "text": args["item"].strip(),
        })
        time.sleep(0.30)
        return {"ok": True, "count": len(ctx.todos)}

    def test_uncertain_todo_write_is_not_retried(self):
        registry = ToolRegistry(timeout_s=0.02)
        registry.register(replace(todo_spec(), handler=self.slow_add))
        client = ScriptedModelClient([
            call_message("c1", "todo", {"op": "add", "item": "写周报"}),
            call_message("c2", "todo", {"op": "add", "item": "写周报"}),  # 若继续循环就会重复写入
            final("已添加"),
        ])
        todos: list[dict] = []
        result = AgentRuntime(client, registry).run(
            "记一条写周报的待办", ctx=ToolContext("A", "1", todos)
        )
        ex = result.tool_executions[0]
        self.assertEqual(ex.error_kind, "timeout")
        self.assertTrue(ex.uncertain)
        self.assertEqual(result.status, "uncertain_write")
        self.assertEqual(len(client.calls), 1)              # 不再请求模型 => 不会自动重试
        self.assertEqual(len(result.tool_executions), 1)
        self.assertEqual(len(todos), 1)                     # 没有重复写入
        self.assertIsNone(result.answer)
        self.assertIn("不确定", result.user_message)

    def test_uncertain_write_completes_tool_pair_for_remaining_calls(self):
        """同批多调用中途不确定写入：剩余调用补 tool 消息，历史与下条请求均配对。"""
        registry = ToolRegistry(timeout_s=0.02)
        registry.register(replace(todo_spec(), handler=self.slow_add))
        registry.register(calculator_spec())
        script = [{
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {
                    "name": "todo", "arguments": "{\"op\":\"add\",\"item\":\"慢写入\"}"}},
                {"id": "c2", "type": "function", "function": {
                    "name": "calculator", "arguments": "{\"op\":\"mul\",\"a\":12,\"b\":7}"}},
            ],
        }]
        client = ScriptedModelClient(script)
        todos: list[dict] = []
        result = AgentRuntime(client, registry).run(
            "记一条待办并算一下", ctx=ToolContext("A", "1", todos)
        )

        self.assertEqual(result.status, "uncertain_write")
        self.assertEqual([e.call_id for e in result.tool_executions], ["c1"])
        self.assertEqual(len(client.calls), 1)              # 不再请求模型
        self.assertEqual(len(todos), 1)                     # c2 未执行，无额外副作用
        self.assertEqual(check_pairs(result.messages), [])

        # 按 CLI 的持久化方式写入会话历史后，下一条请求发给模型的输入同样不能出现孤立调用
        history = [m for m in result.messages if m["role"] != "system"]
        self.assertEqual(check_pairs(history), [])
        second = AgentRuntime(client, registry).run(
            "继续", history=history, ctx=ToolContext("A", "1", todos)
        )
        self.assertEqual(second.status, "client_error")     # 脚本已耗尽，说明只请求了一次
        self.assertEqual(check_pairs(client.calls[-1]["messages"]), [])
        skipped = [m for m in result.messages if m.get("tool_call_id") == "c2"]
        self.assertEqual(len(skipped), 1)
        payload = json.loads(skipped[0]["content"])
        self.assertTrue(payload["is_error"])
        self.assertEqual(payload["error"], "ToolExecutionSkipped")
        self.assertIn("未执行", payload["detail"])


class TestMaxModelCalls(unittest.TestCase):
    def test_cap_stops_model_calls_and_same_session_next_request_works(self):
        endless = call_message("cx", "calculator", {"op": "add", "a": 1, "b": 1})
        client = RoutingScriptedClient({
            "一直调用工具": [endless] * 10,
            "你好": [final("你好呀")],
        })
        registry = ToolRegistry()
        registry.register(calculator_spec())
        runtime = AgentRuntime(client, registry, max_model_calls=3)
        store = SessionStore()
        state = store.state("A", "1")

        first = runtime.run("一直调用工具", history=state.history,
                            ctx=store.context("A", "1"))
        self.assertEqual(first.status, "max_model_calls")
        self.assertEqual(first.model_calls, 3)
        self.assertEqual(len(client.calls), 3)              # 达上限后不再请求模型
        self.assertEqual(len(first.tool_executions), 3)
        self.assertIsNone(first.answer)
        self.assertIn("上限", first.user_message)

        state.history = [m for m in first.messages if m["role"] != "system"]
        second = runtime.run("你好", history=state.history,
                             ctx=store.context("A", "1"))
        self.assertEqual(second.status, "ok")               # 同一会话下一条正常
        self.assertEqual(second.model_calls, 1)
        self.assertEqual(second.answer, "你好呀")
        self.assertEqual(len(client.calls), 4)
        self.assertNotEqual(first.trace_id, second.trace_id)  # 每次请求独立 traceId


if __name__ == "__main__":
    unittest.main()
