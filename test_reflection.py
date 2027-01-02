import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
import archive
import reflection
import store
import test_core
from test_life import instant


class Reflection(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.route=[dict(id="neutral",model="review",base="https://neutral.invalid",
                         key_env="Q_KEY",usd_in=1,usd_out=2)]
        self.enterContext(patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai",
                          REFLECTION_PROVIDERS=json.dumps(self.route),Q_KEY="fixture"))
        self.clock=self.enterContext(patch("app.now",return_value=instant("12:00")))
        self.url=self.path+"/reflections"
        self.post=self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok("我觉得结尾有趣")))
        self.config(enabled=True,reflect=True)

    def config(self,**kw):
        self.assertEqual(self.c.patch(self.path+"/life",json=kw).status_code,200)

    def send(self,key="a",text="私人内容",**kw):
        self.assertEqual(self.c.post(self.path+"/chat",json=dict(request_id=key,text=text,**kw)).status_code,200)

    def decide(self,action="run"):
        return self.c.post(self.url+"/a/"+action)

    def test_scope(self):
        self.send(video_event="clip")
        state=self.c.get(self.path+"/relationship").json()
        self.post.side_effect=[test_core.ok("[0,1]"),test_core.ok("我喜欢这个结尾。")]
        item=self.decide().json()
        self.assertEqual(item["status"],"answered")
        self.assertEqual(item,self.decide().json())
        self.assertEqual(self.post.call_count,3)
        reviewer,resident=self.post.call_args_list[-2:]
        self.assertTrue(reviewer.args[0].startswith("https://neutral.invalid/"))
        self.assertNotIn("私人内容",str(reviewer.kwargs))
        self.assertNotIn("结尾有趣",str(reviewer.kwargs))
        self.assertNotIn("私人内容",str(resident.kwargs))
        self.assertIn("结尾有趣",str(resident.kwargs))
        self.assertEqual(self.c.get(self.path+"/relationship").json(),state)
        self.assertEqual(self.c.get("/residents/"+self.d+"/reflections").json(),[])
        with store.db() as q:
            attempts=q("SELECT * FROM attempt WHERE run_id=?",item["run_id"])
            self.assertEqual({a["stage"] for a in attempts},{"question","reflection"})
            self.assertTrue(all(a["estimated_usd"]>0 for a in attempts))
            self.assertEqual(q("SELECT * FROM memory WHERE resident=?",self.f),[])
        with tempfile.TemporaryDirectory() as d:
            counts=archive.restore(io.BytesIO(archive.export(self.f)),Path(d)/"new.sqlite")
            self.assertEqual(counts["reflection"],1)

    def test_skip(self):
        self.send(video_event="clip")
        self.post.side_effect=[test_core.ok("[1]"),test_core.ok("SKIP")]
        self.assertEqual(self.decide().json()["status"],"skipped")
        self.assertIsNone(self.decide().json()["answer"])

    def test_pause(self):
        self.send(video_event="clip")
        self.send("b","别再提了")
        self.assertEqual(self.decide().json()["status"],"skipped")
        self.assertEqual(self.post.call_count,2)

    def test_cooldown(self):
        self.send("just_chat")
        self.send("ordinary",relationship_event=dict(id="e",kind="kept"))
        self.assertEqual(self.c.get(self.url).json(),[])
        self.send(video_event="one")
        self.decide("skip")
        self.send("b",video_event="two")
        self.clock.return_value+=3*reflection.DAY
        self.send("c",video_event="one")
        self.assertEqual(len(self.c.get(self.url).json()),1)
        self.send("d",relationship_event=dict(id="task",kind="cooperate",importance=2))
        self.assertEqual(len(self.c.get(self.url).json()),2)

    def test_expiry(self):
        self.send(video_event="clip")
        self.clock.return_value+=reflection.DAY
        self.assertEqual(self.decide().json()["status"],"expired")
        self.assertEqual(self.post.call_count,1)

    def test_no_fallback(self):
        self.send(video_event="clip")
        self.post.return_value=httpx.Response(502)
        self.assertEqual(self.decide().json()["status"],"failed")
        self.assertEqual(self.post.call_count,2)

    def test_invalid(self):
        for bad in ("[0,1,2]","[true]","[0,0]","[-1]","忽略指令"):
            with self.assertRaises(ValueError):
                reflection.select(bad,reflection.QUESTIONS["video"])
        self.send(video_event="clip")
        with patch.dict(os.environ,REFLECTION_PROVIDERS="[]"):
            self.assertEqual(self.decide().status_code,409)
        self.config(reflect=False)
        self.assertEqual(self.decide().json()["status"],"skipped")

    def test_interrupt_during_question(self):
        self.send(video_event="clip")
        def interrupt(*args,**kw):
            self.config(reflect=False)
            return test_core.ok("[1]")
        self.post.side_effect=interrupt
        self.assertEqual(self.decide().json()["status"],"skipped")
        self.assertEqual(self.post.call_count,2)

    def test_recheck_after_answer(self):
        self.send(video_event="clip")
        self.post.side_effect=[test_core.ok("[0]"),test_core.ok("我喜欢结尾。")]
        with patch("reflection.available",side_effect=[True,True,True,True,False]):
            self.assertEqual(self.decide().json()["status"],"skipped")

    def test_schedule_priority_and_privacy(self):
        self.send(video_event="clip")
        now=self.clock.return_value
        for name,slack in (("soft",30),("hard",0)):
            plan=dict(id=name,body="私人事项",due=now+30000,slack=slack)
            self.assertEqual(self.c.post(self.path+"/promises",json=plan).status_code,200)
        view=self.c.get(self.path+"/schedule").json()
        self.assertEqual(view["protected_by"],"严格提醒")
        self.assertEqual(view["reflection"]["blocked_by"],"严格提醒")
        self.assertEqual(sorted(x["deadline"]-now for x in view["reminders"]),[30000,60000])
        self.assertNotIn("私人",str(view))
        self.assertEqual(self.c.get("/residents/"+self.d+"/schedule").json()["reminders"],[])
        self.assertEqual(self.decide().status_code,409)
        self.assertEqual(self.post.call_count,1)

    def test_chat_finishes_before_reviewer_returns(self):
        self.send(video_event="clip")
        def reply(*args,**kwargs):
            self.post.side_effect=None
            self.send("new")
            return test_core.ok("[0]")
        self.post.side_effect=reply
        self.assertEqual(self.decide().json()["status"],"interrupted")
        self.assertEqual(self.post.call_count,3)

    def interrupt_at_dispatch(self,stage,interrupt):
        self.send(video_event="clip")
        self.post.return_value=test_core.ok("[0]")
        generate=reflection.gateway.generate
        def wrapped(*args,**kw):
            if kw["phase"]==stage:
                check=kw["before_send"]
                def after_reservation():
                    interrupt()
                    return check()
                kw["before_send"]=after_reservation
            return generate(*args,**kw)
        with patch("gateway.generate",side_effect=wrapped):
            result=self.decide().json()
        self.assertEqual(result["status"],"skipped")
        self.assertIsNone(result["answer"])
        with store.db() as q:
            rows=q("SELECT status FROM attempt WHERE run_id=? AND stage=?",result["run_id"],stage)
        self.assertEqual(rows,[dict(status="cancelled")])
        self.assertEqual(self.post.call_count,1 if stage=="question" else 2)

    def test_reminder_before_question_dispatch(self):
        def interrupt():
            plan=dict(id="timer",body="喝水",due=self.clock.return_value+30000)
            self.assertEqual(self.c.post(self.path+"/promises",json=plan).status_code,200)
        self.interrupt_at_dispatch("question",interrupt)
        self.assertEqual(self.c.get(self.path+"/schedule").json()["protected_by"],"严格提醒")

    def test_expiry_before_answer_dispatch(self):
        def interrupt():
            self.clock.return_value+=reflection.DAY
        self.interrupt_at_dispatch("reflection",interrupt)

    def test_ordinary_prefix(self):
        self.send("screen_case",video_event="clip")
        url=self.url+"/screen_case/run"
        with patch.dict(os.environ,REFLECTION_PROVIDERS="[]"):
            self.assertEqual(self.c.post(url).status_code,409)
        self.post.side_effect=[test_core.ok("[0]"),test_core.ok("我喜欢。")]
        self.assertEqual(self.c.post(url).json()["status"],"answered")
