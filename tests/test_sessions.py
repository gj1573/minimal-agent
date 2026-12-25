"""离线测试：三个工具 + (userId, sessionId) 隔离。

复用与 CLI 相同的会话切换/写回逻辑，交错操作 A/1、A/2、B/1，
检查工具真实入参与顺序、待办隔离，以及每次发给模型的历史不串窗口。
"""
from __future__ import annotations

import inspect
import json
import unittest
from pathlib import Path

from agent import loop as loop_module
from agent.client import RoutingScriptedClient, ScriptedModelClient
from agent.loop import AgentRuntime
from agent.session import SessionStore
from agent.tools import ToolContext, build_registry

CHAIN_TEXT = "查一下商品 P100 的单价，算 3 件总价，记成采购待办"
WEEKLY_TEXT = "记一条写周报的待办"
LIST_TEXT = "列出我的待办"


def load_scripts() -> dict:
    path = Path(__file__).resolve().parents[1] / "examples" / "script_conversation.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class Harness:
    """同一进程内模拟 CLI 的窗口切换与历史写回。"""

    def __init__(self) -> None:
        self.client = RoutingScriptedClient(load_scripts())
        self.store = SessionStore()
        self.runtime = AgentRuntime(self.client, build_registry())
        self.user, self.win = "A", "1"
        self.spans: list[dict] = []

    def switch(self, user: str, win: str) -> None:
        self.user, self.win = user, win

    def once(self, text: str):
        start = len(self.client.calls)
        state = self.store.state(self.user, self.win)
        ctx = self.store.context(self.user, self.win)  # 程序注入
        result = self.runtime.run(text, history=state.history, ctx=ctx)
        state.history = [m for m in result.messages if m["role"] != "system"]
        self.spans.append({
            "user": self.user, "win": self.win,
            "start": start, "end": len(self.client.calls), "text": text,
        })
        return result

    def messages_blob(self, span: dict) -> str:
        """只检查发给模型的 messages（历史）；tools 是程序固定注入的，另测。"""
        calls = self.client.calls[span["start"]:span["end"]]
        return json.dumps([c["messages"] for c in calls], ensure_ascii=False)


def full_scenario() -> Harness:
    h = Harness()
    h.once(CHAIN_TEXT)                 # A/1
    h.switch("A", "2"); h.once(WEEKLY_TEXT)   # A/2
    h.switch("B", "1"); h.once(LIST_TEXT)     # B/1
    h.switch("A", "1"); h.once(LIST_TEXT)     # 切回 A/1
    h.switch("A", "2"); h.once(LIST_TEXT)     # 切回 A/2
    return h


class TestToolChainAndSessionIsolation(unittest.TestCase):
    def test_interleaved_sessions_chain_and_todos(self):
        h = Harness()

        # A/1：验证 search → calculator → todo 的真实入参与调用顺序
        r1 = h.once(CHAIN_TEXT)
        chain = [(e.tool_name, e.arguments) for e in r1.tool_executions]
        self.assertEqual(chain, [
            ("search", {"query": "P100"}),
            ("calculator", {"op": "mul", "a": 80, "b": 3}),
            ("todo", {"op": "add", "item": "采购 P100 3 件，总价 240 元"}),
        ])
        self.assertTrue(all(e.ok for e in r1.tool_executions))
        self.assertEqual(r1.tool_executions[0].result["result"]["unit_price"], 80)
        self.assertEqual(r1.tool_executions[1].result, {"result": 240})
        self.assertEqual(r1.status, "ok")
        self.assertEqual(len(h.store.state("A", "1").todos), 1)
        self.assertIn("240 元", h.store.state("A", "1").todos[0]["text"])

        # A/2：只添加"写周报"
        h.switch("A", "2")
        r2 = h.once(WEEKLY_TEXT)
        self.assertEqual([(e.tool_name, e.arguments) for e in r2.tool_executions],
                         [("todo", {"op": "add", "item": "写周报"})])
        self.assertEqual([t["text"] for t in h.store.state("A", "2").todos], ["写周报"])

        # B/1：待办为空
        h.switch("B", "1")
        r3 = h.once(LIST_TEXT)
        self.assertEqual(h.store.state("B", "1").todos, [])
        self.assertEqual(r3.tool_executions[0].result, {"count": 0, "items": []})

        # 切回 A/1：待办含 240 元采购项，且对话历史仍保留
        h.switch("A", "1")
        r4 = h.once(LIST_TEXT)
        items = r4.tool_executions[0].result["items"]
        self.assertEqual(len(items), 1)
        self.assertIn("240 元", items[0]["text"])
        back_span = h.spans[-1]
        blob = h.messages_blob(back_span)
        self.assertIn("P100", blob)
        self.assertIn("80", blob)  # 历史里的 search 工具结果仍在

        # A/2：只看到"写周报"
        h.switch("A", "2")
        r5 = h.once(LIST_TEXT)
        self.assertEqual([t["text"] for t in r5.tool_executions[0].result["items"]],
                         ["写周报"])

    def test_model_inputs_never_leak_across_windows(self):
        h = full_scenario()
        self.assertGreater(len(h.spans), 0)
        for span in h.spans:
            blob = h.messages_blob(span)   # 仅历史消息，不含固定 tools 定义
            key = (span["user"], span["win"])
            if key == ("A", "2"):
                for word in ("P100", "采购", "240"):
                    self.assertNotIn(word, blob, f"A/2 串入了 {word}")
            elif key == ("B", "1"):
                for word in ("P100", "采购", "240", "写周报"):
                    self.assertNotIn(word, blob, f"B/1 串入了 {word}")
            elif key == ("A", "1"):
                self.assertNotIn("写周报", blob, "A/1 串入了 A/2 的内容")
        # 每次请求都拿到了三个工具的完整 Schema（工具选择交给模型）
        schemas = [s["function"]["name"] for s in h.client.calls[0]["tools"]]
        self.assertEqual(schemas, ["calculator", "search", "todo"])


class TestContextInjection(unittest.TestCase):
    def test_schemas_have_no_scope_arguments(self):
        for spec in build_registry().schemas():
            props = set(spec["function"]["parameters"]["properties"])
            self.assertFalse(props & {"userId", "sessionId", "user_id", "session_id"})

    def test_model_cannot_choose_which_window_to_write(self):
        """模型在参数里自带 userId/sessionId 会被 Schema 拒绝，且不产生越权写入。"""
        client = ScriptedModelClient([
            {"content": None, "tool_calls": [{
                "id": "c_scope", "type": "function",
                "function": {"name": "todo", "arguments": json.dumps(
                    {"op": "add", "item": "越权写入", "userId": "B", "sessionId": "1"},
                    ensure_ascii=False)},
            }]},
            {"content": "参数被拒绝"},
        ])
        store = SessionStore()
        state = store.state("A", "1")
        state.todos.append({"id": "todo_A_1_1", "text": "采购 P100 3 件，总价 240 元"})
        runtime = AgentRuntime(client, build_registry())
        result = runtime.run("把这条加到 B 的窗口", history=state.history,
                             ctx=store.context("A", "1"))
        execution = result.tool_executions[0]
        self.assertFalse(execution.ok)
        self.assertIn("unexpected arguments", execution.result["error"])
        self.assertEqual(store.state("B", "1").todos, [])
        self.assertEqual(len(store.state("A", "1").todos), 1)

    def test_search_miss_returns_explicit_empty_result(self):
        ctx = ToolContext("A", "1", [])
        execution = build_registry().execute("search", {"query": "P999"}, "c1", ctx)
        self.assertTrue(execution.ok)
        self.assertFalse(execution.result["found"])
        self.assertIsNone(execution.result["result"])

    def test_loop_has_no_tool_name_dispatch(self):
        source = inspect.getsource(loop_module)
        for name in ("calculator", "search", "todo"):
            self.assertNotIn(name, source, f"循环里出现了按工具名 {name} 的分发")


if __name__ == "__main__":
    unittest.main()
