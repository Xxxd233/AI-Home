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
