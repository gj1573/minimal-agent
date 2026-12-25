"""离线测试：集中构造模型输入、历史预算压缩、两类追问。

刻意调小 history_max_messages 触发压缩；检查实际构造的消息与工具状态。
"""
from __future__ import annotations

import json
import unittest

from agent.client import ScriptedModelClient
from agent.context import (
    SUMMARY_PREFIX,
    ContextConfig,
    build_model_input,
    check_pairs,
)
from agent.loop import SYSTEM_PROMPT, AgentRuntime
from agent.session import SessionStore
from agent.tools import build_registry

CHAIN_TEXT = "查一下商品 P100 的单价，算 3 件总价，记成采购待办"
FOLLOWUP_TEXT = "改成 5 件呢？只算价格。"


def tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(arguments, ensure_ascii=False)},
        }],
    }


def final(text: str) -> dict:
    return {"content": text}


def chain_script() -> list[dict]:
    return [
        tool_call("c1", "search", {"query": "P100"}),
        tool_call("c2", "calculator", {"op": "mul", "a": 80, "b": 3}),
        tool_call("c3", "todo", {"op": "add", "item": "采购 P100 3 件，总价 240 元"}),
        final("P100 单价 80 元，3 件共 240 元，已记为采购待办。"),
    ]


def scrub(messages: list[dict]) -> str:
    """脱敏样例：只显示角色、工具名/ID 前缀与截断后的内容，不显示密钥或完整正文。"""
    def short(value, limit=50):
        s = str(value if value is not None else "").replace("\n", " ")
        return s[:limit] + ("…" if len(s) > limit else "")

    lines = []
    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            desc = "tool_calls=" + ",".join(
                f"{t.get('function', {}).get('name', '?')}#{str(t.get('id'))[:12]}"
                for t in m["tool_calls"]
            )
        elif role == "tool":
            desc = f"tool_call_id={str(m.get('tool_call_id'))[:12]} content={short(m.get('content'))}"
        else:
            desc = f"content={short(m.get('content'))}"
        lines.append(f"  {role}: {desc}")
    return "\n".join(lines)


class Harness:
    """与 CLI 相同的历史写回逻辑，但使用刻意调小的预算。"""

    def __init__(self, script: list[dict], *, budget: int = 4,
                 keep_recent: int = 1, max_model_calls: int = 8,
                 tool_chars: int = 2000) -> None:
        self.client = ScriptedModelClient(script)
        self.config = ContextConfig(
            history_max_messages=budget,
            keep_recent_turns=keep_recent,
            max_tool_content_chars=tool_chars,
        )
        self.runtime = AgentRuntime(self.client, build_registry(),
                                    max_model_calls=max_model_calls,
                                    context_config=self.config)
        self.store = SessionStore()
        self.user, self.win = "A", "1"
        self.all_inputs: list[list[dict]] = []

    def switch(self, user: str, win: str) -> None:
        self.user, self.win = user, win

    def once(self, text: str):
        state = self.store.state(self.user, self.win)
        result = self.runtime.run(text, history=state.history,
                                  ctx=self.store.context(self.user, self.win))
        state.history = [m for m in result.messages if m["role"] != "system"]
        self.all_inputs.extend(result.model_inputs)
        return result

    def blob(self, messages: list[dict]) -> str:
        return json.dumps(messages, ensure_ascii=False)


def assert_single_system(test: unittest.TestCase, messages: list[dict]) -> None:
    systems = [m for m in messages if m.get("role") == "system"]
    test.assertEqual(len(systems), 1)
    test.assertEqual(systems[0]["content"], SYSTEM_PROMPT)


class TestPureChatFollowup(unittest.TestCase):
    def test_code_name_survives_compaction(self):
        h = Harness([
            final("好的，代号是青柠。"),      # 方案代号叫青柠
            final("今天天气不错。"),          # 无关对话
            final("好的，聊聊别的。"),
            final("没什么了。"),
            final("方案代号叫青柠。"),        # 代号是什么？
        ], budget=4, keep_recent=1)
        for text in ("方案代号叫青柠", "随便聊聊天气", "再聊点别的", "还有呢"):
            h.once(text)
        self.assertEqual(len(h.store.state("A", "1").history), 8)  # 压缩前完整历史

        result = h.once("代号是什么？")
        built = result.model_inputs[0]
        self.assertLess(len(built), 1 + 8 + 1)              # 确实发生压缩
        assert_single_system(self, built)
        self.assertNotIn("青柠", built[0]["content"])       # 摘要没被提升为 system 指令
        summaries = [m for m in built if m.get("role") == "user"
                     and str(m.get("content", "")).startswith(SUMMARY_PREFIX)]
        self.assertEqual(len(summaries), 1)                  # 摘要是历史数据（user 角色）
        self.assertIn("青柠", summaries[0]["content"])      # 关键锚点仍在
        self.assertEqual(built[-1], {"role": "user", "content": "代号是什么？"})
        self.assertIn("还有呢", self.h_blob(built))          # 近期轮次完整保留
        self.assertIn("没什么了。", self.h_blob(built))
        self.assertEqual(check_pairs(built), [])
        self.assertEqual(result.status, "ok")
        self.assertIn("青柠", result.answer)

    @staticmethod
    def h_blob(messages):
        return json.dumps(messages, ensure_ascii=False)

    def test_compaction_before_after_sample(self):
        """打印一次压缩前后的脱敏消息样例，并断言关键结构。"""
        h = Harness([final("a"), final("b"), final("c"), final("d"), final("e")],
                    budget=4, keep_recent=1)
        for text in ("方案代号叫青柠", "聊点天气", "再聊点别的", "还有呢"):
            h.once(text)
        before = h.store.state("A", "1").history
        result = h.once("代号是什么？")
        after = result.model_inputs[0]
        print("\n--- 压缩前（会话完整历史，脱敏，8 条）---")
        print(scrub(before))
        print("--- 压缩后（实际构造的模型输入，脱敏，%d 条）---" % len(after))
        print(scrub(after))
        self.assertEqual(len(before), 8)
        self.assertLess(len(after), len(before))
        self.assertEqual(check_pairs(before), [])
        self.assertEqual(check_pairs(after), [])
        assert_single_system(self, after)


class TestToolFollowup(unittest.TestCase):
    def test_price_followup_after_compaction(self):
        script = chain_script() + [
            final("好的。"),                                   # 无关对话
            final("好。"),
            tool_call("c4", "calculator", {"op": "mul", "a": 80, "b": 5}),
            final("80 × 5 = 400 元"),
        ]
        h = Harness(script, budget=6, keep_recent=1)
        first = h.once(CHAIN_TEXT)
        self.assertEqual([(e.tool_name, e.arguments) for e in first.tool_executions], [
            ("search", {"query": "P100"}),
            ("calculator", {"op": "mul", "a": 80, "b": 3}),
            ("todo", {"op": "add", "item": "采购 P100 3 件，总价 240 元"}),
        ])
        h.once("聊点别的")
        h.once("再聊一句")
        self.assertEqual(len(h.store.state("A", "1").history), 12)

        result = h.once(FOLLOWUP_TEXT)
        built = result.model_inputs[0]
        blob = h.blob(built)
        self.assertIn("P100", blob)          # 模型输入仍有商品编号
        self.assertIn("80", blob)            # 与单价
        self.assertIn("unit_price", blob)
        assert_single_system(self, built)
        self.assertEqual(check_pairs(built), [])
        self.assertTrue(any(SUMMARY_PREFIX in str(m.get("content", ""))
                            for m in built if m.get("role") == "user"))

        # 只重新计算，不重复新增待办；结果 400 元
        self.assertEqual(len(result.tool_executions), 1)
        execution = result.tool_executions[0]
        self.assertEqual((execution.tool_name, execution.arguments),
                         ("calculator", {"op": "mul", "a": 80, "b": 5}))
        self.assertEqual(execution.result, {"result": 400})
        self.assertIn("400", result.answer)
        self.assertEqual(check_pairs(result.model_inputs[1]), [])

        # 待办以会话中的工具状态为准，数量不变
        todos = h.store.state("A", "1").todos
        self.assertEqual(len(todos), 1)
        self.assertIn("240", todos[0]["text"])
        # 第二次模型输入实际包含匹配 ID 的 400
        second = result.model_inputs[1]
        matched = [m for m in second if m.get("role") == "tool"
                   and m.get("tool_call_id") == "c4"]
        self.assertEqual(json.loads(matched[0]["content"]), {"result": 400})


class TestIsolationAndLimits(unittest.TestCase):
    def test_other_window_model_inputs_are_clean(self):
        h = Harness([final("好的，青柠。")] + chain_script() + [final("你好！")],
                    budget=4, keep_recent=1)
        h.once("方案代号叫青柠")
        h.once(CHAIN_TEXT)
        h.switch("B", "1")
        result = h.once("你好")
        blob = h.blob(result.model_inputs[0])
        self.assertNotIn("青柠", blob)
        self.assertNotIn("P100", blob)
        self.assertEqual(h.store.state("B", "1").todos, [])
        assert_single_system(self, result.model_inputs[0])

    def test_two_limits_are_independent(self):
        """循环步数上限与历史预算分别配置，互不干扰。"""
        endless = tool_call("cx", "calculator", {"op": "add", "a": 1, "b": 1})
        h = Harness([endless] * 3 + [final("done")], budget=4,
                    keep_recent=1, max_model_calls=3)
        self.assertEqual(h.runtime._max_model_calls, 3)
        self.assertEqual(h.config.history_max_messages, 4)
        result = h.once("一直调用工具")
        self.assertEqual(result.status, "max_model_calls")
        self.assertEqual(result.model_calls, 3)
        self.assertEqual(len(result.model_inputs), 3)
        # 再发一条直接回答的请求，循环重新计数（历史预算不影响步数上限）
        result2 = h.once("你好")
        self.assertEqual(result2.model_calls, 1)
        self.assertEqual(result2.status, "ok")

    def test_oversized_single_tool_result_is_truncated_in_content_only(self):
        """单个超长工具结果：只截内容，不删消息、不断开配对，完整历史不受影响。"""
        long_content = json.dumps({"result": "x" * 500}, ensure_ascii=False)
        history = [
            {"role": "user", "content": "查点东西"},
            tool_call("c_long", "search", {"query": "P100"}),
            {"role": "tool", "tool_call_id": "c_long", "content": long_content},
            {"role": "assistant", "content": "查到了"},
        ]
        cfg = ContextConfig(history_max_messages=20, max_tool_content_chars=60)
        built = build_model_input(system_prompt=SYSTEM_PROMPT, history=history,
                                  current_user_text="还有吗？", loop_messages=[],
                                  config=cfg)
        self.assertEqual(len(built), len(history) + 2)
        self.assertEqual(check_pairs(built), [])
        tool_msg = [m for m in built if m.get("role") == "tool"][0]
        self.assertEqual(tool_msg["tool_call_id"], "c_long")
        self.assertIn("已截断", tool_msg["content"])
        self.assertIn("原长", tool_msg["content"])
        self.assertLess(len(tool_msg["content"]), len(long_content))
        self.assertEqual(history[2]["content"], long_content)  # 会话完整历史未被改动


if __name__ == "__main__":
    unittest.main()
