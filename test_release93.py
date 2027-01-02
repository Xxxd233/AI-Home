"""Synthetic regressions for the third independent review."""
import json
import httpx
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import store
import test_core


class Release(unittest.TestCase):
    setUp=test_core.TestCore.setUp

    def test_device_race(self):
        started,release=Event(),Event()
        def wait(*args,**kwargs):
            started.set()
            self.assertTrue(release.wait(6))
            return test_core.ok("收到")
        def send(key,rev=0):
            return self.c.post(self.path+"/chat",json=dict(text="同一句",request_id=key,web_revision=rev))
        with patch("gateway.httpx.post",side_effect=wait) as post,ThreadPoolExecutor(2) as pool:
            first=pool.submit(send,"one")
            try:
                self.assertTrue(started.wait(3))
                again=pool.submit(send,"two")
                state=self.c.get(self.path+"/operation")
            finally:
                release.set()
            self.assertEqual(first.result().status_code,200)
            self.assertEqual(again.result().status_code,409)
            self.assertEqual(state.json()["request_id"],"one")
            self.assertEqual(send("one").json()["answer"],"收到")
            post.assert_called_once()
            self.assertEqual(self.c.post(self.path+"/operation/one/ack?revision=0").status_code,200)
            self.assertEqual(send("late").status_code,409)
            self.assertEqual(send("new",1).status_code,200)
            self.assertEqual(post.call_count,2)

    def diary(self):
        with store.db() as q:
            q("INSERT INTO turn VALUES(?,?,?,?,?,?,?,?)",self.f,"entry",1,"【自主观影日记】","PRIVATE_MARK","movie/v","[]",store.now())
            q("INSERT INTO chat_options VALUES(?,?,?)",self.f,"entry",json.dumps(dict(screening="clip")))
        self.assertEqual(self.c.post(self.path+"/memory",json=dict(topic="花园",fact="PRIVATE_MARK",source="entry")).status_code,200)

    def test_history_recall_tool_fallback(self):
        self.diary()
        call=dict(type="function",id="a",function=dict(name="recall",arguments='{"topic":"花园"}'))
        with patch("gateway.httpx.post",side_effect=[httpx.Response(502),test_core.ok(None,tool_calls=[call]),test_core.ok("收到")]) as post:
            result=self.c.post(self.path+"/chat",json=dict(text="花园",request_id="foo",allow_memory_tool=True))
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(post.call_count,3)
            for c in post.call_args_list:
                self.assertNotIn("PRIVATE_MARK",str(c))
            self.assertEqual(result.json()["ordinal"],2)

    def test_media_sources(self):
        import hearing,vision
        from fastapi import HTTPException
        self.diary()
        with store.db() as q:
            for fn,args in [(vision.conversation,("p","entry",False)),(hearing.chat_context,("entry",None)),(hearing.chat_context,(None,"entry"))]:
                with self.subTest(fn=fn,args=args),self.assertRaises(HTTPException):
                    fn(q,self.f,*args)

    def test_restore_unacknowledged_and_old_diary(self):
        import archive,io,tempfile,operations,outbound
        from pathlib import Path
        self.diary()
        with store.db() as q:
            q("DELETE FROM chat_options WHERE resident=? AND request_id='entry'",self.f)
        with patch("gateway.httpx.post",return_value=test_core.ok("已办好")) as post:
            response=self.c.post(self.path+"/chat",json=dict(request_id="saved",text="收到吗",web_revision=0))
            self.assertEqual(response.status_code,200)
            self.assertNotIn("PRIVATE_MARK",str(post.call_args))
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/"restored.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),target)
            with store.db(sqlite_path=target) as q:
                self.assertTrue(outbound.screening(q,self.f,"entry"))
                self.assertEqual(operations.read(q,self.f,store.now()),
                                 dict(revision=0,status="completed",request_id="saved"))

    def test_unconfirmed_not_acknowledged(self):
        with patch("gateway.httpx.post",return_value=httpx.Response(502)) as post:
            body=dict(text="试试",web_revision=0,request_id="uncertain")
            self.assertEqual(self.c.post(self.path+"/chat",json=body).status_code,503)
            count=post.call_count
            self.assertGreater(count,0)
            self.assertEqual(self.c.get(self.path+"/operation").json()["status"],"unconfirmed")
            self.assertEqual(self.c.post(self.path+"/operation/uncertain/ack?revision=0").status_code,409)
            for key in ("uncertain","different"):
                self.assertEqual(self.c.post(self.path+"/chat",json=dict(body,request_id=key)).status_code,409)
            self.assertEqual(post.call_count,count)
