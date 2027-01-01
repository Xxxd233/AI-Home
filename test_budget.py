"""No credentials, real paid requests or production residents."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx

import app
import budget
import household
import initiative
import life
import store
import test_core
from test_life import instant


ROUTE = dict(id="notes", base="https://notes.invalid/v1", key_env="INITIATIVE_KEY",
             model="mock", usd_in=1, usd_out=2)
TEXT = "我刚画了一会儿，想试试蓝色。"
DAY = 1440 * life.MINUTE


class Autonomous(unittest.TestCase):
    chat = test_core.TestCore.chat

    def setUp(self):
        self.enterContext(patch.dict(os.environ, HOME_TIMEZONE="Asia/Shanghai",
                          INITIATIVE_PROVIDERS=json.dumps([ROUTE]), INITIATIVE_KEY="test-note",
                          REFLECTION_PROVIDERS="[]"))
        self.post = self.enterContext(patch("gateway.httpx.post", return_value=test_core.ok(TEXT)))
        test_core.TestCore.setUp(self)
        self.stamp = instant("10:00")
        self.enterContext(patch("app.now", side_effect=lambda: self.stamp))
        self.enterContext(patch("gateway.now", side_effect=lambda: self.stamp))
        self.set(enabled=True, share_daily=True, explore=False, interests=["绘画"])

    def set(self, **settings):
        response = self.c.patch(self.path+"/life", json=settings)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def opt_in(self, calls=3, limit=5000):
        self.set(share_model=True, daily_share_calls=calls, daily_share_microusd=limit)

    def view(self):
        return self.c.get(self.path+"/budget").json()

    def inbox(self):
        return self.c.get(self.path+"/inbox").json()

    def candidate(self, name="绘画", **changes):
        with store.db() as q:
            s = life.load(q,self.f,self.stamp)
            s.update(last=self.stamp, share_candidate=dict(at=self.stamp,activity=name), **changes)
            life.save(q,self.f,s)
        return app.life_tick(resident=self.f)

    def queue(self):
        job, = self.candidate()
        return job

    def test_default_local_and_cost_free(self):
        self.assertFalse(self.c.get(self.path+"/life").json()["share_model"])
        self.assertEqual(self.candidate(), [])
        item, = self.inbox()
        self.assertEqual(item["source"], "local")
        self.assertEqual(self.view()["stages"], [])
        self.post.assert_not_called()

    def test_limits_and_switch_cannot_be_bypassed(self):
        for field, value in [("daily_share_calls", 4), ("daily_share_calls", True),
                             ("daily_share_microusd", 0.5), ("daily_share_microusd",-1),
                             ("share_model","yes"), ("share_meter",{})]:
            self.assertEqual(self.c.patch(self.path+"/life",json={field:value}).status_code,422)
        self.set(share_model=True)
        app.process_share(*self.queue())
        self.opt_in(calls=0)
        app.process_share(*self.queue())
        self.opt_in(limit=2303)
        app.process_share(*self.queue())
        self.opt_in()
        job = self.queue()
        self.set(share_model=False)
        self.set(share_model=True)
        app.process_share(*job)
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.view()["initiative"]["calls_used"], 0)
        self.post.assert_not_called()

    def test_route_must_be_single_priced_and_separate(self):
        self.opt_in()
        for data in ([], [dict(ROUTE,usd_in=0)], [dict(ROUTE,id="main")],
                     [dict(ROUTE,key_env="TEST_KEY")], [ROUTE,dict(ROUTE,id="extra")]):
            with patch.dict(os.environ, INITIATIVE_PROVIDERS=json.dumps(data)):
                app.process_share(*self.queue())
        for env in (dict(INITIATIVE_KEY=""),dict(INITIATIVE_PROVIDERS="broken")):
            with patch.dict(os.environ, **env):
                app.process_share(*self.queue())
        self.assertEqual(self.view()["initiative"]["calls_used"], 0)
        self.post.assert_not_called()

    def test_full_activity_idempotency_and_minimal_input(self):
        self.opt_in(limit=2304)
        jobs = []
        for _ in range(30):
            self.stamp += life.MINUTE
            jobs.extend(app.life_tick(resident=self.f))
        job, = jobs
        self.post.assert_not_called()
        app.process_share(*job)
        app.process_share(*job)
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.post.call_args.args, ("https://notes.invalid/v1/chat/completions",))
        payload = self.post.call_args.kwargs["json"]
        self.assertNotIn("tools",payload)
        self.assertEqual(payload["max_tokens"],128)
        self.assertNotIn(self.f,str(payload))
        self.assertNotIn(self.d,str(payload))
        self.assertIn("绘画",str(payload))
        self.assertLess(len(json.dumps(payload,ensure_ascii=False).encode()),budget.INPUT_ALLOWANCE)
        self.assertEqual([(x["source"],x["body"]) for x in self.inbox()],[("model",TEXT)])
        view = self.view()
        self.assertEqual(view["activity_minutes"],30)
        self.assertAlmostEqual(view["known_usd"],0.00012)
        self.assertEqual(view["stages"][0]["stage"],"initiative")
        self.assertEqual(view["initiative"]["spent_microusd"],120)
        self.assertEqual(view["initiative"]["remaining_microusd"],2184)
        self.assertEqual(view["initiative"]["required_microusd"],2304)
        self.assertFalse(view["initiative"]["can_reserve"])
        self.assertEqual(view["initiative"]["held_microusd"],0)
        self.assertIsNone(view["provider_balance"])
        self.assertEqual(self.c.get("/residents/"+self.d+"/budget").json()["stages"],[])
        self.assertEqual(self.c.get(self.path+"/records/turn").json(),[])
        self.assertEqual(self.candidate(),[])
        self.assertEqual(self.post.call_count,1)

    def test_unknown_cost_survives_restart_and_resets_on_new_day(self):
        self.opt_in()
        self.post.return_value = httpx.Response(200,json={"choices":[{"message":{"content":TEXT}}]})
        app.process_share(*self.queue())
        msg, = self.inbox()
        self.c.post(self.path+"/shares/"+msg["id"]+"/ack")
        app.life_tick(restart=True,resident=self.f)
        view = self.view()
        self.assertEqual(view["unpriced"],1)
        self.assertEqual(view["initiative"]["held_microusd"],2304)
        self.assertEqual(view["initiative"]["level"],"pending")
        self.stamp += DAY
        self.assertEqual(self.view()["initiative"]["calls_used"],0)
        self.assertEqual(self.view()["stages"],[])
        self.stamp -= 2*DAY
        self.assertTrue(self.view()["initiative"]["clock_rollback"])

    def test_failure_no_retry_no_fallback(self):
        self.opt_in()
        self.post.side_effect = httpx.ReadTimeout("fixture")
        with self.assertLogs(level="WARNING"):
            app.process_share(*self.queue())
        self.stamp += 4*60*life.MINUTE
        self.set(share_model=False)
        self.opt_in()
        app.process_share(*self.queue())
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.inbox(),[])
        self.assertEqual(self.view()["initiative"]["held_microusd"],2304)
        self.assertEqual(self.view()["unpriced"],1)
        self.stamp += DAY
        self.post.side_effect = None
        app.process_share(*self.queue())
        self.assertEqual(self.post.call_count,2)
        self.assertEqual(self.view()["initiative"]["spent_microusd"],120)

    def test_refusal_and_malformed_reply_do_not_become_messages(self):
        self.opt_in(calls=2)
        self.post.side_effect = [test_core.ok("SKIP"),test_core.ok("我想休息。\n[LATER 10]")]
        app.process_share(*self.queue())
        self.assertEqual(self.candidate(),[])
        self.stamp += 3*60*life.MINUTE
        app.process_share(*self.queue())
        self.stamp += 3*60*life.MINUTE
        app.process_share(*self.queue())
        self.assertEqual(self.post.call_count,2)
        self.assertEqual(self.inbox(),[])
        self.assertEqual(self.view()["initiative"]["level"],"exhausted")
        self.assertEqual(self.view()["initiative"]["spent_microusd"],240)

    def test_chat_and_duplicate_while_writing(self):
        self.opt_in()
        job = self.queue()
        entered = threading.Event()
        release = threading.Event()
        def mock(url,**kw):
            if url.startswith(ROUTE["base"]):
                entered.set()
                if not release.wait(8):
                    raise RuntimeError("provider held up the resident lock")
                return test_core.ok(TEXT)
            return test_core.ok("收到")
        self.post.side_effect = mock
        worker = threading.Thread(target=app.process_share,args=job)
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            held = self.view()["initiative"]
            self.assertEqual((held["calls_used"],held["held_microusd"]),(1,2304))
            app.process_share(*job)
            self.assertEqual(self.chat("hello","先聊别的").status_code,200)
        finally:
            release.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.post.call_count,2)
        self.assertEqual(self.inbox(),[])
        self.assertAlmostEqual(self.view()["known_usd"],0.00024)
        self.assertEqual(self.view()["initiative"]["spent_microusd"],120)
        self.assertEqual(self.candidate(),[])
        self.assertIn("一小时内",self.c.get(self.path+"/life").json()["decisions"][-1]["reason"])

    def test_switch_off_while_writing_still_accounts(self):
        self.opt_in()
        def disable(*args,**kwargs):
            self.set(autonomy=False)
            return test_core.ok(TEXT)
        self.post.side_effect = disable
        app.process_share(*self.queue())
        self.assertEqual(self.inbox(),[])
        self.assertEqual(self.view()["initiative"]["spent_microusd"],120)

    def test_new_reminder_takes_priority(self):
        self.opt_in()
        def timer(*args,**kwargs):
            res=self.c.post(self.path+"/promises",json=dict(id="p",body="喝水",due=self.stamp+60000))
            self.assertEqual(res.status_code,200)
            return test_core.ok(TEXT)
        self.post.side_effect = timer
        app.process_share(*self.queue())
        self.assertEqual(self.inbox(),[])
        self.stamp+=60000
        app.tick()
        self.assertEqual([x["kind"] for x in self.inbox()],["promise"])
        self.assertEqual(self.view()["initiative"]["calls_used"],1)

    def test_backup_pending_never_replays(self):
        self.opt_in()
        r,key=self.queue()
        with store.db() as q:
            state=life.load(q,r,self.stamp)
            self.assertIsNotNone(initiative.claim(q,r,state,self.stamp,key))
            life.save(q,r,state)
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            secret="ac"*32
            name=household.capture(folder,secret)["name"]
            target=folder/"recovered.sqlite"
            household.recover(folder/name,secret,target)
            with store.db(sqlite_path=target) as q:
                state=life.load(q,r,self.stamp)
                life.advance(state,self.stamp,restart=True)
                self.assertIsNone(initiative.claim(q,r,state,self.stamp,key))
                self.assertEqual(budget.allowance(state,self.stamp)["held_microusd"],2304)
        app.life_tick(restart=True,resident=r)
        app.process_share(r,key)
        self.post.assert_not_called()

    def test_own_spend_on_request_no_other_resident(self):
        self.chat("a","你好")
        self.assertNotIn("已知估算",str(self.post.call_args.kwargs["json"]))
        app.chat(self.d,app.Chat(request_id="other",text="另一个人的私聊"))
        self.chat("b","你今天花了多少钱")
        prompt=self.post.call_args.kwargs["json"]["messages"][0]["content"]
        self.assertIn("0.00012000 美元",prompt)
        self.assertNotIn("另一个人的私聊",prompt)
        self.assertEqual(self.view()["initiative"]["calls_used"],0)
        self.assertEqual(self.post.call_count,3)

    def test_recent_contact_fatigue_and_personal_interest(self):
        for key in ("a","b","c"):
            self.chat(key)
        self.assertEqual(self.candidate(),[])
        self.stamp+=60*life.MINUTE
        with store.db() as q:
            s=life.load(q,self.f,self.stamp)
            self.assertFalse(initiative.motivation(q,self.f,s,"绘画",self.stamp)[0])
            s["cues"]={"绘画":"self"}
            self.assertTrue(initiative.motivation(q,self.f,s,"绘画",self.stamp)[0])
            s.update(energy=40,load=60)
            self.assertFalse(initiative.motivation(q,self.f,s,"绘画",self.stamp)[0])
        self.assertEqual(self.inbox(),[])

    def test_warning_thresholds_and_rounding(self):
        self.assertEqual(budget.price(dict(usd_in=.01,usd_out=.02),2,3),1)
        self.opt_in()
        self.post.return_value=httpx.Response(200,json={"choices":[{"message":{"content":"SKIP"}}],
                           "usage":{"prompt_tokens":2000,"completion_tokens":100}})
        app.process_share(*self.queue())
        for limit,level in [(2751,"normal"),(2750,"low"),(2304,"critical"),(2200,"exhausted")]:
            self.set(daily_share_microusd=limit)
            self.assertEqual(self.view()["initiative"]["level"],level)
        self.assertEqual(self.view()["initiative"]["spent_microusd"],2200)

    def test_local_midnight_and_auth(self):
        self.assertEqual(self.c.get(self.path+"/budget",headers={"Authorization":""}).status_code,401)
        self.stamp=instant("23:59")
        self.chat("a")
        self.assertEqual(self.view()["stages"][0]["calls"],1)
        self.stamp+=life.MINUTE
        self.assertEqual(self.view()["stages"],[])
        self.assertEqual(self.view()["day"],"2030-01-02")

    def test_overrun_freezes_even_with_cash_remaining(self):
        self.opt_in(limit=10000)
        self.post.return_value=httpx.Response(200,json={"choices":[{"message":{"content":"SKIP"}}],
                             "usage":{"prompt_tokens":3000,"completion_tokens":30}})
        app.process_share(*self.queue())
        self.stamp+=4*60*life.MINUTE
        app.process_share(*self.queue())
        self.assertEqual(self.post.call_count,1)
        view=self.view()["initiative"]
        self.assertEqual(view["spent_microusd"],3060)
        self.assertEqual(view["level"],"pending")
        self.assertFalse(view["can_reserve"])

    def test_zero_usage_does_not_release_reservation(self):
        self.opt_in()
        self.post.return_value=httpx.Response(200,json={"choices":[{"message":{"content":"SKIP"}}],
                             "usage":{"prompt_tokens":0,"completion_tokens":0}})
        app.process_share(*self.queue())
        self.assertEqual(self.view()["unpriced"],1)
        self.assertEqual(self.view()["initiative"]["held_microusd"],2304)

    def test_late_and_stale_drafts(self):
        self.opt_in()
        job=self.queue()
        self.stamp+=30*life.MINUTE
        app.process_share(*job)
        self.post.assert_not_called()
        def late(*args,**kwargs):
            self.stamp+=30*life.MINUTE
            return test_core.ok(TEXT)
        self.post.side_effect=late
        app.process_share(*self.queue())
        self.assertEqual(self.inbox(),[])
        self.assertEqual(self.view()["initiative"]["spent_microusd"],120)

    def test_scheduler_processes_queued_draft(self):
        self.opt_in()
        job=self.queue()
        ticks=iter([[job]])
        async def exercise():
            stop=asyncio.Event()
            worker=asyncio.create_task(app.life_loop(stop,interval=.01))
            try:
                for _ in range(150):
                    if self.post.called:
                        break
                    await asyncio.sleep(.02)
            finally:
                stop.set()
                await worker
        with patch("app.life_tick",side_effect=lambda:next(ticks,[])):
            asyncio.run(exercise())
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.inbox()[0]["body"],TEXT)

    def interrupted_finish(self, blocked):
        self.opt_in()
        job = self.queue()
        from contextlib import nullcontext
        # Successful admission must create the real policy row for dispatch.
        admission = patch("spending.admit",return_value=(None,"exhausted")) if blocked else nullcontext()
        with patch("initiative.finish", side_effect=RuntimeError("模拟停机")), admission:
            with self.assertRaisesRegex(RuntimeError,"模拟停机"):
                app.process_share(*job)
        self.assertEqual(self.view()["initiative"]["held_microusd"],2304)
        with patch.dict(os.environ,INITIATIVE_PROVIDERS="[]"):
            for _ in range(2):
                app.life_tick(restart=True,resident=self.f)
        self.assertEqual(self.inbox(),[])
        self.assertEqual(self.post.call_count,0 if blocked else 1)
        view = self.view()["initiative"]
        self.assertEqual(view["held_microusd"],0)
        self.assertEqual(view["calls_used"],0 if blocked else 1)
        self.assertEqual(view["spent_microusd"],0 if blocked else 120)

    def test_recover_unsubmitted(self):
        self.interrupted_finish(True)

    def test_recover_known_charge_without_route(self):
        self.interrupted_finish(False)

    def test_revoke_draft_after_admission(self):
        from contextlib import contextmanager
        self.opt_in()
        job=self.queue()
        @contextmanager
        def revoke():
            with store.db() as q:
                yield q
            if not getattr(revoke,"done",False):
                revoke.done=True
                self.set(share_model=False)
        with patch("gateway.db",revoke):
            app.process_share(*job)
        self.post.assert_not_called()
        self.assertEqual(self.view()["initiative"]["calls_used"],0)
        self.assertEqual(self.view()["stages"],[])

    def test_restored_zero_usage_retains_personal_hold(self):
        self.opt_in()
        r,key=self.queue()
        with store.db() as q:
            state=life.load(q,r,self.stamp)
            self.assertIsNotNone(initiative.claim(q,r,state,self.stamp,key))
            life.save(q,r,state)
            q("""INSERT INTO attempt(resident,request_id,run_id,stage,status,created,input_tokens,
                output_tokens,estimated_usd,charge_microusd)
                VALUES(?,?,?,'initiative','ok',?,0,0,0,0)""",r,"initiative:"+key,key,self.stamp)
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            secret="cd"*32
            result=household.capture(folder,secret)
            target=folder/"recovered.sqlite"
            household.recover(folder/result["name"],secret,target)
            for _ in range(2):
                with store.db(sqlite_path=target) as q:
                    state=life.load(q,r,self.stamp)
                    budget.reconcile(q,r,state)
                    life.save(q,r,state)
                    view=budget.allowance(state,self.stamp)
                    self.assertEqual((view["level"],view["held_microusd"],view["calls_used"]),
                                     ("pending",2304,1))
                    run=state["share_meter"]["runs"][0]
                    self.assertEqual(run["status"],"unconfirmed")
                    self.assertNotIn("amount_microusd",run)
                    self.assertEqual(len(q("SELECT 1 FROM budget_notice WHERE target=? AND kind='unknown'",r)),1)
        self.post.assert_not_called()

    def test_note_cooldown_scope(self):
        import gateway
        self.opt_in()
        view=self.view()["initiative"]
        with patch("gateway.time.monotonic",return_value=100) as clock:
            for _ in range(2):
                gateway.circuit.record(ROUTE["id"],True)
            self.assertIsNotNone(budget.check(view)[0])
            for _ in range(2):
                gateway.circuit.record(gateway.circuit_id("initiative",ROUTE["id"]),True)
            self.assertIsNone(budget.check(view)[0])
            clock.return_value=161
            self.assertIsNotNone(budget.check(view)[0])
