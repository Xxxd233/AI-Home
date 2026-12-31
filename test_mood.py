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

    def test_autonomous_feeling_is_temporary(self):
        self.post.return_value=test_core.ok("我现在挺开心的！")
        self.say("off","我们出发吧")
        self.assertIsNone(self.view()["self_report"])
        self.configure(auto_mood=True)
        self.say("first","一起去公园吧")
        initial=self.view()
        self.assertEqual(initial["short"],.8)
        self.assertEqual(initial["long"],0)
        self.assertEqual(initial["self_report"]["source"],"first")
        self.say("first","一起去公园吧")
        self.assertEqual(self.post.call_count,2)
        self.t+=dreams.HOUR
        self.post.return_value=test_core.ok("我这会儿很高兴。")
        self.say("next","继续散步吧")
        self.assertEqual(self.view()["self_report"]["source"],"first")
        self.t+=dreams.HOUR
        self.assertIsNone(self.view()["self_report"])
        self.assertEqual(self.view()["events"],[])

    def test_ignore_ambiguous_turns(self):
        self.configure(auto_mood=True)
        for i,(question,answer) in enumerate([
                ("来做个翻译","我现在开心"),("开个玩笑","我现在失落"),
                ("你在想什么","我现在很开心吗？"),("听听这个","“我此刻很难过”"),
                ("你在想什么","我现在不开心"),("你开心吗","我现在开心"),
                ("讲个故事吧","他说我现在很紧张。")]):
            self.post.return_value=test_core.ok(answer)
            self.say(str(i),question)
            self.assertIsNone(self.view()["self_report"])
        self.post.return_value=test_core.ok("我现在有点难过")
        for i,options in enumerate([dict(urgent=True),dict(auto_memory=False),
                                    dict(video_event="clip")]):
            self.say("skip"+str(i),"听听这个",**options)
            self.assertIsNone(self.view()["self_report"])

    def test_no_feedback_and_clear(self):
        self.configure(auto_mood=True)
        self.post.return_value=test_core.ok("我现在有点难过。")
        self.say("a","今天下雨了")
        self.assertEqual(self.view()["short"],-.8)
        self.t+=31*life.MINUTE
        self.post.return_value=test_core.ok("我现在很高兴")
        self.say("b","云散了")
        self.assertIn("模拟心情",self.post.call_args.kwargs["json"]["messages"][0]["content"])
        self.assertEqual(self.view()["self_report"]["source"],"a")
        self.configure(auto_mood=False)
        self.configure(auto_mood=True)
        self.assertIsNone(self.view()["self_report"])
        self.post.return_value=test_core.ok("我现在难过")
        self.say("c","又下雨了")
        self.assertIsNone(self.view()["self_report"])

    def test_recovery_and_gap(self):
        s=life.initial(self.t)
        s.update(enabled=True,mood_enabled=True,auto_mood=True,activity="阅读",remaining=10)
        s.update(mood.observe(s,dict(created=self.t,question="下雨了",answer="我现在有点失落",request_id="a")))
        life.advance(s,self.t+life.MINUTE)
        self.assertEqual(s["mood_report"]["recovery"],life.MINUTE)
        life.advance(s,self.t+40*life.MINUTE,restart=True)
        self.assertEqual(s["mood_report"]["recovery"],life.MINUTE)
        self.assertIsNone(mood.recent(s,self.t+120*life.MINUTE))

    def test_self_report_restore_and_isolation(self):
        self.configure(auto_mood=True)
        self.post.return_value=test_core.ok("我现在有点紧张")
        self.say("one","准备好了吗")
        before=self.view()
        self.assertEqual(before["self_report"]["label"],"紧张")
        self.assertEqual(before["long"],0)
        other="/residents/"+self.d
        self.c.patch(other+"/life",json=dict(enabled=True,auto_mood=True,mood_enabled=True))
        self.assertIsNone(self.c.get(other+"/mood").json()["self_report"])
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/"restore.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),target)
            with store.db(sqlite_path=target) as q:
                s=life.load(q,self.f,self.t)
                self.assertEqual(mood.profile(q,self.f,s,self.t),before)
                self.assertIsNone(mood.recent(s,self.t+2*dreams.HOUR))
