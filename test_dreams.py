import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import app
import archive
import dreams
import life
import store
import test_core
from test_life import instant


def night(seed,minutes=40,journal=False):
    s=life.initial(0)
    s.update(seed=seed,energy=0,load=100,sleepiness=100,interactions=8,
             viewed_minutes=180,auto_diary=journal,interests=list(life.interests.OPTIONS))
    for i in range(minutes):
        dreams.step(s,i*60000,"睡眠" if i else "阅读","睡眠")
    s["energy"]=90
    dreams.step(s,minutes*60000,"睡眠","阅读")
    return s


class Sleep(unittest.TestCase):
    def test_short_and_disabled(self):
        self.assertNotIn("_awakenings",night("lab",29))
        s=life.initial(0)
        life.configure(s,life.Settings(dreams=False,viewed_minutes=99),0)
        dreams.step(s,0,"阅读","睡眠")
        self.assertNotIn("sleep_episode",s)
        self.assertEqual(s["viewed_minutes"],0)

    def test_low_stimulus(self):
        s=life.initial(0)
        s.update(energy=100,sleepiness=0,load=0)
        for i in range(60):
            dreams.step(s,i*60000,"睡眠" if i else "散步","睡眠")
        dreams.step(s,3600000,"睡眠","阅读")
        self.assertNotIn("_awakenings",s)

    def test_decision(self):
        outcomes=[night(str(i),journal=True)["_awakenings"][0][1] for i in range(40)]
        self.assertEqual({d["journal"] for d in outcomes},{False,True})
        self.assertTrue(all(d["fresh"].startswith("我梦见") for d in outcomes))

    def test_gap(self):
        with patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai"):
            start=instant("22:59")
            s=life.initial(start)
            s.update(enabled=True,energy=0,load=100,sleepiness=100,viewed_minutes=180)
            life.advance(s,start+60000)
            life.advance(s,start+8*3600000,restart=True)
            life.advance(s,start+8*3600000+60000)
            self.assertNotIn("_awakenings",s)


class Recollection(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.clock=self.enterContext(patch("app.now",return_value=2400000))
        self.url=self.path+"/dreams"
        self.diary=self.url+"/2400000/diary"
        with store.db() as q:
            dreams.flush(q,self.f,night("fixture"))

    def recall(self,days):
        self.clock.return_value=2400000+days*dreams.DAY
        return self.c.get(self.url).json()[0]

    def test_progressive(self):
        fresh=self.recall(0)
        self.assertIn("喊我",fresh["text"])
        self.assertNotIn("喊我",self.recall(1)["text"])
        self.assertEqual(self.recall(7)["phase"],"distant")
        late=self.recall(30)
        self.assertIn(fresh["mood"],late["text"])
        self.assertEqual(self.c.get(self.diary).status_code,404)
        saved=self.c.post(self.diary).json()
        self.assertNotIn("喊我",saved["text"])
        self.assertIn(late["text"],saved["text"])

    def test_journal(self):
        fresh=self.recall(0)
        saved=self.c.post(self.diary).json()
        self.assertNotIn("喊我",self.recall(30)["text"])
        self.assertEqual(self.c.post(self.diary).json(),saved)
        self.assertIn(fresh["text"],self.c.get(self.diary).json()["text"])
        self.assertEqual(self.c.get(self.diary.replace(self.f,self.d)).status_code,404)
        self.assertEqual(self.c.post(self.path+"/memory/search",json={"text":"梦见"}).json(),[])
        self.assertEqual(self.c.get(self.path+"/promises?state=pending").json(),[])
        self.assertEqual(self.c.get(self.path+"/relationship").json()["trust"],0)
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/"dream.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),target)
            with store.db(sqlite_path=target) as q:
                self.assertEqual(dreams.read(q,self.f,2400000),saved)
