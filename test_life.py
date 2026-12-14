from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import httpx
import app
import archive
import life
import store
import test_core


def instant(hm):
    return int(datetime.fromisoformat("2030-01-01T"+hm+"+08:00").timestamp()*1000)


class Daily(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai"))
        self.start=instant("22:50")
        self.s=life.initial(self.start)
        life.configure(self.s,life.Settings(enabled=True),self.start)

    def test_sleep_resume(self):
        for i in range(1,490):
            life.advance(self.s,self.start+i*life.MINUTE)
        self.assertEqual(self.s["paused"],["阅读",21])
        self.assertEqual(self.s["activity"],"睡眠")
        life.advance(self.s,self.start+490*life.MINUTE)
        self.assertEqual(self.s["activity"],"阅读")
        self.assertEqual(self.s["remaining"],20)

    def test_week(self):
        self.s["hunger"]=True
        states=set()
        for i in range(1,7*1440+1):
            life.advance(self.s,self.start+i*life.MINUTE)
            states.add(self.s["activity"])
            for name in ("energy","load","sleepiness","appetite"):
                self.assertTrue(0<=self.s[name]<=100)
        self.assertTrue({"睡眠","进食","阅读","散步","绘画","发呆"}<=states)
        self.assertGreater(sum(1 for item in self.s["history"] if item["activity"]=="进食"),0)
        self.assertEqual(self.s["autonomous_cost"],0)
        self.assertLessEqual(len(self.s["history"]),60)
        life.configure(self.s,life.Settings(hunger=False),self.s["last"])
        self.assertEqual(self.s["appetite"],0)

    def test_restart(self):
        life.advance(self.s,self.start+life.MINUTE)
        old=self.s.copy()
        life.advance(self.s,self.s["last"]+life.MINUTE*1440,restart=True)
        for key in ("energy","cursor","remaining","activity","appetite"):
            self.assertEqual(old[key],self.s[key])
        self.assertEqual(self.s["gap_ms"],86400000)
        self.assertEqual(self.s["history"][-1]["reason"],"服务恢复")


class Integration(unittest.TestCase):
    chat=test_core.TestCore.chat

    def setUp(self):
        test_core.TestCore.setUp(self)
        self.clock=self.enterContext(patch("app.now",return_value=instant("10:00")))
        self.url=self.path+"/life"

    def test_interrupt(self):
        self.assertFalse(self.c.get(self.url).json()["enabled"])
        self.assertEqual(self.c.patch(self.url,json={"enabled":True,"interests":["绘画"]}).status_code,200)
        self.clock.return_value+=life.MINUTE
        def slow(*args,**kwargs):
            self.assertTrue(self.c.get(self.url).json()["chatting"])
            self.assertIn("绘画",kwargs["json"]["messages"][0]["content"])
            self.clock.return_value+=120000
            return test_core.ok("收到")
        with patch("gateway.httpx.post",side_effect=slow):
            self.assertEqual(self.chat("a").status_code,200)
        state=self.c.get(self.url).json()
        self.assertFalse(state["chatting"])
        self.assertEqual(state["remaining"],29)
        with patch("gateway.httpx.post",return_value=httpx.Response(502)):
            self.assertEqual(self.chat("b").status_code,503)
        self.assertFalse(self.c.get(self.url).json()["chatting"])
        self.assertFalse(self.c.get("/residents/"+self.d+"/life").json()["enabled"])
        self.c.patch(self.url,json={"enabled":False})
        self.clock.return_value+=600000
        self.assertEqual(self.c.patch(self.url,json={"enabled":True}).json()["remaining"],29)

    def test_versions(self):
        with tempfile.TemporaryDirectory() as d:
            legacy=io.BytesIO()
            with ZipFile(io.BytesIO(archive.export(self.f))) as src,ZipFile(legacy,"w") as dest:
                meta=json.loads(src.read("manifest.json"))
                meta["counts"].pop("life")
                meta["counts"].pop("contact")
                meta["version"]=1
                dest.writestr("manifest.json",json.dumps(meta))
                for name in ("memory.txt","restore.jsonl"):
                    dest.writestr(name,src.read(name))
            self.assertEqual(archive.restore(legacy,Path(d)/"old.sqlite")["life"],0)
            self.c.patch(self.url,json={"enabled":True,"hunger":True})
            target=Path(d)/"new.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),target)
            with store.db(sqlite_path=target) as q:
                self.assertTrue(life.load(q,self.f,0)["hunger"])
