"""Automatic reflection with an isolated household, mock routes and virtual clock."""
import json
import os
import threading
import unittest
from unittest.mock import patch

import app
import life
import store
import test_core
import test_spending


class Automatic(unittest.TestCase):
    cap=test_spending.Spending.cap
    view=test_spending.Spending.view
    chat=test_core.TestCore.chat

    def setUp(self):
        test_spending.Spending.setUp(self)
        neutral=dict(self.routes[0],key_env="Q_KEY",id="neutral",model="review")
        self.enterContext(patch.dict(os.environ,REFLECTION_PROVIDERS=json.dumps([neutral]),
                                     Q_KEY="mock",AUTO_REFLECTION="1"))
        self.stop=threading.Event()
        self.configure(enabled=True,reflect=True,auto_reflect=True,daily_minutes=0)
        res=self.c.post(self.path+"/chat",json=dict(request_id="video",text="私聊原话",video_event="one"))
        self.assertEqual(res.status_code,200)
        self.post.reset_mock()
        self.post.side_effect=[test_core.ok("[0]"),test_core.ok("我喜欢结尾。")]
        self.advance(30)

    def configure(self,**changes):
        self.assertEqual(self.c.patch(self.path+"/life",json=changes).status_code,200)

    def advance(self,minutes):
        self.stamp+=minutes*life.MINUTE
        app.life_tick(resident=self.f)

    def tick(self):
        app.auto_review_tick(self.stop)
        return self.c.get(self.path+"/reflections").json()[0]

    def reason(self):
        return self.c.get(self.path+"/schedule").json()["reflection"]["auto_blocked_by"]

    def test_switches_budget_and_once(self):
        self.assertEqual(self.tick()["status"],"pending")
        self.cap(100000)
        with patch.dict(os.environ,AUTO_REFLECTION="0"):
            self.assertEqual(self.tick()["status"],"pending")
        self.configure(auto_reflect=False)
        self.assertEqual(self.tick()["status"],"pending")
        self.configure(auto_reflect=True)
        self.assertEqual(self.post.call_count,0)
        self.assertIsNone(self.reason())
        item=self.tick()
        self.assertEqual(item["status"],"answered")
        self.assertTrue(item["run_id"].startswith("auto-"))
        self.assertEqual(item,self.tick())
        self.assertEqual(self.post.call_count,2)
        self.assertNotIn("私聊原话",str(self.post.call_args_list))
        self.assertEqual(self.view()["held_microusd"],0)

    def test_dream_buffer_and_reminder(self):
        self.cap(100000)
        with store.db() as q:
            q("INSERT INTO dream(resident,woke,detail) VALUES(?,?,?)",self.f,self.stamp,
              json.dumps(dict(mood="着急",fresh="秘密梦境"),ensure_ascii=False))
        self.assertEqual(self.reason(),"醒后缓一缓")
        self.assertEqual(self.tick()["status"],"pending")
        self.advance(60)
        self.assertIsNone(self.reason())
        self.c.post(self.path+"/promises",json=dict(id="timer",due=self.stamp+1000,body="喝水"))
        self.assertEqual(self.reason(),"严格提醒")
        self.assertEqual(self.tick()["status"],"pending")
        self.advance(1)
        app.tick()
        self.advance(2)
        self.assertEqual(self.tick()["status"],"answered")
        self.assertNotIn("秘密梦境",str(self.post.call_args_list))

    def test_revoke_then_reenable_during_question(self):
        self.cap(100000)
        def revoke(*a,**kw):
            self.configure(auto_reflect=False)
            self.configure(auto_reflect=True)
            return test_core.ok("[0]")
        self.post.side_effect=revoke
        self.assertEqual(self.tick()["status"],"interrupted")
        self.assertEqual(self.tick()["status"],"interrupted")
        self.assertEqual(self.post.call_count,1)

    def test_resident_may_decline(self):
        self.cap(100000)
        self.post.side_effect=[test_core.ok("[0]"),test_core.ok("SKIP")]
        self.assertEqual(self.tick()["status"],"skipped")
        self.assertIsNone(self.tick()["answer"])
        self.assertEqual(self.post.call_count,2)

    def test_shutdown_between_calls(self):
        self.cap(100000)
        def shutdown(*a,**kw):
            self.stop.set()
            return test_core.ok("[0]")
        self.post.side_effect=shutdown
        self.assertEqual(self.tick()["status"],"skipped")
        self.assertEqual(self.post.call_count,1)

    def test_recent_chat_then_expiry(self):
        self.cap(100000)
        self.post.side_effect=None
        self.chat("later")
        self.assertEqual(self.reason(),"聊天后留白")
        self.assertEqual(self.tick()["status"],"pending")
        self.advance(24*60)
        self.assertEqual(self.reason(),"已过期")
        self.assertEqual(self.tick()["status"],"pending")
        self.assertEqual(self.post.call_count,1)

    def test_remove_limit_between_questions(self):
        self.cap(100000)
        def revoke(*a,**kw):
            self.cap(None)
            return test_core.ok("[0]")
        self.post.side_effect=revoke
        self.assertEqual(self.tick()["status"],"skipped")
        self.assertEqual(self.post.call_count,1)

    def test_missing_answer_rate_never_pays_reviewer(self):
        self.cap(100000)
        route=dict(self.routes[0])
        route.pop("usd_out")
        route.pop("usd_in")
        with patch.dict(os.environ,PROVIDERS=json.dumps([route])):
            self.assertEqual(self.tick()["status"],"pending")
        self.post.assert_not_called()
