import httpx
import json
import os
import subprocess
import unittest
from unittest.mock import patch

import store
import test_core
import test_spending
import watching


class Watching(unittest.TestCase):
    cap=test_spending.Spending.cap
    view=test_spending.Spending.view

    @classmethod
    def setUpClass(cls):
        cls.clip=subprocess.check_output([watching.binary(),"-loglevel","error",
            "-f","lavfi","-i","color=red:s=64x64:r=4:d=2",
            "-f","lavfi","-i","color=blue:s=64x64:r=4:d=2",
            "-f","lavfi","-i","anullsrc=r=16000:cl=mono:d=4",
            "-filter_complex","[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map","[v]","-map","2:a","-c:v","mpeg4","-c:a","aac",
            "-movflags","frag_keyframe+empty_moov","-f","mp4","-"])

    def setUp(self):
        test_spending.Spending.setUp(self)
        self.enterContext(patch.dict(os.environ,VIDEO_PROVIDERS=json.dumps([
            dict(self.routes[0],id="screen",model="watch")])))
        self.post.return_value=test_core.ok(json.dumps(dict(
            frames=["红色","蓝色","仍是蓝色"],heard=None,impression="我喜欢蓝色")))
        self.url_video=self.path+"/video/"

    def send(self,key="sample",data=None,link=None):
        headers={"content-type":"video/mp4"}
        if link:
            headers["X-Video-Link"]=link
        return self.c.post(self.url_video+key,content=self.clip if data is None else data,headers=headers)

    def test_picture_only(self):
        self.cap(10000000)
        response=self.send()
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual([v["second"] for v in response.json()["timeline"]],[0,2,3])
        self.assertNotIn("input_audio",json.dumps(self.post.call_args.kwargs["json"]))
        self.assertEqual(self.send().status_code,409)
        self.post.assert_called_once()
        with store.db() as q:
            self.assertFalse(q("SELECT 1 FROM turn WHERE resident=?",self.f))

    def test_sound_and_bookmark(self):
        self.cap(10000000)
        link="https://example.invalid/clip"
        response=self.send("watch?sound=true&remember=true",link=link)
        self.assertEqual(response.status_code,200,response.text)
        body=json.dumps(self.post.call_args.kwargs["json"])
        self.assertNotIn(link,body)
        self.assertIn("input_audio",body)
        self.assertEqual(self.c.get(self.url_video+"bookmarks").json(),
                         [dict(link=link,source=response.json()["source"])])
        self.assertEqual(self.c.get("/residents/"+self.d+"/video/bookmarks").json(),[])
        with store.db() as q:
            row,=q("SELECT kind FROM memory_evidence WHERE resident=?",self.f)
            self.assertEqual(row["kind"],"inference")

    def test_limits(self):
        self.assertEqual(self.send(data=b"bad").status_code,422)
        self.assertEqual(self.send("a?remember=true",link="https://a/?key=b").status_code,422)
        self.assertEqual(self.send().status_code,409)
        self.cap(0)
        self.assertEqual(self.send().status_code,409)
        self.post.assert_not_called()

    def test_invalid_model(self):
        self.cap(10000000)
        self.post.return_value=test_core.ok('{"frames":[],"heard":"编造","impression":"好"}')
        self.assertEqual(self.send("x?remember=true").status_code,502)
        self.assertEqual(self.send("x").status_code,409)
        self.assertEqual(self.c.get(self.url_video+"bookmarks").json(),[])

    def shelf(self,**kw):
        import hashlib
        import screening
        self.enterContext(patch("screening.now",side_effect=lambda:self.stamp))
        self.cap(10000000)
        settings=dict(enabled=True,auto_video=True,video_slots=2,video_microusd=1000000,
                      interests=["绘画"],explore=False,share_daily=True)
        settings.update(kw)
        self.assertEqual(self.c.patch(self.path+"/life",json=settings).status_code,200)
        digest=hashlib.sha256(self.clip).hexdigest()
        base=self.path+"/screening/"
        self.choose=lambda:self.c.post(base+"choose",json={"clips":[
            dict(topic="阅读",digest="a"*64),dict(topic="绘画",digest=digest)]}).json()
        self.play=lambda:self.c.post(base+"play/"+digest,content=self.clip,
                                     headers={"content-type":"video/mp4"})
        return digest

    def test_shelf(self):
        digest=self.shelf(reflect=True)
        self.assertEqual(self.choose()["digest"],digest)
        result=self.play()
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.play().status_code,409)
        self.stamp+=7200000
        self.assertIsNone(self.choose())
        self.post.assert_called_once()
        self.assertEqual(self.c.get(self.path+"/inbox").json()[0]["activity"],"观影")
        with store.db() as q:
            self.assertFalse(q("SELECT source FROM reflection WHERE resident=?",self.f))  # No authorized answer route
            self.assertFalse(q("SELECT source FROM reflection WHERE resident=?",self.d))

    def test_shelf_limit(self):
        self.shelf(video_microusd=1)
        self.assertTrue(self.choose())
        self.assertEqual(self.play().status_code,409)
        self.post.assert_not_called()
        self.assertEqual(self.view()["held_microusd"],0)

    def test_shelf_stop(self):
        self.shelf()
        self.assertTrue(self.choose())
        original=watching.decode
        def stop(*args):
            self.c.patch(self.path+"/life",json={"auto_video":False})
            return original(*args)
        with patch("watching.decode",side_effect=stop):
            self.assertEqual(self.play().status_code,409)
        self.post.assert_not_called()
        self.assertIsNone(self.choose())

    def test_local_shelf(self):
        import tempfile
        import video_shelf
        from pathlib import Path
        def handle(request):
            if request.url.path.endswith("/choose"):
                self.assertNotIn(b"private",request.content)
                clips=json.loads(request.content)["clips"]
                self.assertEqual(len(clips),1)
                return httpx.Response(200,json=clips[0])
            self.assertEqual(request.content,self.clip)
            return httpx.Response(200,json={"status":"watched"})
        with tempfile.TemporaryDirectory() as tmp, httpx.Client(
                base_url="https://example.invalid/",transport=httpx.MockTransport(handle)) as client:
            root=Path(tmp).resolve()
            (root/"绘画").mkdir()
            (root/"绘画"/"private.mp4").write_bytes(self.clip)
            (root/"other.mp4").write_bytes(b"ignored")
            self.assertEqual(video_shelf.offer(client,root),"已观看")

    def test_late_stop_discards_answer(self):
        self.shelf()
        self.assertTrue(self.choose())
        reply=self.post.return_value
        def stop(*args,**kwargs):
            self.c.patch(self.path+"/life",json={"auto_video":False})
            return reply
        self.post.side_effect=stop
        self.assertEqual(self.play().json(),{"status":"interrupted"})
        self.assertEqual(self.view()["spent_microusd"],120)
        self.assertEqual(self.c.get(self.path+"/inbox").json(),[])
        with store.db() as q:
            self.assertFalse(q("SELECT 1 FROM turn WHERE resident=?",self.f))

    def test_old_choice_after_regrant(self):
        self.shelf()
        self.assertTrue(self.choose())
        for value in (False,True):
            self.assertEqual(self.c.patch(self.path+"/life",json=dict(auto_video=value)).status_code,200)
        self.assertEqual(self.play().status_code,409)
        self.post.assert_not_called()

    def review_setup(self):
        self.shelf(reflect=True,auto_reflect=True)
        self.enterContext(patch.dict(os.environ,SCREENING_REFLECTION_PROVIDER="main",
            REFLECTION_PROVIDERS=json.dumps([dict(self.routes[0],id="neutral",model="review",
                key_env="REVIEW_KEY",base="https://neutral.invalid")]),REVIEW_KEY="fixture"))
        self.assertTrue(self.choose())
        for data in ({},{"natural_recall":False},{"natural_recall":True},{"auto_video":True}):
            self.assertEqual(self.c.patch(self.path+"/life",json=data).status_code,200)
        self.assertEqual(self.play().status_code,200)
        self.stamp+=31*60000
        return self.c.get(self.path+"/reflections").json()

    def test_authorized_review(self):
        item,=self.review_setup()
        self.post.side_effect=[test_core.ok("[0]"),test_core.ok("我喜欢这个结尾。")]
        result=self.c.post(self.path+"/reflections/"+item["source"]+"/run")
        self.assertEqual(result.json()["status"],"answered",result.text)
        _,question,answer=self.post.call_args_list
        self.assertNotIn("我喜欢蓝色",str(question))
        self.assertIn("我喜欢蓝色",str(answer))
        self.assertEqual(answer.args[0],self.routes[0]["base"]+"/chat/completions")

    def test_duplicate_video_id(self):
        with patch.dict(os.environ,PROVIDERS=json.dumps(self.routes+[
            dict(self.routes[0],id="screen",model="watch",base="https://other.invalid")])):
            self.assertEqual(self.review_setup(),[])
        self.post.assert_called_once()

    def test_replaced_endpoint_skips_review(self):
        item,=self.review_setup()
        with patch.dict(os.environ,PROVIDERS=json.dumps([dict(self.routes[0],base="https://other.invalid")])):
            result=self.c.post(self.path+"/reflections/"+item["source"]+"/run")
        self.assertEqual(result.json()["status"],"skipped")
        self.post.assert_called_once()

    def test_automatic_diary_explicit_route(self):
        import app,life,threading
        item,=self.review_setup()
        with store.db() as q:
            s=life.load(q,self.f,self.stamp)
            s.update(last=self.stamp,activity="空闲",energy=90,load=0,sleepiness=0)
            life.save(q,self.f,s)
        self.post.side_effect=[test_core.ok("[0]"),test_core.ok("我喜欢这个结尾。")]
        with patch.dict(os.environ,AUTO_REFLECTION="1"):
            result=app.run_review(self.f,item["source"],"run",threading.Event())
        self.assertEqual(result["status"],"answered")
        self.assertEqual(self.post.call_count,3)
        self.assertNotIn("我喜欢蓝色",str(self.post.call_args_list[1]))
        self.assertEqual(self.post.call_args.args[0],self.routes[0]["base"]+"/chat/completions")

    def test_legacy_diary_unbound(self):
        item,=self.review_setup()
        with store.db() as q:
            q("UPDATE chat_options SET options=? WHERE resident=? AND request_id=?",
              json.dumps(dict(screening="legacy")),self.f,item["source"])
        result=self.c.post(self.path+"/reflections/"+item["source"]+"/run")
        self.assertEqual(result.json()["status"],"skipped")
        self.post.assert_called_once()
