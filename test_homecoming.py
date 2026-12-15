"""Synthetic time and residents only. No devices or external model requests."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

import app
import archive
import homecoming
import household
import life
import store
import test_core
from test_life import instant

MINUTE = life.MINUTE
QUESTION = "我不在的时候，你都做了些什么？"


class Returns(unittest.TestCase):
    chat = test_core.TestCore.chat

    def setUp(self):
        self.enterContext(patch.dict(os.environ, HOME_TIMEZONE="Asia/Shanghai"))
        test_core.TestCore.setUp(self)
        self.start = instant("10:00")
        self.clock = self.enterContext(patch("app.now", return_value=self.start))
        self.http = self.enterContext(patch("gateway.httpx.post", return_value=test_core.ok("好")))
        self.url = self.path + "/homecoming"
        self.other = "/residents/" + self.d + "/homecoming"

    def settings(self, **changes):
        response = self.c.patch(self.path+"/life", json=changes)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def enable(self, **kw):
        options = dict(enabled=True, homecoming=True, away_minutes=30,
                       explore=False, interests=["绘画"])
        return self.settings(**(options | kw))

    def advance(self, minutes):
        while minutes:
            step = min(5, minutes)
            self.clock.return_value += step*MINUTE
            app.life_tick(resident=self.f)
            minutes -= step

    def view(self):
        return self.c.get(self.url).json()

    def claim(self):
        result = self.c.post(self.url)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()["card"]

    def system(self):
        return self.http.call_args.kwargs["json"]["messages"][0]["content"]

    def test_opt_in_bounds_and_auth(self):
        self.assertFalse(self.settings(enabled=True)["homecoming"])
        self.advance(30)
        self.assertIsNone(self.claim())
        for invalid in ({"homecoming": "true"}, {"away_minutes": True}, {"away_minutes": 29},
                        {"away_minutes": 10081}, {"away_minutes": "60"}):
            self.assertEqual(self.c.patch(self.path+"/life", json=invalid).status_code, 422)
        self.assertEqual(self.settings(homecoming=True)["away_minutes"], 360)
        self.assertEqual(self.view()["since"], self.start+30*MINUTE)
        self.assertEqual(self.c.get(self.path+"/life").json()["away"]["completed"], {})
        self.c.headers.clear()
        self.assertEqual(self.c.get(self.url).status_code, 401)
        self.assertEqual(self.c.post(self.url).status_code, 401)
        self.assertEqual(self.c.post(self.url+"/old/ack").status_code, 401)

    def test_return_without_chat_across_devices(self):
        self.enable(growth=False)
        self.advance(29)
        self.assertIsNone(self.claim())
        self.assertEqual(self.view()["since"], self.start)
        self.clock.return_value += MINUTE
        self.assertTrue(self.view()["ready"])
        self.assertIsNone(self.view()["card"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = list(pool.map(lambda _: self.claim(), range(2)))
        self.assertEqual(one, two)
        self.assertEqual(self.view()["card"], one)
        self.assertEqual(one["text"], "我这阵子画了会儿画。")
        self.assertEqual(one["simulated_ms"], 30*MINUTE)
        self.assertEqual(one["highlights"], [dict(activity="绘画", count=1, days=1,
                                                  last_at=self.start+30*MINUTE)])
        self.assertFalse(self.view()["ready"])
        self.assertEqual(self.c.get(self.path+"/inbox").json(), [])
        self.assertEqual(self.c.get(self.path+"/records/turn").json(), [])
        self.assertIsNone(self.c.get(self.other).json()["card"])
        ack = "/"+one["id"]+"/ack"
        self.assertEqual(self.c.post(self.other+ack).status_code, 404)
        for _ in range(2):
            self.assertTrue(self.c.post(self.url+ack).json()["read"])
        self.assertTrue(self.view()["card"]["read"])
        self.advance(30)
        self.assertNotEqual(self.claim()["id"], one["id"])
        self.assertEqual(self.c.post(self.url+ack).status_code, 404)
        self.assertFalse(self.view()["card"]["read"])
        self.http.assert_not_called()

    def test_direct_question_no_extra_calls_or_replayed_arrival(self):
        self.enable()
        self.advance(30)
        self.assertEqual(self.chat("return", QUESTION).status_code, 200)
        first = self.view()["card"]
        self.assertIn(first["text"], self.system())
        self.assertEqual(self.http.call_count, 1)
        self.advance(30)
        self.assertTrue(self.view()["ready"])
        self.assertEqual(self.chat("return", QUESTION).status_code, 200)
        self.assertEqual(self.http.call_count, 1)
        self.assertTrue(self.view()["ready"])
        self.assertEqual(first, self.view()["card"])
        self.assertNotEqual(self.claim()["id"], first["id"])

    def test_greeting_then_explicit_question_only(self):
        self.enable()
        self.advance(30)
        self.chat("hi", "我回来了")
        card = self.view()["card"]
        self.assertNotIn(card["text"], self.system())
        self.chat("story", "假设我不在的时候，你都做了些什么？")
        self.assertNotIn(card["text"], self.system())
        self.chat("ask", "你最近过得怎么样？")
        self.assertIn(card["text"], self.system())
        self.c.post(self.url+"/"+card["id"]+"/ack")
        self.chat("again", QUESTION)
        self.assertNotIn(card["text"], self.system())
        self.assertEqual(self.http.call_count, 4)

    def test_short_chat_restarts_interval_for_only_one_resident(self):
        self.enable()
        self.c.patch("/residents/"+self.d+"/life", json=dict(
            enabled=True, homecoming=True, away_minutes=30))
        self.advance(25)
        self.assertEqual(self.chat("short").status_code, 200)
        self.advance(5)
        self.assertFalse(self.view()["ready"])
        self.assertIsNone(self.claim())
        self.assertTrue(self.c.get(self.other).json()["ready"])
        self.advance(25)
        self.assertEqual(self.claim()["elapsed_ms"], 30*MINUTE)
        self.assertTrue(self.c.get(self.other).json()["ready"])

    def test_urgent_and_declined_chat(self):
        self.enable()
        self.advance(30)
        for key, answer in (("pass", "[PASS]\n我先歇会儿。"),
                            ("later", "[LATER 10]\n稍后再聊。\n回来啦。")):
            self.http.return_value = test_core.ok(answer)
            self.assertEqual(self.chat(key).status_code, 200)
            self.assertTrue(self.view()["ready"])
            self.assertIsNone(self.view()["card"])
        self.http.return_value = test_core.ok("好")
        self.c.post(self.path+"/chat", json=dict(request_id="now", urgent=True, text=QUESTION))
        self.assertNotIn("小屋模拟近况", self.system())
        self.assertEqual(self.c.get(self.path+"/inbox").json(), [])

    def test_failure_and_rollback_preserve_window(self):
        self.enable()
        self.advance(30)
        before = self.view()
        with patch("app.with_reminder", side_effect=RuntimeError("rollback")):
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                self.chat("broken")
        self.assertEqual(before, self.view())
        self.assertEqual(self.c.get(self.path+"/records/turn").json(), [])
        self.http.return_value = httpx.Response(502)
        self.assertEqual(self.chat("failed", QUESTION).status_code, 503)
        self.assertEqual(before, self.view())
        self.assertIn("画了会儿画", self.claim()["text"])

    def test_pause_clears_old_summary_and_stops_only_collection(self):
        self.enable()
        self.advance(30)
        first = self.claim()
        self.chat("stop", "别再提了")
        self.assertFalse(self.view()["active"])
        self.assertIsNone(self.view()["card"])
        self.assertEqual(self.c.post(self.url+"/"+first["id"]+"/ack").status_code, 404)
        self.enable()
        self.advance(30)
        self.assertFalse(self.view()["active"])
        self.assertEqual(self.c.get(self.path+"/life").json()["spent_minutes"], 60)
        self.chat("resume", "可以继续聊了")
        self.assertEqual(self.view()["since"], self.clock.return_value)
        self.assertIsNone(self.claim())
        for switch in ("autonomy", "enabled", "homecoming"):
            self.advance(30)
            self.assertIsNotNone(self.claim())
            state = self.settings(**{switch: False})
            self.assertIsNone(state["away"])
            self.assertIsNone(state["recap"])
            self.settings(**{switch: True})
            self.assertFalse(self.view()["ready"])

    def test_completed_share_keeps_priority_and_is_not_repeated(self):
        self.enable(share_daily=True)
        self.advance(30)
        share, = self.c.get(self.path+"/inbox").json()
        self.assertEqual(share["activity"], "绘画")
        self.assertIsNone(self.claim()["text"])
        self.advance(30)
        self.assertIsNone(self.claim()["text"])
        self.assertEqual(self.c.get(self.path+"/inbox").json(), [share])
        self.http.assert_not_called()

    def test_restarts_skip_elapsed_time_and_preserve_card(self):
        self.enable()
        self.advance(30)
        for delay in (60, 120):
            self.clock.return_value += delay*MINUTE
            app.life_tick(restart=True, resident=self.f)
        card = self.claim()
        self.assertEqual((card["elapsed_ms"], card["gap_ms"], card["simulated_ms"]),
                         (210*MINUTE, 180*MINUTE, 30*MINUTE))
        self.assertEqual(card["gap_count"], 2)
        self.assertEqual(card["highlights"][0]["count"], 1)
        self.clock.return_value += 1440*MINUTE
        app.life_tick(restart=True, resident=self.f)
        self.assertEqual(self.view()["card"], card)
        gap = self.claim()
        self.assertEqual(gap["simulated_ms"], 0)
        self.assertEqual(gap["gap_ms"], 1440*MINUTE)
        self.assertIsNone(gap["text"])
        self.assertEqual(gap["highlights"], [])

    def test_restore_mid_window_and_old_state(self):
        self.enable()
        self.advance(30)
        self.claim()
        self.advance(30)
        expected = self.c.get(self.path+"/life").json()
        with tempfile.TemporaryDirectory() as tmp:
            folder, key = Path(tmp), "ab"*32
            archive.restore(io.BytesIO(archive.export(self.f)), folder/"one.sqlite")
            name = household.capture(folder, key)["name"]
            household.recover(folder/name, key, folder/"all.sqlite")
            for target in ("one.sqlite", "all.sqlite"):
                with store.db(sqlite_path=folder/target) as q:
                    restored = life.load(q, self.f, 0)
                    for field in ("homecoming", "away_minutes", "away", "recap"):
                        self.assertEqual(expected[field], restored.pop(field))
                    life.save(q, self.f, restored)
                    legacy = life.load(q, self.f, 0)
                    self.assertFalse(legacy["homecoming"])
                    self.assertIsNone(legacy["away"])


class LocalRules(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, HOME_TIMEZONE="Asia/Shanghai"))
        self.start = instant("10:00")
        self.s = life.initial(self.start)
        life.configure(self.s, life.Settings(enabled=True, homecoming=True, away_minutes=30),
                       self.start)

    def test_rollback_and_stalls_do_not_replay(self):
        s, start = self.s, self.start
        for minute in range(5, 31, 5):
            life.advance(s, start+minute*MINUTE)
        original = deepcopy(s["away"])
        life.advance(s, start-15*MINUTE, restart=True)
        self.assertFalse(homecoming.ready(s, start-15*MINUTE))
        self.assertEqual(homecoming.arrival(s, start-15*MINUTE), {})
        life.advance(s, start+30*MINUTE)
        self.assertEqual(s["away"], original)
        life.advance(s, start+36*MINUTE)
        self.assertEqual(s["away"]["gap_ms"], 6*MINUTE)
        self.assertEqual(s["away"]["completed"], original["completed"])

    def test_unfinished_and_abandoned_activities(self):
        s = self.s
        s.update(activity="绘画", remaining=16, recent=["绘画"]*3, day="2030-01-01")
        life.advance(s, self.start+MINUTE)
        self.assertEqual(s["choices"][-1]["reason"], "重复或疲惫，提前结束")
        life.advance(s, self.start+30*MINUTE)
        self.assertIsNone(homecoming.arrival(s, s["last"])["recap"]["text"])

    def test_prompts_expire_and_pre_start_time_does_not_count(self):
        s = self.s
        life.configure(s, life.Settings(homecoming=False), self.start)
        life.configure(s, life.Settings(homecoming=True), self.start+30_000)
        for n in range(5, 36, 5):
            life.advance(s, self.start+n*MINUTE)
        s.update(homecoming.arrival(s, s["last"]))
        self.assertEqual(s["recap"]["simulated_ms"], 35*MINUTE-30_000)
        s["away_minutes"] = 2880
        self.assertTrue(homecoming.prompt(s, s["last"]+MINUTE, QUESTION))
        self.assertFalse(homecoming.prompt(s, s["last"]+1440*MINUTE, QUESTION))

    def test_summary_whitelist_days_and_recency(self):
        s = self.s
        s.update(diary="私密日记", sleep_episode={"text":"梦中故事"}, cues={"阅读":"私聊编号"})
        for day in range(2):
            s["day"] = "2030-01-0"+str(day+1)
            for n, name in enumerate(("阅读", "绘画", "阅读", "散步", "私密活动")):
                homecoming.completed(s, self.start+(day*1440+30*(n+1))*MINUTE, name)
        result = homecoming.arrival(s, self.start+2*1440*MINUTE)["recap"]
        self.assertEqual([i["activity"] for i in result["highlights"]], ["阅读", "散步"])
        self.assertEqual(result["highlights"][0]["days"], 2)
        self.assertEqual(result["highlights"][0]["count"], 4)
        for private in ("私密日记", "梦中故事", "私聊编号", "私密活动"):
            self.assertNotIn(private, json.dumps(result, ensure_ascii=False))
        self.assertEqual(len(s["away"]["completed"]), 3)
