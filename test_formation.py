"""Synthetic conversations only."""
import unittest
from unittest.mock import patch
import httpx
import test_core
import test_retrieval
from formation import extract
from retrieval import fade


class Formation(unittest.TestCase):
    setUp = test_core.TestCore.setUp
    chat = test_core.TestCore.chat
    lookup = test_retrieval.Retrieval.lookup

    def receipt(self, source):
        return self.c.get(self.path+"/memory/formation/"+source).json()["action"]

    def test_revision(self):
        with patch("gateway.httpx.post", return_value=test_core.ok("收到")) as http:
            for key in ("a","a","b"):
                self.assertEqual(self.chat(key,"我最喜欢喝红茶。").status_code,200)
            self.chat("c","我现在最喜欢喝绿茶")
            self.assertEqual(http.call_count,3)
        self.assertEqual([self.receipt(i) for i in "abc"],["created","duplicate","revised"])
        current=self.lookup("最喜欢的饮料")[0]
        self.assertEqual(current["revision"],2)
        self.assertEqual(current["fact"],"我记得对方最喜欢喝绿茶。")
        self.assertEqual(self.lookup("第一次最喜欢的饮料")[0]["source"],"a")
        self.assertEqual(self.c.get("/residents/"+self.d+"/memory/formation/a").status_code,404)

    def test_manual(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("收到")):
            self.chat("a","叫我小蓝")
            for key,fact in [("b","我记得称呼是蓝"),("c","")]:
                result=self.c.post(self.path+"/memory",json=dict(topic="称呼",source="a",fact=fact))
                self.assertEqual(result.status_code,200)
                self.chat(key,"叫我小白")
                self.assertEqual(self.receipt(key),"protected")
        self.assertEqual(self.lookup("称呼"),[])

    def test_no_capture(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("我喜欢春天")):
            self.c.post(self.path+"/chat",json=dict(text="叫我小蓝",request_id="a",auto_memory=False))
            with patch.dict("os.environ",AUTO_MEMORY="0"):
                self.chat("b","叫我小绿")
            self.chat("c","你好")
        self.assertEqual([self.receipt(i) for i in "abc"],["no_record"]*3)
        self.assertEqual(self.lookup("春天"),[])

    def test_failed(self):
        with patch("gateway.httpx.post",return_value=httpx.Response(502)):
            self.assertEqual(self.chat("fail","我喜欢春天").status_code,503)
        self.assertEqual(self.c.get(self.path+"/memory/formation/fail").status_code,404)

    def test_guard(self):
        for text in ("我喜欢什么","我最喜欢喝的饮料是什么","叫我小蓝吗","我梦见我喜欢猫",
                     "我喜欢梦里的猫","我喜欢密码123456","我喜欢猫，别记","我喜欢猫？"):
            self.assertIsNone(extract(text,"x"),text)
        self.assertEqual(extract("我喜欢猫","x")[1].topic,extract("我不再喜欢猫","y")[1].topic)

    def test_age(self):
        age=86400000*180
        low=dict(event_ms=0,importance=1)
        self.assertEqual(fade(low,0),0)
        self.assertGreater(fade(low,age),fade(dict(low,importance=5),age))

    def test_old_correction_does_not_lock_current(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("好")):
            self.chat("a","我最喜欢喝红茶")
            self.chat("b","我最喜欢喝绿茶")
            self.assertEqual(self.c.post(self.path+"/memory",json=dict(
                topic="最喜欢的饮料",source="a",fact="原来喜欢白茶")).status_code,200)
            self.assertEqual(self.lookup("最喜欢的饮料")[0]["source"],"b")
            self.chat("c","我最喜欢喝乌龙茶")
            self.assertEqual(self.receipt("c"),"revised")
            self.assertEqual(self.lookup("最喜欢的饮料")[0]["source"],"c")

    def test_ambiguous(self):
        for text in ("我喜欢喝茶才怪","我喜欢猫但讨厌狗","我喜欢过你","我喜欢喝茶和你无关"):
            self.assertIsNone(extract(text,"x"))
