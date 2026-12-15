"""Synthetic owner and mock provider. No real resident data."""
import unittest
from unittest.mock import patch
import test_core
from relationship import DAY


class Relationships(unittest.TestCase):
    def setUp(self):
        test_core.TestCore.setUp(self)
        self.http=self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok("收到")))
        self.clock=self.enterContext(patch("app.now",return_value=1800000000000))

    def send(self,key,text=None,event=None,status=200,**kw):
        response=self.c.post(self.path+"/chat",json=dict(request_id=key,text=text or "话题"+key,
                              relationship_event=event,**kw))
        self.assertEqual(response.status_code,status,response.text)

    def state(self):
        return self.c.get(self.path+"/relationship").json()

    def test_slow(self):
        for i in range(10):
            self.send(str(i),"又是同一个梗！")
        self.assertEqual(self.state()["familiarity"],1)
        for i in range(10,15):
            self.send(str(i))
        self.assertEqual(self.state()["familiarity"],3)
        self.assertEqual(self.state()["version"],0)
        self.clock.return_value+=DAY
        self.send("next")
        self.assertEqual(self.state()["stage"],"熟悉")
        self.send("more")
        self.assertEqual(self.state()["version"],1)
        self.assertEqual(self.state()["trust"],0)
        other=self.c.get("/residents/"+self.d+"/relationship").json()
        self.assertEqual(other["familiarity"],0)

    def test_once(self):
        incident=dict(id="plan1",kind="broken",importance=2,confidence=0.5)
        self.send("a",event=incident)
        self.send("a",event=incident)
        self.send("a",event=None,status=409)
        self.send("b",event=incident,status=409)
        self.assertEqual(self.http.call_count,1)
        self.assertEqual(self.state()["trust"],-1)
        self.send("c",event=dict(id="fix",kind="repair",resolves="other"),status=422)
        self.send("d",event=dict(id="fix",kind="repair",resolves="plan1"))
        self.assertEqual(self.state()["open"],[])
        history=self.c.get(self.path+"/relationship/history?before=2").json()
        self.assertEqual(len(history),1)
        self.assertEqual(history[0]["detail"]["before"]["trust"],0)
        self.assertEqual(history[0]["detail"]["after"]["trust"],-1)

    def test_boundary(self):
        self.send("a","别再提了")
        self.assertIn("暂停",self.http.call_args.kwargs["json"]["messages"][0]["content"])
        self.send("b","聊聊别的")
        self.assertTrue(self.state()["paused"])
        self.send("c","可以继续聊了")
        self.assertFalse(self.state()["paused"])
        self.send("d","我没懂")
        self.assertIn("解释",self.http.call_args.kwargs["json"]["messages"][0]["content"])
        self.assertEqual(self.state()["trust"],0)

    def test_absence_and_thresholds(self):
        for i in range(3):
            self.send(str(i),event=dict(id=str(i),kind="kept",importance=3))
        self.assertEqual(self.state()["trust"],4)
        self.clock.return_value+=30*DAY
        self.assertFalse(self.state()["active_recently"])
        self.assertEqual(self.state()["trust"],4)
        self.send("a")
        self.send("b",event=dict(id="t",kind="cooperate",importance=2))
        self.assertEqual(self.state()["stage"],"默契逐渐形成")
        self.send("c",event=dict(id="x",kind="broken",importance=3))
        self.assertEqual(self.state()["stage"],"默契逐渐形成")
        self.send("d",event=dict(id="y",kind="broken"))
        self.assertEqual(self.state()["stage"],"熟悉")

    def test_off(self):
        self.send("a",auto_memory=False)
        self.assertIsNone(self.state()["last"])
        self.send("b",auto_memory=False,event=dict(id="x",kind="kept"),status=422)

    def test_broken_after_daily_cap(self):
        for i in range(2):
            self.send(str(i),event=dict(id=str(i),kind="kept",importance=3))
        self.send("broken",event=dict(id="b",kind="broken",importance=3))
        self.assertEqual(self.state()["trust"],1)
        self.assertEqual(self.state()["positive"],0)
        self.send("broken2",event=dict(id="b2",kind="broken",importance=3))
        self.assertEqual(self.state()["trust"],0)

    def test_question_and_quote_do_not_resume_contact(self):
        self.send("pause","我有点累了？")
        self.assertTrue(self.state()["paused"])
        for i, text in enumerate(("可以继续聊了？","可以继续聊了?","继续刚才的话题！？。",
                                  "可以继续聊了?！","“可以继续聊了”","他说可以继续聊了。")):
            self.send("q"+str(i),text)
            self.assertTrue(self.state()["paused"],text)
            self.assertIn("暂停",self.http.call_args.kwargs["json"]["messages"][0]["content"])
        self.send("yes","继续刚才的话题。")
        self.assertFalse(self.state()["paused"])
