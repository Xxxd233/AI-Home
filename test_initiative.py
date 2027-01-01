"""Virtual time, private temporary residents, no external requests."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import household
import initiative
import life
import reflection
import store
import test_core
from test_life import instant


async def idle_scheduler(stop):
    await stop.wait()

class Initiative(unittest.TestCase):
    chat=test_core.TestCore.chat

    def setUp(self):
        self.enterContext(patch("app.scheduler",new=idle_scheduler))
        test_core.TestCore.setUp(self)
        self.enterContext(patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai"))
        self.clock=self.enterContext(patch("app.now",return_value=instant("10:00")))
        self.http=self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok(
            "[LATER 10]\n等会儿聊。\n现在方便吗？")))
        self.settings(enabled=True,explore=False,interests=["绘画"])

    def settings(self,**kw):
        self.assertEqual(self.c.patch(self.path+"/life",json=kw).status_code,200)

    def advance(self,n):
        for _ in range(n):
            self.clock.return_value+=life.MINUTE
            app.life_tick(resident=self.f)
        return self.inbox()

    def inbox(self):
        return self.c.get(self.path+"/inbox").json()

    def timer(self,key,minutes,slack=0):
        result=self.c.post(self.path+"/promises",json=dict(
            id=key,body="提醒",due=self.clock.return_value+minutes*life.MINUTE,slack=slack))
        self.assertEqual(result.status_code,200)

    def test_default_off_and_no_cost(self):
        self.assertEqual(self.advance(30),[])
        self.settings(share_daily=True)
        self.assertEqual(self.advance(29),[])
        msg,=self.advance(1)
        self.assertEqual(msg["kind"],"share")
        self.assertEqual(msg["activity"],"绘画")
        self.assertTrue(msg["body"].startswith("我"))
        self.assertEqual(self.c.get("/residents/"+self.d+"/inbox").json(),[])
        url="/shares/"+msg["id"]+"/ack"
        self.assertEqual(self.c.post("/residents/"+self.d+url).status_code,404)
        for _ in range(2):
            self.assertTrue(self.c.post(self.path+url).json()["read"])
        self.assertEqual(self.inbox(),[])
        self.http.assert_not_called()

    def test_plan_pause_resume(self):
        self.settings(plan_ahead=True)
        self.timer("strict",10)
        self.advance(7)
        def plan():
            return self.c.get(self.path+"/schedule").json()["planning"]
        self.assertTrue(plan()["hold_new"])
        self.assertFalse(plan()["hold_hobby"])
        self.assertEqual(plan()["remaining"],23)
        self.advance(1)
        self.assertEqual(plan()["paused"],["绘画",23])
        self.advance(2)
        app.tick()
        self.advance(1)
        self.assertEqual(plan()["remaining"],22)
        self.assertIsNone(plan()["paused"])
        self.assertEqual(self.inbox()[0]["kind"],"promise")
        self.http.assert_not_called()

    def test_plan_defers_start_without_freezing(self):
        self.settings(plan_ahead=True)
        self.timer("soon",5)
        self.advance(5)
        self.assertEqual(self.c.get(self.path+"/life").json()["activity"],"空闲")
        self.advance(1)
        self.assertEqual(self.c.get(self.path+"/life").json()["remaining"],29)

    def test_collision(self):
        self.timer("strict",10)
        self.chat("a")
        self.advance(10)
        app.tick()
        self.assertEqual([x["kind"] for x in self.inbox()],["promise"])
        self.assertEqual(self.c.get(self.path+"/life").json()["decisions"][-1]["reason"],"严格提醒优先，暂缓")
        self.advance(1)
        self.assertEqual(len(self.inbox()),1)
        self.assertEqual([x["kind"] for x in self.advance(1)],["promise","contact"])
        app.life_tick(restart=True,resident=self.f)
        self.assertEqual(len(self.inbox()),2)
        self.assertEqual(self.http.call_count,1)

    def test_pause_and_switch(self):
        self.settings(share_daily=True)
        self.timer("strict",31)
        self.advance(30)
        self.assertIsNotNone(self.c.get(self.path+"/life").json()["share_candidate"])
        self.settings(share_daily=False)
        self.assertIsNone(self.c.get(self.path+"/life").json()["share_candidate"])
        self.settings(share_daily=True)
        self.chat("stop","别再提了")
        self.advance(30)
        app.tick()
        self.assertEqual([x["kind"] for x in self.inbox()],["promise"])

    def test_priority_and_reflection(self):
        self.settings(reflect=True)
        self.timer("flex",1,30)
        self.timer("strict",2)
        with store.db() as q:
            self.assertFalse(reflection.available(q,self.f,self.clock.return_value))
        self.advance(2)
        app.tick()
        self.assertEqual([x["id"] for x in self.inbox()],["strict","flex"])
        self.advance(2)
        with store.db() as q:
            self.assertTrue(reflection.available(q,self.f,self.clock.return_value))

    def test_share_persists(self):
        self.settings(share_daily=True)
        before=self.advance(30)
        self.assertEqual(len(before),1)
        app.life_tick(restart=True,resident=self.f)
        self.assertEqual(self.inbox(),before)
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            key="45"*32
            name=household.capture(folder,key)["name"]
            target=folder/"restore.sqlite"
            household.recover(folder/name,key,target)
            with store.db(sqlite_path=target) as q:
                self.assertEqual(initiative.inbox(q,self.f,self.clock.return_value),before)

    def test_cooldown_and_stale(self):
        now=self.clock.return_value
        s=life.initial(now)
        s.update(enabled=True,share_daily=True)
        with store.db() as q:
            def finish(stamp,name="绘画",delay=0):
                s["share_candidate"]=dict(at=stamp-delay,activity=name)
                initiative.run(q,self.f,s,stamp)
                return s["share"]["queued"]
            day=1440*life.MINUTE
            self.assertEqual(finish(now),now)
            self.assertEqual(finish(now+day,"阅读"),now)
            s["share"]["read"]=True
            self.assertEqual(finish(now+day),now)
            self.assertEqual(finish(now+day,"阅读",30*life.MINUTE),now)
            self.assertEqual(finish(now+day,"阅读"),now+day)
            s["share"]["read"]=True
            self.assertEqual(finish(now+7*day),now+7*day)
        self.http.assert_not_called()

    def test_same_instant_ack_scoped_to_resident(self):
        stamp=self.clock.return_value
        with store.db() as q:
            for who in (self.f,self.d):
                s=life.load(q,who,stamp)
                initiative.put(s,dict(activity="绘画",at=stamp),stamp,"测试","local")
                life.save(q,who,s)
        a,b=[app.life_state(r)["share"] for r in (self.f,self.d)]
        self.assertNotEqual(a["id"],b["id"])
        self.assertEqual(a["completed_at"],b["completed_at"])
        self.assertEqual(self.c.post("/residents/"+self.d+"/shares/"+a["id"]+"/ack").status_code,404)
        self.assertFalse(app.life_state(self.d)["share"]["read"])

    def test_delayed_makeup(self):
        self.timer("late",1)
        self.advance(4)
        app.tick()
        item,=self.inbox()
        self.assertTrue(item["delayed"])
        self.assertIn("3 分钟",item["explanation"])
        self.assertEqual(item["body"],"提醒")
        url=self.path+"/promises/late"
        due=self.clock.return_value+life.MINUTE
        def retry(path,at=due):
            return self.c.post(path+"/makeup",json={"due":at})
        self.assertEqual(retry("/residents/"+self.d+"/promises/late").status_code,404)
        self.assertEqual(retry(url,due-life.MINUTE).status_code,422)
        first=retry(url).json()
        self.assertEqual(first["slack"],0)
        self.assertEqual(self.c.post(url+"/ack").status_code,200)
        self.assertEqual(retry(url,due+1).status_code,409)
        self.advance(2)
        app.tick()
        app.tick()
        second,=self.inbox()
        self.assertEqual(second["id"],first["id"])
        self.assertEqual(retry(url).json()["state"],"ready")
        self.assertEqual(retry(self.path+"/promises/"+first["id"]).status_code,409)
        self.http.assert_not_called()

    def test_slack_and_grace(self):
        self.timer("ok",1,30)
        self.clock.return_value+=92000
        app.tick()
        item,=self.inbox()
        self.assertFalse(item["delayed"])
        self.assertIsNone(item["explanation"])
        self.assertEqual(self.c.post(self.path+"/promises/ok/makeup",
            json=dict(due=self.clock.return_value+life.MINUTE)).status_code,409)

    def test_cancel_makeup_is_final(self):
        self.timer("makeup_old",1)
        self.advance(2)
        app.tick()
        url=self.path+"/promises/makeup_old/makeup"
        request=dict(due=self.clock.return_value+life.MINUTE)
        key=self.c.post(url,json=request).json()["id"]
        self.assertEqual(self.c.post(self.path+"/promises/"+key+"/cancel").status_code,200)
        self.assertEqual(self.c.post(url,json=request).json()["state"],"cancelled")
        self.advance(2)
        app.tick()
        self.assertEqual([row["id"] for row in self.inbox()],["makeup_old"])

    def test_delivery_first_on_due_minute(self):
        self.settings(plan_ahead=True)
        self.timer("strict",10)
        self.advance(9)
        self.clock.return_value+=life.MINUTE
        app.tick()
        app.life_tick(resident=self.f)
        self.advance(1)
        self.assertEqual(self.c.get(self.path+"/schedule").json()["planning"]["remaining"],22)
