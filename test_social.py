"""Fictional households, controlled wall/monotonic clocks, no real API calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx

import app
import archive
import household
import life
import rooms
import social
import store
import test_core
import test_spending

MINUTE = life.MINUTE
visit_loop = app.visit_loop


async def idle(stop):
    await stop.wait()


class Social(unittest.TestCase):
    # Reuse the isolated PostgreSQL schema / SQLite file and mocked model gateway.
    view = test_spending.Spending.view
    cap = test_spending.Spending.cap
    chat = test_core.TestCore.chat

    def setUp(self):
        self.enterContext(patch("app.visit_loop", idle))
        test_spending.Spending.setUp(self)
        self.enterContext(patch("rooms.monotonic", side_effect=lambda: self.stamp/1000))
        self.third = "other"
        self.assertEqual(self.c.post("/residents", json=dict(id=self.third, persona="局外人")).status_code, 200)

    def configure(self, who, **data):
        result = self.c.patch("/residents/"+who+"/life", json=data)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def enable(self, door="auto", paid=False):
        self.configure(self.f, enabled=True, visit_peers=[self.d], interests=["绘画"],
                       explore=False, visit_provider="main" if paid else "")
        self.configure(self.d, enabled=True, visit_peers=[self.f], daily_minutes=0,
                       visit_door=door, visit_provider="backup" if paid else "")

    def settings(self, who):
        return self.c.get("/residents/"+who+"/life").json()

    def adjust(self, who, **data):
        with store.db() as q:
            s = life.load(q, who, self.stamp)
            s.update(data)
            life.save(q, who, s)

    def test_schedule_is_local_to_each_resident(self):
        self.enable()
        for who in (self.f, self.d):
            self.configure(who, plan_ahead=True, visit_door="auto")
        result = self.c.post(self.path+"/promises", json=dict(
            id="soon", body="提醒", due=self.stamp+4*MINUTE, slack=0))
        self.assertEqual(result.status_code, 200)
        with store.db() as q:
            def free(who, peer):
                return social.available(q, who, peer, life.load(q, who, self.stamp), self.stamp)
            self.assertFalse(free(self.f, self.d))
            self.assertTrue(free(self.d, self.f))

    def snapshot(self):
        return self.c.get("/rooms").json()

    def scenes(self, who):
        return self.c.get("/residents/"+who+"/scenes").json()

    def advance(self, minutes):
        while minutes:
            amount = min(minutes, 5)
            self.stamp += amount*MINUTE
            app.life_tick()
            minutes -= amount
        return rooms.outing

    def invite(self, **options):
        self.enable(**options)
        item = self.advance(30)
        self.assertIsNotNone(item)
        self.assertEqual(item.people, (self.f, self.d))
        return item

    def decide(self, item, action, host=None):
        return self.c.post(f"/rooms/{host or self.d}/tickets/{item.ticket}/{action}")

    def run_visit(self, item, seconds=5):
        self.stamp += seconds*1000
        social.process(item, app.lock, app.now)

    def assert_finished(self, reason):
        view = self.snapshot()
        self.assertIsNone(view["social_visit"])
        self.assertEqual(view["recent_visits"][0]["state"], reason)
        self.assertNotIn(self.d, rooms.floor)
        self.assertEqual(view["locations"][self.f], self.f)
        self.assertEqual(view["locations"][self.d], self.d)

    def test_owner_only_and_mutual_opt_in(self):
        for peers in ([self.f], ["@owner"], ["@hall"], ["unknown"]):
            self.assertEqual(self.c.patch(self.path+"/life", json=dict(visit_peers=peers)).status_code, 422)
        for bad in (dict(visit_door="open"), dict(visit_provider="missing"),
                    dict(visit_peers=[self.d]*17)):
            self.assertEqual(self.c.patch(self.path+"/life", json=bad).status_code, 422)
        self.assertEqual(self.settings(self.f)["visit_peers"], [])
        self.configure(self.f, enabled=True, visit_peers=[self.d])
        self.configure(self.d, enabled=True)
        self.assertIsNone(self.advance(30))
        self.configure(self.d, visit_peers=[self.f], visit_door="closed")
        self.assertIsNone(self.advance(30))
        self.assertIsNone(self.settings(self.d)["visit_last"])
        self.c.headers.clear()
        self.assertEqual(self.c.get("/rooms").status_code, 401)
        self.assertEqual(self.c.patch(self.path+"/life", json={"visit_peers": []}).status_code, 401)
        self.post.assert_not_called()

    def test_local_real_scheduler_order_visibility_and_cooldown(self):
        item = self.invite()
        self.assertEqual(self.snapshot()["social_visit"]["state"], "waiting")
        self.assertEqual(self.snapshot()["locations"][self.f], self.f)
        self.assertEqual(self.scenes(self.f), [])
        self.assertEqual(self.decide(item, "allow").status_code, 409)
        self.run_visit(item, 4)
        self.assertIs(rooms.outing, item)
        self.stamp += 1000

        async def exercise():
            stop = asyncio.Event()
            worker = asyncio.create_task(visit_loop(stop, interval=.01))
            try:
                for _ in range(150):
                    if rooms.outing is None:
                        break
                    await asyncio.sleep(.02)
            finally:
                stop.set()
                await worker
        asyncio.run(exercise())
        self.assert_finished("done")
        self.run_visit(item)
        left, right = self.scenes(self.f), self.scenes(self.d)
        self.assertEqual(len(left), 2)
        self.assertEqual({e["event_id"] for e in left}, {e["event_id"] for e in right})
        self.assertEqual({e["room"] for e in left}, {self.d})
        for row in left:
            self.assertIn("本地模拟", row["recollection"])
            self.assertTrue(row["recollection"].startswith("我说" if row["speaker"] == self.f else "我听见"))
        self.assertEqual(self.scenes(self.third), [])
        self.assertEqual(self.c.get(self.path+"/records/turn").json(), [])
        self.assertEqual(self.c.get(self.path+"/inbox").json(), [])
        self.assertEqual(self.c.post(f"/rooms/{self.d}/knock/{self.third}").status_code, 409)
        self.assertIsNone(self.advance(30))
        self.post.assert_not_called()

    def test_ask_deny_does_not_grant_access_or_reveal_topic(self):
        item = self.invite(door="ask")
        self.run_visit(item, 45)
        self.assertEqual(self.decide(item, "allow", self.third).status_code, 404)
        self.assertEqual(self.decide(item, "deny").status_code, 200)
        self.assert_finished("denied")
        self.assertEqual(self.decide(item, "allow").status_code, 404)
        self.assertEqual(self.settings(self.d)["visit_topics"], {})
        self.assertEqual(self.scenes(self.d), [])
        self.assertIsNone(self.advance(30))
        self.post.assert_not_called()

    def test_approval_is_one_shot_and_movement_revokes_it(self):
        item = self.invite(door="ask")
        self.assertTrue(self.decide(item, "allow").json()["pending"])
        self.assertEqual(self.decide(item, "allow").status_code, 409)
        self.c.post("/rooms/"+self.d+"/move/hall")
        self.run_visit(item)
        self.assertIsNone(rooms.outing)
        self.assertEqual(rooms.location(self.f), self.f)
        self.assertEqual(rooms.location(self.d), rooms.HALL)
        self.assertEqual(self.scenes(self.f), [])

    def test_approval_is_not_a_manual_lease(self):
        item = self.invite(door="ask")
        self.assertTrue(self.decide(item, "allow").json()["pending"])
        self.assertEqual(self.c.post(f"/rooms/{self.d}/knock/{self.third}").status_code, 409)
        self.run_visit(item)
        self.assert_finished("done")
        self.assertEqual(self.decide(item, "allow").status_code, 404)
        self.assertEqual(self.c.post(f"/rooms/{self.d}/knock/{self.third}").status_code, 409)

    def test_timeout_even_after_approval(self):
        item = self.invite(door="ask")
        self.decide(item, "allow")
        self.run_visit(item, 60)
        self.assert_finished("expired")
        self.assertEqual(self.scenes(self.d), [])

    def test_host_can_decline_without_owner(self):
        item = self.invite()
        self.adjust(self.d, energy=42)
        self.run_visit(item)
        self.assert_finished("declined")
        self.assertEqual(self.scenes(self.d), [])
        self.post.assert_not_called()

    def test_room_already_has_manual_guest(self):
        self.c.post("/rooms/"+self.d+"/present")
        ticket = self.c.post("/rooms/"+self.d+"/knock/@owner").json()["ticket"]
        self.c.post(f"/rooms/{self.d}/tickets/{ticket}/allow")
        self.enable()
        self.assertIsNone(self.advance(30))
        self.assertEqual(rooms.location(rooms.OWNER), self.d)
        self.assertIsNone(self.settings(self.f)["visit_last"])

    def test_manual_rejection_cooldown_blocks_auto_knock(self):
        self.enable()
        self.advance(29)
        self.c.post("/rooms/"+self.d+"/present")
        ticket = self.c.post(f"/rooms/{self.d}/knock/{self.f}").json()["ticket"]
        self.c.post(f"/rooms/{self.d}/tickets/{ticket}/deny")
        self.assertIsNone(self.advance(1))

    def test_shutdown_restart_and_both_backup_formats(self):
        item = self.invite(door="ask")
        self.decide(item, "allow")
        rooms.reset()
        app.life_tick(restart=True)
        self.run_visit(item)
        self.assertIsNone(rooms.outing)
        self.assertEqual(self.scenes(self.f), [])
        self.assertIsNone(self.advance(30))
        with tempfile.TemporaryDirectory() as tmp:
            root, key = Path(tmp), "cd"*32
            name = household.capture(root, key)["name"]
            household.recover(root/name, key, root/"all.sqlite")
            archive.restore(io.BytesIO(archive.export(self.f)), root/"one.sqlite")
            for file in ("all.sqlite", "one.sqlite"):
                with store.db(sqlite_path=root/file) as q:
                    s = life.load(q, self.f, 0)
                    self.assertEqual(s["visit_peers"], [self.d])
                    self.assertEqual(s["visit_last"]["peer"], self.d)
                    self.assertNotIn(item.ticket, json.dumps(s))

    def test_withdrawing_consent_stops_pending_and_does_not_reset_limit(self):
        item = self.invite()
        self.configure(self.d, visit_peers=[])
        self.assert_finished("settings")
        self.configure(self.d, visit_peers=[self.f])
        self.run_visit(item)
        self.assertIsNone(self.advance(30))
        self.assertEqual(self.scenes(self.d), [])

    def test_reminder_preempts_after_knock_and_dispatches(self):
        item = self.invite()
        self.assertEqual(self.c.post(self.path+"/promises",
            json=dict(id="now", body="提醒", due=self.stamp+MINUTE)).status_code, 200)
        self.run_visit(item)
        self.assert_finished("interrupted")
        self.stamp += MINUTE
        app.tick()
        self.assertEqual(self.c.get(self.path+"/inbox").json()[0]["id"], "now")
        self.assertEqual(self.scenes(self.f), [])

    def test_no_models_without_cap_or_with_mixed_modes(self):
        self.enable(paid=True)
        self.assertIsNone(self.advance(30))
        self.cap(0)
        self.assertIsNone(self.advance(30))
        self.cap(25000)
        self.configure(self.d, visit_provider="")
        self.assertIsNone(self.advance(30))
        self.post.assert_not_called()

    def test_provider_isolation_and_preemption_by_stop(self):
        self.cap(25000)
        item = self.invite(paid=True)
        with store.db() as q:
            q("UPDATE resident SET persona=? WHERE id=?", "未授权的私人设定", self.f)
            q("INSERT INTO turn VALUES(?,?,?,?,?,?,?,?)", self.f, "secret", 1,
              "私聊暗号", "私人回答", "mock", "[]", 1)
        def reply(*args, **kwargs):
            self.assertEqual(rooms.location(self.f), self.d)
            self.assertEqual(kwargs["json"]["max_tokens"], 128)
            self.assertNotIn("tools", kwargs["json"])
            if self.post.call_count == 1:
                return test_core.ok("一起看看窗外吧。")
            self.assertIn("一起看看窗外吧。", str(kwargs))
            self.assertNotIn("绘画", str(kwargs))
            self.assertEqual(self.c.post("/rooms/stop").status_code, 200)
            return test_core.ok("迟到了。")
        self.post.side_effect = reply
        self.run_visit(item)
        self.assert_finished("stopped")
        self.assertEqual(self.post.call_count, 2)
        for private in ("未授权的私人设定", "私聊暗号", "私人回答", self.f, self.d):
            self.assertNotIn(private, str(self.post.call_args_list))
        for who, provider in ((self.f, "main"), (self.d, "backup")):
            scene, = self.scenes(who)
            self.assertIn("一起看看窗外吧。", scene["recollection"])
            row, = self.c.get("/residents/"+who+"/records/attempt").json()
            self.assertEqual((row["provider"], row["stage"]), (provider, "visit"))
        self.assertEqual(self.view()["spent_microusd"], 240)
        self.assertEqual(self.scenes(self.third), [])

    def test_cap_is_required_on_each_model_call(self):
        self.cap(25000)
        item = self.invite(paid=True)
        def first(*args, **kwargs):
            self.cap(None)
            return test_core.ok("我想和你聊一会儿。")
        self.post.side_effect = first
        self.run_visit(item)
        self.assert_finished("budget_blocked")
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(len(self.scenes(self.f)), 1)

    def test_skip_unavailable_and_no_retry(self):
        self.cap(25000)
        item = self.invite(paid=True)
        self.post.return_value = test_core.ok("SKIP")
        self.run_visit(item)
        self.assert_finished("skipped")
        self.run_visit(item)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.scenes(self.f), [])
        self.assertEqual(self.view()["spent_microusd"], 120)

    def test_slow_provider_does_not_hold_room_or_resident_locks(self):
        self.cap(25000)
        item = self.invite(paid=True)
        entered, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("network work must not hold resident locks")
            return test_core.ok("不应该被发布")
        self.post.side_effect = slow
        with ThreadPoolExecutor(max_workers=2) as pool:
            task = pool.submit(self.run_visit, item)
            try:
                self.assertTrue(entered.wait(5))
                social.process(item, app.lock, app.now)
                self.configure(self.f, autonomy=False)
            finally:
                release.set()
            task.result(timeout=5)
        self.assert_finished("settings")
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.scenes(self.d), [])

    def test_private_chat_cancels_pending(self):
        item = self.invite()
        self.assertEqual(self.chat("interrupt", "我回来了").status_code, 200)
        self.run_visit(item)
        self.assert_finished("chat")
        self.assertEqual(self.scenes(self.f), [])
        self.assertEqual(self.post.call_count, 1)

    def test_no_auto_entry_at_night_or_during_pause(self):
        self.enable()
        self.assertEqual(self.chat("pause", "别再提了").status_code, 200)
        self.assertIsNone(self.advance(30))
        self.assertEqual(self.chat("resume", "可以继续聊了").status_code, 200)
        self.stamp += 12*60*MINUTE
        app.life_tick(restart=True)
        self.assertIsNone(self.advance(30))
        self.assertEqual(self.settings(self.f)["activity"], "睡眠")
        self.assertEqual(self.scenes(self.f), [])

    def test_late_first_reply_is_discarded_but_accounted(self):
        self.cap(25000)
        item = self.invite(paid=True)
        def late(*args, **kwargs):
            self.stamp += 60_000
            return test_core.ok("晚到的发言")
        self.post.side_effect = late
        self.run_visit(item)
        self.assert_finished("expired")
        self.assertEqual(self.view()["spent_microusd"], 120)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.scenes(self.d), [])

    def test_provider_error_does_not_fall_back_or_turn_into_local_speech(self):
        self.cap(25000)
        item = self.invite(paid=True)
        self.post.return_value = httpx.Response(502)
        self.run_visit(item)
        self.assert_finished("failed")
        self.assertEqual(self.post.call_count, 1)
        self.assertGreater(self.view()["held_microusd"], 0)
        self.assertEqual(self.scenes(self.d), [])

    def test_two_paid_replies_appear_in_speech_order(self):
        self.cap(25000)
        item = self.invite(paid=True)
        self.post.side_effect = [test_core.ok("我在画一扇窗。"), test_core.ok("我想看看窗外。")]
        self.run_visit(item)
        self.assert_finished("done")
        self.assertEqual(self.view()["spent_microusd"], 240)
        for person in item.people:
            answer, question = self.scenes(person)
            self.assertIn("我在画一扇窗。", question["recollection"])
            self.assertIn("我想看看窗外。", answer["recollection"])
            self.assertIn("模型对话", answer["recollection"])
            self.assertGreater(answer["created"], question["created"])
        self.assertEqual(self.post.call_count, 2)

    def test_reminder_arrives_before_model_returns(self):
        self.cap(25000)
        item = self.invite(paid=True)
        def collision(*args, **kwargs):
            response = self.c.post(self.path+"/promises",
                json=dict(id="urgent", body="喝水", due=self.stamp+30_000))
            self.assertEqual(response.status_code, 200)
            self.stamp += 30_000
            app.tick()
            return test_core.ok("先搁下这句话。")
        self.post.side_effect = collision
        self.run_visit(item)
        self.assert_finished("interrupted")
        self.assertEqual(self.scenes(self.d), [])
        self.assertEqual(self.c.get(self.path+"/inbox").json()[0]["id"], "urgent")
        self.assertEqual(self.post.call_count, 1)

    def test_simultaneous_opportunities_and_same_stripe(self):
        self.enable()
        self.configure(self.d, daily_minutes=720)
        shared = threading.Lock()
        with patch("app.lock", return_value=shared):
            item = self.advance(30)
            self.assertIsNotNone(item)
            self.run_visit(item)
            self.assert_finished("done")
            self.assertEqual(len(self.scenes(self.d)), 2)
            self.assertIsNone(self.advance(30))
            self.assertEqual(len(self.snapshot()["recent_visits"]), 1)

    def test_persistent_cooldowns_and_clock_rollback(self):
        item = self.invite()
        self.run_visit(item)
        state = self.settings(self.f)
        day = lambda t: life.local(t).date().isoformat()
        for elapsed in (-social.DAY, 60_000, social.DAY, 7*social.DAY-1):
            t = item.created + elapsed
            self.assertFalse(social.eligible(state, day(t), t, item.topic, self.d))
        t = item.created+7*social.DAY
        self.assertTrue(social.eligible(state, day(t), t, item.topic, self.d))

    def test_worker_expires_room_while_model_is_still_running(self):
        self.cap(25000)
        self.invite(paid=True)
        self.stamp += 5000
        entered, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("visit worker stalled")
            return test_core.ok("过期发言")
        self.post.side_effect = slow

        async def exercise():
            stop = asyncio.Event()
            worker = asyncio.create_task(visit_loop(stop, interval=.01))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                self.assertEqual(rooms.location(self.f), self.d)
                self.stamp += 61_000
                for _ in range(150):
                    if rooms.outing is None:
                        break
                    await asyncio.sleep(.02)
                self.assertIsNone(rooms.outing)
                self.assertEqual(rooms.location(self.f), self.f)
            finally:
                release.set()
                stop.set()
                await worker

        asyncio.run(exercise())
        self.assert_finished("expired")
        self.assertEqual(self.scenes(self.d), [])
        self.assertEqual(self.post.call_count, 1)

    def test_stop_while_host_waits_for_budget(self):
        self.cap(25000)
        item = self.invite(paid=True)
        self.post.return_value = test_core.ok("我画了一盆花")
        entered, release = threading.Event(), threading.Event()
        admit = app.spending.admit

        def delayed(*args, **kwargs):
            if item.published == 1:
                entered.set()
                if not release.wait(10):
                    raise RuntimeError("未能叫停")
            return admit(*args, **kwargs)

        with patch("spending.admit", delayed), ThreadPoolExecutor(1) as worker:
            future = worker.submit(self.run_visit, item)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(self.c.post("/rooms/stop").status_code, 200)
            finally:
                release.set()
            future.result(timeout=10)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(len(self.scenes(self.d)), 1)
        self.assertEqual(self.view()["calls"], 1)
        self.assertEqual(self.view()["held_microusd"], 0)
        self.assertEqual(self.view()["pending"], 0)
        with store.db() as q:
            self.assertEqual(q("SELECT status FROM attempt WHERE resident=?",self.d),[{"status":"cancelled"}])

    def test_topic_is_pair_specific(self):
        item=self.invite()
        self.run_visit(item)
        self.stamp=item.created+social.DAY
        for who,peers in ((self.f,[self.d,self.third]),(self.d,[self.f]),(self.third,[self.f])):
            self.configure(who,enabled=True,visit_peers=peers)
            self.adjust(who,last=self.stamp,activity="空闲",energy=90,load=0,sleepiness=0)
        def schedule(a,b):
            return social.schedule([(a,[b],self.stamp,item.topic)],app.lock,app.now)
        self.assertIsNone(schedule(self.d,self.f))
        self.assertIsNone(schedule(self.f,self.d))
        self.assertIsNotNone(schedule(self.f,self.third))

    def change_admitted_limit(self, limit, *, on_host=False):
        from contextlib import contextmanager
        self.cap(25000)
        item = self.invite(paid=True)
        self.post.return_value = test_core.ok("我画了一棵树")
        changed = []
        @contextmanager
        def switch():
            with store.db() as q:
                yield q
            if item.published == int(on_host) and not changed:
                changed.append(self.cap(limit))
        with patch("gateway.db", switch):
            self.run_visit(item)
        self.assertEqual(len(changed), 1)
        self.assertGreater(changed[0]["held_microusd"], 0)
        self.assertEqual(self.view()["held_microusd"], 0)
        self.assertEqual(self.view()["pending"], 0)
        self.assertEqual(self.view()["calls"], self.post.call_count)

    def test_zero_before_guest_send(self):
        self.change_admitted_limit(0)
        self.post.assert_not_called()
        self.assertEqual(self.scenes(self.d), [])

    def test_remove_cap_before_host_send(self):
        self.change_admitted_limit(None, on_host=True)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(len(self.scenes(self.d)), 1)
        self.assertEqual(self.view()["spent_microusd"], 120)

    def test_lower_cap_below_reservation(self):
        self.change_admitted_limit(100)
        self.post.assert_not_called()

    def test_repriced_cap_covers_one_hold_exactly(self):
        self.change_admitted_limit(2304)
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.view()["spent_microusd"], 120)

    def test_regrant_cannot_resume_video_invite(self):
        self.cap(1000000)
        self.enable(paid=True)
        state=self.configure(self.f,auto_video=True,video_discuss=True)
        item=social.schedule([(self.f,[self.d],self.stamp,"观影")],app.lock,app.now,
                             video_version=state["video_version"])
        self.assertIsNotNone(item)
        self.configure(self.f)
        self.configure(self.f,natural_recall=True)
        self.configure(self.f,video_discuss=True)
        self.assertIs(rooms.outing,item)
        self.configure(self.f,video_discuss=False)
        self.configure(self.f,video_discuss=True)
        self.run_visit(item)
        self.assertIsNone(rooms.outing)
        self.post.assert_not_called()
