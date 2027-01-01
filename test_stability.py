"""Failure injection with temporary residents and mock providers."""
import unittest
from unittest.mock import patch
import httpx
import gateway
import interests
import test_core


class Stability(unittest.TestCase):
    setUp=test_core.TestCore.setUp
    chat=test_core.TestCore.chat

    def test_paused_without_memory(self):
        def send(key,text):
            return self.c.post(self.path+"/chat",json=dict(request_id=key,text=text,auto_memory=False))
        def state():
            return self.c.get(self.path+"/relationship").json()
        with patch("gateway.httpx.post",return_value=httpx.Response(502)):
            self.assertEqual(send("a","别再提了").status_code,503)
        self.assertTrue(state()["paused"])
        self.assertIsNone(state()["last"])
        with patch("gateway.httpx.post",return_value=test_core.ok("好")) as http:
            send("b","聊聊别的")
            self.assertIn("暂停",http.call_args.kwargs["json"]["messages"][0]["content"])
            send("c","可以继续聊了")
        self.assertFalse(state()["paused"])
        self.assertIsNone(state()["last"])

    def test_options(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("好")):
            self.chat("a","你好")
            self.assertEqual(self.c.post(self.path+"/chat",json=dict(
                request_id="a",text="你好",allow_reminder=True)).status_code,409)

    def test_truncated(self):
        truncated=httpx.Response(200,json={"choices":[{"message":{"content":"半句"},"finish_reason":"length"}],
                                        "usage":{"prompt_tokens":100,"completion_tokens":10}})
        with patch("gateway.httpx.post",side_effect=[truncated,test_core.ok("完整")]):
            self.assertEqual(self.chat("a").json()["answer"],"完整")
        trace=self.c.get(self.path+"/trace/a").json()
        self.assertEqual(trace["attempts"][0]["status"],"truncated")
        self.assertAlmostEqual(trace["known_usd"],0.00024)
        with patch("gateway.httpx.post",return_value=truncated):
            self.assertEqual(self.chat("b").status_code,503)
        self.assertEqual(len(self.c.get(self.path+"/records/turn").json()),1)

    def test_accounting_interrupted(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("收到")) as http:
            with patch("gateway.db",side_effect=[gateway.db(),gateway.db(),OSError("模拟记账失败")]):
                with self.assertLogs(level="ERROR"):
                    self.assertEqual(self.chat("a").status_code,409)
            self.assertEqual(self.chat("a").status_code,409)
            self.assertEqual(http.call_count,1)
            trace=self.c.get(self.path+"/trace/a").json()
            self.assertEqual(trace["attempts"][0]["status"],"pending")

    def test_abandoned(self):
        state=interests.defaults()
        interests.finish(state,1,"阅读",True)
        self.assertFalse(state["today"])
        interests.finish(state,2,"阅读",False)
        self.assertEqual(state["today"],{"阅读":1})
        self.assertEqual(state["strength"]["阅读"],3)
