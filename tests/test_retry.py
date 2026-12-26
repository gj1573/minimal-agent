"""离线检验实际写入、显式重放与 CLI 的窗口绑定。"""
import io
import time
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from unittest.mock import Mock, patch

import cli
from agent.client import ScriptedModelClient
from agent.context import check_pairs
from agent.loop import AgentRuntime
from agent.session import SessionStore
from agent.tools import ToolRegistry, todo_handler, todo_spec
from tests.test_faults import call_message, final


def add(cid="c", item="周报"):
    return call_message(cid, "todo", {"op": "add", "item": item})


class TestRetry(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.ctx = self.store.context("A", "1")
        self.handler = Mock(wraps=todo_handler)

    def runtime(self, script, cap=8, timeout=None):
        registry = ToolRegistry(timeout_s=timeout)
        registry.register(replace(todo_spec(), handler=self.handler))
        self.client = ScriptedModelClient(script)
        return AgentRuntime(self.client, registry, max_model_calls=cap)

    def test_partial_success(self):
        for status, cap, tail in [("max_model_calls", 1, []), ("client_error", 2, []),
                                  ("invalid_response", 2, [{}])]:
            with self.subTest(status=status):
                ctx = self.store.context("A", status)
                result = self.runtime([add()] + tail, cap).run("记", ctx=ctx)
                self.assertEqual(result.status, status)
                self.assertIsNone(result.answer)
                self.assertEqual(len(ctx.todos), 1)
                self.assertIn("已写入", result.user_message)
                self.assertIn("/todos", result.user_message)
                self.assertNotIn("重试", result.user_message)
        self.assertEqual(self.handler.call_count, 3)

    def test_replay_conflict_isolation_and_new_input(self):
        runtime = self.runtime([add()] * 4, 1)
        first = runtime.run("记", ctx=self.ctx, request_id="id")
        history = first.messages[1:]
        for text in ("记", "其他"):
            replay = runtime.run(text, history, self.ctx, request_id="id")
            self.assertEqual(replay.model_calls, 0)
            self.assertEqual(replay.messages[1:], history)
            self.assertIn("已写入" if text == "记" else "冲突", replay.user_message)
        self.assertEqual(self.handler.call_count, 1)
        self.assertEqual(len(self.ctx.todos), 1)
        for scope in (("A", "2"), ("B", "1")):
            ctx = self.store.context(*scope)
            runtime.run("记", ctx=ctx, request_id="id")
            self.assertEqual(len(ctx.todos), 1)
        runtime.run("记", ctx=self.ctx, request_id="new")
        self.assertEqual(len(self.ctx.todos), 2)
        self.assertEqual(self.handler.call_count, 4)
        self.assertEqual(len(self.client.calls), 4)

    def test_completed_write_and_read_only_retry(self):
        runtime = self.runtime([add(), final("好了"), final("回答"), final("重答")])
        self.assertEqual(runtime.run("记", ctx=self.ctx, request_id="a").answer, "好了")
        replay = runtime.run("记", ctx=self.ctx, request_id="a")
        self.assertIn("已写入", replay.user_message)
        self.assertEqual(self.handler.call_count, 1)
        self.assertEqual(len(self.ctx.todos), 1)
        for expected in ("回答", "重答"):
            self.assertEqual(runtime.run("问", ctx=self.ctx, request_id="b").answer, expected)

    def test_mixed_write_outcomes_block_replay(self):
        def slow(args, ctx):
            result = todo_handler(args, ctx)
            if args["item"] == "慢":
                time.sleep(0.15)
            return result

        self.handler.side_effect = slow
        batch = add()
        for cid, item in [("bad", ""), ("slow", "慢"), ("skip", "跳过")]:
            batch["tool_calls"].extend(add(cid, item)["tool_calls"])
        runtime = self.runtime([batch], timeout=0.03)
        for _ in range(2):
            result = runtime.run("多条", ctx=self.ctx, request_id="batch")
            self.assertEqual(result.status, "uncertain_write")
            for word in ("已写入", "失败", "不确定"):
                self.assertIn(word, result.user_message)
            self.assertEqual(check_pairs(result.messages), [])
        self.assertEqual(self.handler.call_count, 3)
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(len(self.ctx.todos), 2)

    def test_cli_retry_per_window(self):
        text = "记一条写周报的待办"
        lines = [text, "/win 2", "/retry", "/win 1", "/retry", "/todos", text, "/todos", "/quit"]
        with patch("builtins.input", side_effect=lines), redirect_stdout(io.StringIO()) as out:
            cli.main(["--script", "examples/script_conversation.json", "--max-model-calls", "1"])
        output = out.getvalue()
        self.assertIn("model_calls=0 tool_executions=0", output)
        self.assertEqual(output.count("[todo_A_1_1]"), 2)
        self.assertEqual(output.count("[todo_A_1_2]"), 1)
        self.assertNotIn("todo_A_1_3", output)
