"""异常边界、脚本路由与进程退出码，全部离线。"""
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from agent.client import ModelClientError, RoutingScriptedClient, client_from_env
from agent.context import check_pairs
from agent.loop import AgentRuntime
from agent.tools import build_registry
from tests.test_faults import call_message, final, make


def calc(cid):
    return call_message(cid, "calculator", {"op": "mul", "a": 12, "b": 7})


class TestProtocolEdges(unittest.TestCase):
    def test_failed_attempts_are_counted(self):
        for script in ([], [calc("a")]):
            with self.subTest(steps=len(script)):
                client, runtime = make(script)
                result = runtime.run("算")
                self.assertEqual(result.status, "client_error")
                self.assertEqual(result.model_calls, len(client.calls))
                self.assertEqual(result.model_calls, len(script) + 1)

    def test_one_batch_one_step(self):
        batch = calc("a")
        batch["tool_calls"] += calc("b")["tool_calls"]
        client = RoutingScriptedClient({"算": [batch, final("完成")]})
        result = AgentRuntime(client, build_registry()).run("算", [dict(role="user", content="旧"),
                                                                  calc("old"), self.tool("old")])
        self.assertEqual(result.answer, "完成")
        self.assertEqual((len(client.calls), result.model_calls), (2, 2))
        self.assertEqual([e.result for e in result.tool_executions], [{"result": 84}]*2)
        self.assertEqual(check_pairs(client.calls[-1]["messages"]), [])

    @staticmethod
    def tool(cid):
        return {"role": "tool", "tool_call_id": cid, "content": "{}"}

    def test_pairs(self):
        a, b = self.tool("a"), self.tool("b")
        batch = calc("a")
        batch["tool_calls"] += calc("b")["tool_calls"]
        for invalid in ([a], [batch], [batch, a], [batch, b, a], [a, batch, a, b]):
            with self.subTest(invalid=invalid):
                self.assertTrue(check_pairs(invalid))
        self.assertEqual(check_pairs([batch, a, b]), [])
        b["content"] = '{"is_error":true,"error":"ToolExecutionSkipped"}'
        self.assertEqual(check_pairs([batch, a, b]), [])

    def test_invalid_json_and_huge_number_do_not_execute(self):
        for args in ('{"a":' + "1"*5000 + '}', '{"a":'):
            with self.subTest(length=len(args)):
                bad = calc("x")
                bad["tool_calls"][0]["function"]["arguments"] = args
                client, runtime = make([bad, calc("good"), final("84")])
                result = runtime.run("错误")
                self.assertEqual(result.status, "invalid_response")
                self.assertEqual(result.tool_executions, [])
                self.assertEqual(len(client.calls), 1)
                self.assertEqual(runtime.run("正常").tool_executions[0].result, {"result": 84})


class TestCli(unittest.TestCase):
    def run_cli(self, *args, lines="", launcher=None):
        cmd = launcher or [sys.executable, "-B", "cli.py"]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_", "DEEPSEEK_"))}
        env.update(PYTHONUTF8="1", DEEPSEEK_API_KEY="offline-placeholder")
        proc = subprocess.run([*cmd, "--script", "examples/script_conversation.json", *args],
                              capture_output=True, input=lines, encoding="utf-8", errors="replace",
                              env=env, timeout=15)
        self.assertNotIn("Traceback", proc.stderr)
        return proc

    def test_one_shot_and_repl_recovery(self):
        self.assertEqual(self.run_cli("列出我的待办").returncode, 0)
        self.assertEqual(self.run_cli("缺脚本").returncode, 1)
        proc = self.run_cli(lines="缺脚本\n列出我的待办\n/quit\n")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("status=client_error model_calls=1", proc.stdout)
        self.assertIn("status=ok model_calls=2", proc.stdout)

    def test_invalid_cli_arguments(self):
        for arg, value in [("--max-model-calls", "0"), ("--history-budget", "-1"),
                           ("--keep-recent-turns", "0"), ("--max-tool-content-chars", "-2"),
                           ("--summary-max-chars", "0"), ("--context-max-chars", "0"),
                           ("--tool-timeout", "nan"), ("--tool-timeout", "inf"),
                           ("--tool-timeout", "0"), ("--tool-timeout", "-1"),
                           ("--script", "missing-file.json")]:
            with self.subTest(arg=arg, value=value):
                self.assertEqual(self.run_cli(arg, value).returncode, 2)

    def test_http_timeout_configuration(self):
        for value in ("0", "-1", "inf", "nan", "bad"):
            with self.subTest(value=value), patch.dict(os.environ, {
                "AGENT_API_BASE": "https://example.invalid", "AGENT_MODEL": "offline",
                "AGENT_API_KEY": "offline-placeholder", "AGENT_TIMEOUT": value,
            }, clear=True):
                with self.assertRaises(ModelClientError):
                    client_from_env()

    @unittest.skipUnless(shutil.which("powershell.exe"), "Windows PowerShell only")
    def test_ps_exit_code(self):
        ps = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "run.ps1"]
        self.assertEqual(self.run_cli("missing", launcher=ps).returncode, 1)
        self.assertEqual(self.run_cli("--max-model-calls", "0", launcher=ps).returncode, 2)
