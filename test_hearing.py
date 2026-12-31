import base64
import io
import json
import os
import unittest
import wave
from unittest.mock import patch

import httpx
import store
import test_core
import test_spending


def clip(frames=1600, rate=16000, sample=b"\x00\x40"):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setparams((1,2,rate,frames,"NONE","not compressed"))
        f.writeframes(sample*frames)
    return buf.getvalue()


class Hearing(unittest.TestCase):
    cap = test_spending.Spending.cap
    view = test_spending.Spending.view

    def setUp(self):
        test_spending.Spending.setUp(self)
        self.enterContext(patch.dict(os.environ,AUDIO_PROVIDERS=json.dumps([
            dict(self.routes[0], id="ear", model="native")])))
        self.post.return_value=test_core.ok('{"transcript":"你好","tone_guess":null}')

    def send(self, data=None, key="one", resident=None):
        return self.c.post("/residents/"+(resident or self.f)+"/audio/"+key,
            content=clip() if data is None else data,headers={"content-type":"audio/wav"})

    def test_private_and_metered(self):
        self.cap(1000000)
        result=self.send(clip()+b"hidden-name").json()
        self.assertEqual(result["measurements"],dict(duration_ms=100,peak_dbfs=-6.02,rms_dbfs=-6.02))
        self.assertEqual(result["transcript"],"你好")
        self.assertIsNone(result["tone_guess"])
        body=self.post.call_args.kwargs["json"]
        self.assertEqual(body["model"],"native")
        self.assertNotIn("tools",body)
        self.assertNotIn(self.f,json.dumps(body))
        audio=body["messages"][1]["content"][1]["input_audio"]
        self.assertEqual(base64.b64decode(audio["data"]),clip())
        self.assertEqual(self.send().status_code,409)
        self.post.assert_called_once()
        self.assertEqual(self.view()["spent_microusd"],120)
        self.assertEqual(self.send(resident=self.d).status_code,200)
        with store.db() as q:
            for table in ("turn","memory"):
                self.assertFalse(q(f"SELECT 1 FROM {table} WHERE resident=?",self.f))

    def test_validation(self):
        for bad in (clip(rate=8000),clip(480001),clip(sample=b"\0\0"),clip()[:-1],b"not wav"):
            self.assertEqual(self.send(bad).status_code,422)
        self.assertEqual(self.send(b"0"*1100000).status_code,413)
        with patch.dict(os.environ,AUDIO_PROVIDERS="[]"):
            self.assertEqual(self.send().status_code,409)
        self.assertEqual(self.send().status_code,409)
        self.cap(0)
        self.assertEqual(self.send().status_code,409)
        self.post.assert_not_called()

    def test_tone_requires_opt_in(self):
        self.cap(1000000)
        self.post.return_value=test_core.ok('{"transcript":"你好","tone_guess":"轻快"}')
        self.assertEqual(self.send().status_code,502)
        self.assertEqual(self.send(key="one?tone=true").status_code,409)
        self.assertEqual(self.send(key="two?tone=true").json()["tone_guess"],"轻快")

    def test_stop_and_failure(self):
        self.cap(1000000)
        with patch("spending.permits_dispatch",return_value=False):
            self.assertEqual(self.send().status_code,409)
        self.assertEqual(self.view()["held_microusd"],0)
        self.post.return_value=httpx.Response(503)
        self.assertEqual(self.send().status_code,503)
        self.assertEqual(self.send().status_code,409)
        self.post.assert_called_once()

    def test_reply_privacy(self):
        self.cap(1000000)
        self.post.return_value=test_core.ok(json.dumps(dict(
            transcript="我没事",tone_guess="似乎有点轻",reply="好，我在。")))
        result=self.send(key="talk/chat?tone=true").json()
        self.assertIsNone(result["source"])
        self.assertEqual(result["reply"],"好，我在。")
        self.assertEqual(self.send(key="talk").status_code,409)
        with store.db() as q:
            self.assertFalse(q("SELECT 1 FROM turn WHERE resident=?",self.f))
        saved=self.send(key="save/chat?tone=true&save_turn=true").json()
        with store.db() as q:
            row,=q("SELECT * FROM turn WHERE resident=?",self.f)
            self.assertEqual(row["request_id"],saved["source"])
            self.assertNotIn("似乎有点轻",str(row))
            self.assertFalse(q("SELECT 1 FROM memory WHERE resident=?",self.f))

    def test_selected_context(self):
        from home_memory import Note, save_note
        self.cap(1000000)
        with store.db() as q:
            for n,(r,key) in enumerate([(self.f,"selected"),(self.f,"note"),(self.d,"secret")],1):
                q("INSERT INTO turn VALUES(?,?,?,?,?,?,?,?)",r,key,n,key,"reply","mock","[]",self.stamp)
            save_note(q,self.f,Note(topic="颜色",source="note",fact="深绿色"),self.stamp)
            save_note(q,self.d,Note(topic="颜色",source="secret",fact="深蓝色"),self.stamp)
        self.assertEqual(self.send(key="a/chat?context_id=secret").status_code,404)
        self.assertEqual(self.send(key="a/chat?memory_source=secret").status_code,409)
        self.post.assert_not_called()
        self.post.return_value=test_core.ok('{"transcript":"你好","tone_guess":null,"reply":"你好呀"}')
        response=self.send(key="a/chat?context_id=selected&memory_source=note&save_turn=true")
        self.assertEqual(response.status_code,200,response.text)
        body=self.post.call_args.kwargs["json"]
        text=body["messages"][1]["content"][0]["text"]
        self.assertIn("selected",text)
        self.assertIn("深绿色",text)
        self.assertNotIn("深蓝色",text)
        self.assertNotIn("tools",body)
        with store.db() as q:
            save_note(q,self.f,Note(topic="颜色",source="note",fact=""),self.stamp)
        self.assertEqual(self.send(key="b/chat?memory_source=note").status_code,409)
        self.post.assert_called_once()

    def test_unclear(self):
        self.cap(1000000)
        self.post.return_value=test_core.ok('{"transcript":"","tone_guess":null,"reply":"猜测内容"}')
        result=self.send(key="a/chat?save_turn=true").json()
        self.assertIn("没听清",result["reply"])
        self.assertIsNone(result["source"])
