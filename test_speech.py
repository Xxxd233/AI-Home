from contextlib import contextmanager
import json
import os
import unittest
from unittest.mock import patch

import httpx

import speech
import store
import test_hearing
import test_spending


class Speech(unittest.TestCase):
    cap=test_spending.Spending.cap
    view=test_spending.Spending.view

    def setUp(self):
        test_spending.Spending.setUp(self)
        routes=[]
        with store.db() as q:
            for n,r in enumerate((self.f,self.d)):
                routes.append(dict(self.routes[n],resident=r,voice=f"speaker{n}",
                                   instructions=True,usd_per_million_chars=10))
                q("INSERT INTO turn VALUES(?,?,?,?,?,?,?,?)",r,"reply",1,
                  "隐私问题","晚安。" if not n else "好！","mock","[]",self.stamp)
        self.enterContext(patch.dict(os.environ,TTS_PROVIDERS=json.dumps(routes)))
        self.url_tts=self.path+"/speech"
        self.stop=self.url_tts+"/reply/stop"
        self.sent=[]
        self.during=None
        self.data=test_hearing.clip()

        @contextmanager
        def stream(method,url,**kw):
            self.sent.append(kw["json"])
            if self.during:
                self.during()
            yield httpx.Response(200,content=self.data)
        self.enterContext(patch("speech.httpx.stream",stream))

    def say(self):
        return self.c.post(self.url_tts+"/reply")

    def test_voices(self):
        self.cap(1000)
        result=self.say()
        self.assertEqual(result.content,self.data)
        self.assertEqual(result.headers["cache-control"],"no-store")
        self.assertEqual(self.say().status_code,409)
        self.assertEqual(self.c.post("/residents/"+self.d+"/speech/reply").status_code,200)
        self.assertEqual([b["voice"] for b in self.sent],["speaker0","speaker1"])
        self.assertEqual([b["speed"] for b in self.sent],[0.9,1.06])
        self.assertNotIn("隐私问题",str(self.sent))
        self.assertEqual(self.c.get(self.url_tts).json()["estimated_microusd"],30)
        self.assertEqual(self.view()["spent_microusd"],50)

    def test_limits(self):
        self.assertEqual(self.say().status_code,409)
        self.cap(29)
        self.assertEqual(self.say().status_code,409)
        self.assertFalse(self.sent)
        self.cap(30)
        self.assertEqual(self.say().status_code,200)

    def test_stop_before_dispatch(self):
        self.cap(1000)
        def interrupt(*a,**kw):
            self.assertTrue(speech.stop(self.f))
            return True
        with patch("speech.spending.permits_dispatch",side_effect=interrupt):
            self.assertEqual(self.say().status_code,409)
        self.assertFalse(self.sent)
        self.assertEqual(self.view()["held_microusd"],0)
        self.assertEqual(self.say().status_code,200)

    def test_stop_after_dispatch(self):
        self.cap(1000)
        self.during=lambda:self.c.post(self.stop)
        self.assertEqual(self.say().status_code,409)
        self.assertEqual(self.say().status_code,409)
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.c.get(self.url_tts).json()["held_microusd"],30)

    def test_invalid_audio(self):
        self.cap(1000)
        self.data=b"invalid"
        self.assertEqual(self.say().status_code,502)
        self.assertEqual(self.say().status_code,409)
        self.assertEqual(len(self.sent),1)

    def test_auto_and_disabled(self):
        with patch.dict(os.environ,TTS_PROVIDERS="[]"):
            self.assertEqual(self.say().status_code,409)
        with store.db() as q:
            q("UPDATE turn SET answer=? WHERE resident=?","https://example.invalid",self.f)
        self.assertEqual(self.c.post(self.url_tts+"/reply?auto=true").status_code,204)
        self.assertFalse(self.sent)

    def test_private_auto(self):
        self.cap(1000)
        for text in ("HTTPS://example.invalid/p","甲\r乙","甲\u2028乙"):
            with store.db() as q:
                q("UPDATE turn SET answer=? WHERE resident=?",text,self.f)
            self.assertEqual(self.c.post(self.url_tts+"/reply?auto=true").status_code,204)
        self.assertFalse(self.sent)

    def test_auto_sensitive_links_not_billed(self):
        self.cap(1000)
        for text in ("www.example.invalid/x","mailto:name@example.invalid","FTP://x/y","看一下example.com"):
            with store.db() as q:
                q("UPDATE turn SET answer=? WHERE resident=?",text,self.f)
            self.assertEqual(self.c.post(self.url_tts+"/reply?auto=true").status_code,204)
        self.assertFalse(self.sent)
        self.assertEqual(self.view()["calls"],0)
        self.assertEqual(self.view()["held_microusd"],0)
        with store.db() as q:
            q("UPDATE turn SET answer=? WHERE resident=?","晚安。",self.f)
        self.assertEqual(self.c.post(self.url_tts+"/reply?auto=true").status_code,200)

    def test_idn_and_prose(self):
        self.cap(50000)
        for text in ("例子.中国","公司.网络","例子。中国","example.公司","工资单.中国?code=demo","私密．香港","例子.рф"):
            with self.subTest(text=text):
                self.assertTrue(speech.private_text(text))
        for text in ("温度 36.5 度","3.14","Note: tea time","A/B","明天见。OK！","AI：早上好"):
            with self.subTest(text=text):
                self.assertFalse(speech.private_text(text))

    def test_no_diary_tts(self):
        self.cap(1000)
        with store.db() as q:
            q("INSERT INTO chat_options VALUES(?,?,?)",self.f,"reply",'{"screening":"x"}')
        self.assertIn(self.say().status_code,(403,409))
        self.assertFalse(self.sent)
