import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from agent import context
from agent.client import ScriptedModelClient
from agent.context import ContextConfig, check_pairs, compact_history
from agent.loop import AgentRuntime, SYSTEM_PROMPT
from agent.session import SessionStore
from agent.tools import ToolRegistry, build_registry, search_spec
from tests.test_context import tool_call, final


def size(messages):
    return len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


class TestBudget(unittest.TestCase):
    def test_history_sizes(self):
        cfg = ContextConfig(history_max_messages=4, keep_recent_turns=1)
        for n in (10, 100, 1000, 3000):
            with self.subTest(n=n):
                history = [{"role": "user", "content": "甲"*80},
                           {"role": "assistant", "content": "乙"*80}] * n
                built, _ = compact_history(history, cfg)
                self.assertLessEqual(len(built[0]["content"]), 3000)
                self.assertLess(sum(len(m["content"]) for m in built), 160*n)
                self.assertEqual(built[-2:], history[-2:])

    def test_no_request_if_user_does_not_fit(self):
        client = ScriptedModelClient([final("ok")])
        runtime = AgentRuntime(client, build_registry())
        for text in ("问" * 30000, "\n" * 13000):
            result = runtime.run(text)
            self.assertEqual((result.status, result.model_calls), ("context_limit", 0))
            self.assertIn("缩短", result.user_message)
            self.assertEqual(client.calls, [])

    def test_call_arguments_after_write_cannot_be_dropped(self):
        call = tool_call("x", "todo", {"op": "add", "item": "报"*2000})
        client = ScriptedModelClient([call, final("ok")])
        store = SessionStore()
        runtime = AgentRuntime(client, build_registry(),
                               context_config=ContextConfig(context_max_chars=900))
        result = runtime.run("记", ctx=store.context("A", "1"))
        self.assertEqual((result.status, result.model_calls), ("context_limit", 1))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(store.state("A", "1").todos), 1)
        self.assertIn("已写入", result.user_message)
        self.assertIn("缩短", result.user_message)
        self.assertEqual(check_pairs(result.messages), [])

    def test_protected_large_results_retain_status_and_pair(self):
        for failure in (True, False):
            def large(args, ctx):
                if failure:
                    raise ValueError("错"*5000)
                return {"found": False, "message": "\n"*5000}

            registry = ToolRegistry()
            registry.register(replace(search_spec(), handler=large))
            client = ScriptedModelClient([tool_call("a", "search", {"query": "x"}), final("好")])
            cfg = ContextConfig(context_max_chars=850)
            result = AgentRuntime(client, registry, context_config=cfg).run("查")
            self.assertEqual(result.status, "ok")
            for record in client.calls:
                self.assertLessEqual(size(record["messages"]), 850)
                self.assertEqual(check_pairs(record["messages"]), [])
            content = client.calls[1]["messages"][-1]["content"]
            self.assertIn("已截断", content)
            data = json.loads(content)
            self.assertEqual(data.get("is_error", False), failure)
            if not failure:
                self.assertFalse(data["found"])
            self.assertGreater(len(result.messages[-2]["content"]), 5000)

    def test_long_history_repeated_compaction_and_isolation(self):
        store = SessionStore()
        state = store.state("A", "1")
        state.history = [
            {"role": "user", "content": "说明"*100 + "项目代号为云杉。"},
            final("收到") | {"role": "assistant"},
            {"role": "user", "content": "查货"},
            tool_call("sku", "search", {"query": "K789"}),
            {"role": "tool", "tool_call_id": "sku",
             "content": json.dumps({"result": {"sku": "K789", "unit_price": 37}})},
        ] + [{"role": "user", "content": "聊天"*40}, {"role": "assistant", "content": "好"}]*100
        calc = tool_call("c", "calculator", {"op": "mul", "a": 37, "b": 2})
        client = ScriptedModelClient([final("云杉"), calc, final("74"), final("你好")])
        cfg = ContextConfig(history_max_messages=4, keep_recent_turns=1,
                            summary_max_chars=180, context_max_chars=950)
        runtime = AgentRuntime(client, build_registry(), context_config=cfg)
        for question in ("代号是什么？", "两件呢？"):
            with patch.object(context, "split_turns", wraps=context.split_turns) as split:
                result = runtime.run(question, state.history, store.context("A", "1"))
                self.assertLessEqual(sum(len(c.args[0]) > 100 for c in split.call_args_list), 1)
            state.history = result.messages[1:]
            self.assertEqual(result.status, "ok")
        for record in client.calls:
            built = record["messages"]
            self.assertLessEqual(size(built), 950)
            self.assertEqual(check_pairs(built), [])
            self.assertEqual(built[0]["content"], SYSTEM_PROMPT)
            self.assertEqual(built[1]["role"], "user")
            self.assertLessEqual(len(built[1]["content"]), 180)
            for fact in ("云杉", "K789", "unit_price", "37"):
                self.assertIn(fact, built[1]["content"])
        runtime.run("你好", ctx=store.context("A", "2"))
        self.assertNotIn("云杉", str(client.calls[-1]))
        self.assertNotIn("K789", str(client.calls[-1]))

    def test_single_recent_turn_too_long_is_summarized_as_a_unit(self):
        cfg = ContextConfig(context_max_chars=700)
        history = [{"role": "user", "content": "代号叫蓝莓"}, tool_call("a", "search", {"query": "X"*900}),
                   {"role": "tool", "tool_call_id": "a", "content": "{}"}]
        client = ScriptedModelClient([final("好")])
        AgentRuntime(client, build_registry(), context_config=cfg).run("问", history)
        sent = client.calls[0]["messages"]
        self.assertLessEqual(size(sent), 700)
        self.assertIn("蓝莓", str(sent))
        self.assertEqual(check_pairs(sent), [])

    def test_newly_dropped_facts_survive_a_full_summary(self):
        history = [{"role": "user", "content": "代号是云杉。"},
                   {"role": "assistant", "content": "收到"}]
        history += [{"role": "user", "content": "聊天"*50},
                    {"role": "assistant", "content": "好"}]*10
        history.append({"role": "user", "content": "代号是松竹。" + "大"*900})
        cfg = ContextConfig(history_max_messages=4, keep_recent_turns=1,
                            summary_max_chars=120, context_max_chars=500)
        sent, _ = compact_history(history, cfg)
        summary = sent[0]["content"]
        self.assertIn("松竹", summary)
        self.assertIn("云杉", summary)
        self.assertLess(summary.index("松竹"), summary.index("云杉"))
        self.assertLessEqual(len(summary), 120)
