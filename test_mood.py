import unittest
from unittest.mock import patch
import io
import tempfile
from pathlib import Path

import archive
import dreams
import life
import mood
import store
import test_core
from test_life import instant


class Mood(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.t=instant("12:00")
        self.enterContext(patch("app.now",side_effect=lambda:self.t))
        self.post=self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok("收到")))
        self.configure(enabled=True,mood_enabled=True)

    def configure(self,**values):
        self.assertEqual(self.c.patch(self.path+"/life",json=values).status_code,200)

    def view(self):
        return self.c.get(self.path+"/mood").json()

    def say(self,key,text,kind=None,**kw):
        if kind:
            kw=dict(relationship_event=dict(id=key,kind=kind,**kw))
        response=self.c.post(self.path+"/chat",json=dict(request_id=key,text=text,**kw))
        self.assertEqual(response.status_code,200,response.text)

    def test_one_incident_and_repair(self):
        self.say("a","约定没做到","broken")
        self.assertEqual(self.view()["short"],-2)
        self.assertEqual(self.view()["long"],0)
        self.t+=3*dreams.HOUR
        self.assertEqual(self.view()["short"],-1)
        self.say("b","约定没做到！","broken")
        self.assertEqual(self.view()["short"],-1)
        self.say("fix","说开了","repair",resolves="a")
        self.assertEqual(self.view()["short"],0)

    def test_duplicate_does_not_reappear(self):
        self.say("a","一起散步","cooperate")
        self.t+=13*mood.DAY
        self.say("b","一起散步！","cooperate")
        self.t+=mood.DAY
        self.assertEqual(self.view()["events"],[])

    def test_trend_and_restore(self):
        for i in range(3):
            self.say(str(i),f"合作第{i}次","cooperate",importance=3)
            self.assertEqual(self.view()["short"],3)
            if i<2:
                self.assertEqual(self.view()["long"],0)
                self.t+=mood.DAY
        before=self.view()
        self.assertGreater(before["long"],0)
        self.assertLessEqual(before["long"],2)
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/"restore.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),target)
            with store.db(sqlite_path=target) as q:
                self.assertEqual(mood.profile(q,self.f,life.load(q,self.f,self.t),self.t),before)
        self.t+=14*mood.DAY
        self.assertEqual(self.view()["long"],0)

    def test_private_tone_and_controls(self):
        self.say("a","有些失落","disagree")
        self.assertFalse(self.c.get("/residents/"+self.d+"/mood").json()["enabled"])
        for key,options,expected in [("talk",{},True),("urgent",dict(urgent=True),False),
                                     ("off",dict(auto_memory=False),False)]:
            self.say(key,"聊点别的",**options)
            system=self.post.call_args.kwargs["json"]["messages"][0]["content"]
            self.assertEqual("模拟心情" in system,expected)
            self.assertNotIn("有些失落",system)
        self.configure(mood_enabled=False)
        self.assertEqual(self.view(),dict(enabled=False))
        self.assertEqual(self.post.call_count,4)

    def test_low_confidence_and_daily_limit(self):
        self.say("maybe","猜测","broken",confidence=.4)
        self.assertFalse(self.view()["events"])
        for i in range(5):
            self.say(str(i),f"约定{i}","broken")
        self.assertEqual(self.view()["short"],-3)
        self.assertEqual(self.view()["long"],0)

    def test_sleep_and_dream_stay_local(self):
        with store.db() as q:
            s=life.load(q,self.f,self.t)
            s.update(activity="睡眠",energy=15)
            life.save(q,self.f,s)
            q("INSERT INTO dream(resident,woke,detail) VALUES(?,?,?)",self.f,self.t,
              '{"mood":"着急","fresh":"秘密场景"}')
        self.assertEqual(self.view()["local"],{"疲惫":-.6})
        with store.db() as q:
            s.update(activity="阅读",energy=80)
            life.save(q,self.f,s)
        v=self.view()
        self.assertEqual(v["local"],{"兴趣活动":.4,"梦醒余绪":-1})
        self.assertNotIn("秘密场景",str(v))
        self.assertEqual(v["long"],0)
        self.t+=dreams.HOUR
        self.assertEqual(self.view()["local"],{})
        self.post.assert_not_called()
