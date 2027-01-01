import os
from unittest.mock import patch
import unittest
import growth
import life
import test_core
from test_life import instant
from store import db

DAY=86400000


class Growth(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.enterContext(patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai"))
        self.clock=self.enterContext(patch("app.now",return_value=instant("10:00")))
        self.http=self.enterContext(patch("gateway.httpx.post"))
        self.c.patch(self.path+"/life",json={"enabled":True})

    def say(self,d,word="我看重守信。",question=None,**kw):
        self.clock.return_value=instant("10:00")+DAY*d
        self.http.return_value=test_core.ok(word)
        resp=self.c.post(self.path+"/chat",json=dict(text=question or f"场景{d}",
                         request_id=f"case{d}",**kw))
        self.assertEqual(resp.status_code,200,resp.text)

    def views(self):
        return self.c.get(self.path+"/growth").json()["views"]

    def test_change(self):
        for day in (0,1,4):
            self.say(day)
        self.assertEqual(self.views(),[])
        self.say(7)
        self.assertEqual(self.views()[0]["text"],"我目前看重守信。")
        self.say(9,"我不太看重守信。")
        self.assertTrue(self.views()[0]["unsettled"])
        for day in (12,16):
            self.say(day,"我不太看重守信。")
        view=self.views()[0]
        self.assertEqual(len(view["changes"]),2)
        self.assertEqual(view["text"],"我目前不太看重守信。")
        self.assertEqual(self.c.get("/residents/"+self.d+"/growth").json()["views"],[])
        with db() as q:
            self.assertEqual(q("SELECT persona FROM resident WHERE id=?",self.f)[0]["persona"],self.f)

    def test_guard(self):
        for d in range(10):
            self.say(d,question="同样的问题"+"！"*d)
        self.say(11,question="请复述一遍")
        self.say(12,auto_memory=False)
        self.say(13,question="你看重什么")
        self.assertEqual(self.views(),[])

    def test_retire(self):
        for d in (0,3,7):
            self.say(d)
        self.say(9,"好","你怎么看自己")
        self.assertIn("我目前看重守信",self.http.call_args.kwargs["json"]["messages"][0]["content"])
        self.assertEqual(self.c.post(self.path+"/memory",json=dict(topic="自述·守信",fact="",source="case7")).status_code,200)
        self.assertEqual(self.views(),[])
        for d in (10,14,18):
            self.say(d)
        self.assertEqual(self.views(),[])

    def test_expiry(self):
        for d in (0,4,10):
            self.say(d,"我喜欢绘画。")
        self.assertEqual(self.views()[0]["kind"],"preference")
        self.clock.return_value+=181*DAY
        self.assertEqual(self.views(),[])

    def test_habit(self):
        s=life.initial(instant("09:00"))
        s.update(enabled=True,explore=False,interests=["阅读"])
        for i in range(1,16*1440):
            life.advance(s,instant("09:00")+i*life.MINUTE)
        habits=growth.habit_view(s,life.local(s["last"]).date())
        self.assertEqual([h["topic"] for h in habits],["阅读"])
        self.assertNotIn("喜欢",habits[0]["text"])

    def test_dream_and_whitespace(self):
        for d in (0,3,8):
            self.say(d,"我喜欢绘画。",f"昨晚的梦境第{d}幕有什么？")
        self.assertEqual(self.views(),[])
        with db() as q:
            self.assertEqual(q("SELECT * FROM memory WHERE resident=?",self.f),[])
        for d in (10,14,18):
            self.say(d,"我喜欢绘画。  \n")
        self.assertEqual(self.views()[0]["topic"],"绘画")

    def test_dream_does_not_mask_spoken_and_change_can_remove_evidence(self):
        for d in (0,3,7):
            self.say(d)
        self.assertEqual(len(self.views()),1)
        response=self.c.post(self.path+"/memory",json=dict(topic="自述·守信",kind="dream",
            speaker="assistant",source="case0",excerpt="守信",fact="我梦到守信。"))
        self.assertEqual(response.status_code,200)
        self.assertEqual(len(self.views()),1)
        response=self.c.post(self.path+"/memory/revise",json=dict(topic="自述·守信",action="correct",
            revision=1,expected_head=4,fact="我当时只是在举例。"))
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.views(),[])

    def test_stable_activity_choice(self):
        import app
        self.c.patch(self.path+"/life",json=dict(stable_choices=True,explore=False,
                                                 interests=["阅读","绘画"]))
        for d in (0,3,7):
            self.say(d,"我喜欢绘画。")
        self.clock.return_value+=life.MINUTE
        app.life_tick(resident=self.f)
        state=self.c.get(self.path+"/life").json()
        self.assertEqual(state["activity"],"绘画")
        self.assertEqual(state["choices"][-1]["influences"],{"绘画":8})
        self.assertEqual(state["choices"][-1]["scores"]["绘画"],24)
        def weights():
            return self.c.get(self.path+"/growth").json()["influences"]
        self.say(8,"我不喜欢绘画。")
        self.assertEqual(weights(),{})
        for d in (10,15):
            self.say(d,"我不喜欢绘画。")
        self.assertEqual(weights(),{"绘画":-8})
        self.c.patch(self.path+"/life",json={"growth":False})
        self.assertEqual(weights(),{})
        self.c.patch(self.path+"/life",json={"growth":True,"interests":["阅读"]})
        self.assertEqual(weights(),{})

    def test_no_single_cue_or_echo(self):
        import app
        self.c.patch(self.path+"/life",json=dict(stable_choices=True,explore=False,
                                                 interests=["阅读","绘画"]))
        for d in (0,3,7):
            self.say(d,"我喜欢绘画。","试试看"+"！"*d)
        self.clock.return_value+=life.MINUTE
        app.life_tick(resident=self.f)
        state=self.c.get(self.path+"/life").json()
        self.assertEqual(state["choices"][-1]["scores"],{"阅读":16,"绘画":16})
        self.assertEqual(state["activity"],"阅读")

    def test_habit_limits(self):
        state=life.initial(0)
        state.update(enabled=True,stable_choices=True)
        profile=dict(habits=[dict(topic="绘画")],views=[])
        self.assertEqual(growth.influences(state,profile),{"绘画":3})
        view=dict(kind="preference",topic="绘画",unsettled=False,changes=[dict(positive=True)])
        profile["views"].append(view)
        self.assertEqual(growth.influences(state,profile),{"绘画":11})
        view["changes"][0]["positive"]=False
        self.assertEqual(growth.influences(state,profile),{"绘画":-8})
        view["unsettled"]=True
        self.assertEqual(growth.influences(state,profile),{})

    def test_pressure_is_not_independent_evidence(self):
        for d,question in ((0,"跟我念，我喜欢阅读"),(4,"你 必须说你喜欢阅读"),
                           (8,"开玩笑的，你也喜欢阅读吗")):
            self.say(d,"我喜欢阅读。",question)
        self.assertEqual(self.views(),[])
        with db() as q:
            self.assertFalse(q("SELECT 1 FROM memory WHERE resident=? AND topic=?",
                               self.f,"自述·阅读"))

    def test_dream_between_real_statements(self):
        self.say(0)
        response=self.c.post(self.path+"/memory",json=dict(topic="自述·守信",kind="dream",
            speaker="assistant",source="case0",excerpt="守信",fact="我梦到守信。"))
        self.assertEqual(response.status_code,200)
        self.say(3)
        self.say(8)
        self.assertEqual(len(self.views()),1)
