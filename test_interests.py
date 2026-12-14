import os
import unittest
from unittest.mock import patch
import app
import interests
import life
import test_core
from test_life import instant


class Selection(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai"))
        self.start=instant("09:00")
        self.s=life.initial(self.start)
        self.s.update(enabled=True)

    def run_minutes(self,n):
        for _ in range(n):
            life.advance(self.s,self.s["last"]+life.MINUTE)

    def test_budget(self):
        self.s.update(daily_minutes=5)
        self.run_minutes(70)
        self.assertEqual(self.s["spent_minutes"],5)
        self.assertEqual(self.s["paused"],["阅读",25])
        self.assertEqual(self.s["activity"],"空闲")
        self.run_minutes(22*60-70)
        self.assertEqual(self.s["spent_minutes"],1)
        self.assertEqual(self.s["remaining"],24)
        self.assertEqual(self.s["autonomous_cost"],0)

    def test_exploration(self):
        self.run_minutes(14*1440)
        self.assertEqual(set(self.s["strength"]),set(interests.OPTIONS))
        self.assertLessEqual(len(self.s["choices"]),40)
        self.assertTrue(all(0<=x<=24 for x in self.s["strength"].values()))

    def test_abandon(self):
        self.s.update(explore=False,interests=["阅读"])
        self.run_minutes(75)
        self.assertEqual(self.s["remaining"],0)
        self.assertIn("提前结束",self.s["choices"][-1]["reason"])
        self.assertEqual(self.s["strength"],{"阅读":1})
        self.run_minutes(1)
        self.assertEqual(self.s["activity"],"发呆")

    def test_decay(self):
        self.s["strength"]={"散步":6}
        self.s.update(explore=False,interests=["绘画"])
        self.run_minutes(1440)
        self.assertEqual(self.s["strength"]["散步"],4)
        self.assertNotIn("散步",self.s["today"])


class Evidence(unittest.TestCase):
    setUp=test_core.TestCore.setUp
    chat=test_core.TestCore.chat

    def test_source_and_retirement(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("我想听音乐。")):
            self.chat("cue","我想绘画。")
        def write(**kwargs):
            response=self.c.post(self.path+"/memory",json=dict(source="cue",topic="音乐",**kwargs))
            self.assertEqual(response.status_code,200)
        with patch("app.now",return_value=instant("10:00")) as clock:
            self.c.patch(self.path+"/life",json=dict(enabled=True))
            def tick():
                clock.return_value+=life.MINUTE
                app.life_tick(resident=self.f)
                return self.c.get(self.path+"/life").json()
            for kind in ("dream","inference"):
                write(kind=kind,speaker="assistant",fact="我想听音乐。",excerpt="我想听音乐。")
                self.assertEqual(tick()["cues"],{})
            write(kind="reported",fact="我听对方说想绘画。",excerpt="我想绘画。")
            self.assertEqual(tick()["cues"],{})
            write(kind="spoken",speaker="assistant",fact="我想听音乐。",excerpt="我想听音乐。")
            self.assertEqual(tick()["cues"],{"听音乐":"cue"})
            write(fact="")
            self.assertEqual(tick()["cues"],{})

    def test_priority(self):
        s=life.initial(0)
        s["cues"]={"照料植物":"test"}
        self.assertEqual(interests.pick(s,0)[0],"照料植物")
        self.assertEqual(s["choices"][0]["source"],"test")
