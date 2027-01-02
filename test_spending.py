"""Owner-only budget, with disposable households and no real providers."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

import httpx

import app
import archive
import gateway
import household
import life
import spending
import store
import test_core
from test_life import instant


class Spending(unittest.TestCase):
    chat = test_core.TestCore.chat

    def setUp(self):
        # The rest of the suite shares a PG database. Isolate this whole-house
        # policy as well as its clock, ledger and notices in a per-test schema.
        url = os.getenv("TEST_DATABASE_URL")
        if url:
            import psycopg
            from psycopg import sql
            name = "lab_" + uuid.uuid4().hex
            schema = sql.Identifier(name)
            with psycopg.connect(url) as conn:
                conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))

            def cleanup():
                with psycopg.connect(url) as conn:
                    conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))

            self.addCleanup(cleanup)
            isolated = psycopg.conninfo.make_conninfo(url,options="-csearch_path="+name)
            self.enterContext(patch.dict(os.environ,TEST_DATABASE_URL=isolated))
        self.stamp = instant("10:00")
        self.enterContext(patch.dict(os.environ,HOME_TIMEZONE="Asia/Shanghai",
                                     REFLECTION_PROVIDERS="[]",INITIATIVE_PROVIDERS="[]"))
        self.enterContext(patch("app.now",side_effect=lambda:self.stamp))
        self.enterContext(patch("gateway.now",side_effect=lambda:self.stamp))
        self.post = self.enterContext(patch("gateway.httpx.post",return_value=test_core.ok("收到")))
        test_core.TestCore.setUp(self)
        self.routes = gateway.providers()
        self.url = "/household/budget"

    def view(self):
        return self.c.get(self.url).json()

    def cap(self, value):
        response = self.c.put(self.url,json=dict(
            daily_microusd=value,expected_revision=self.view()["revision"]))
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def alerts(self):
        return self.c.get("/household/alerts").json()

    def generate(self, who, key):
        return gateway.generate(who,key,[dict(role="user",content="测试")],only=self.routes[0])

    def test_default_off_opt_in_counts_prior_calls_and_stale_change(self):
        self.assertIsNone(self.view()["daily_microusd"])
        self.assertEqual(self.chat("a").status_code,200)
        self.assertNotIn("max_tokens",self.post.call_args.kwargs["json"])
        view = self.cap(120)
        self.assertEqual((view["level"],view["spent_microusd"]),("exhausted",120))
        stale = self.c.put(self.url,json=dict(expected_revision=0,daily_microusd=None))
        self.assertEqual(stale.status_code,409)
        self.assertEqual(self.chat("b").status_code,409)
        self.assertEqual(self.chat("a").status_code,200)
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.c.get(self.path+"/trace/b").json()["unpriced"],0)
        self.assertEqual(self.c.get(self.path+"/budget").json()["unpriced"],0)
        self.assertEqual(self.view()["calls"],1)
        self.assertIsNone(self.view()["provider_balance"])
        self.cap(None)
        self.assertEqual(self.chat("b").status_code,200)
        self.assertEqual(self.view()["spent_microusd"],240)

    def test_return_summary_still_available_at_zero_budget(self):
        self.cap(0)
        path = self.path+"/homecoming"
        response = self.c.patch(self.path+"/life",json=dict(
            enabled=True,homecoming=True,away_minutes=30,interests=["散步"],explore=False))
        self.assertEqual(response.status_code,200)
        for _ in range(6):
            self.stamp += 5*life.MINUTE
            app.life_tick(resident=self.f)
        self.assertEqual(self.chat("no-credit","我不在的时候你做了什么？").status_code,409)
        self.assertTrue(self.c.get(path).json()["ready"])
        card = self.c.post(path).json()["card"]
        self.assertEqual(card["highlights"][0]["activity"],"散步")
        self.assertEqual(self.view()["calls"],0)
        self.post.assert_not_called()

    def test_validation_and_owner_only(self):
        for data in ({}, {"expected_revision":0}, {"daily_microusd":20},
                     dict(expected_revision=0,daily_microusd=-1),
                     dict(expected_revision=0,daily_microusd=True),
                     dict(expected_revision=0,daily_microusd="123"),
                     dict(expected_revision=0,daily_microusd=20,extra=True)):
            self.assertEqual(self.c.put(self.url,json=data).status_code,422)
        self.cap(0)
        key = self.alerts()[0]["id"]
        self.c.headers.clear()
        self.assertEqual(self.c.get(self.url).status_code,401)
        self.assertEqual(self.c.put(self.url,json=dict(
            expected_revision=1,daily_microusd=None)).status_code,401)
        self.assertEqual(self.c.get("/household/alerts").status_code,401)
        self.assertEqual(self.c.post("/household/alerts/"+key+"/ack").status_code,401)

    def test_concurrent_last_reservation_is_exclusive(self):
        self.cap(6144)
        entered = threading.Event()
        release = threading.Event()

        def slow(*args,**kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("network I/O must not hold the policy lock")
            return test_core.ok("收到")

        self.post.side_effect = slow
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(self.generate,self.f,"first")
            try:
                self.assertTrue(entered.wait(5))
                view=self.view()
                self.assertEqual((view["pending"],view["held_microusd"]),(1,6144))
                other=pool.submit(self.generate,self.d,"other")
                with self.assertRaises(gateway.BudgetBlocked):
                    other.result(timeout=4)
                self.assertEqual(self.post.call_count,1)
            finally:
                release.set()
            first.result(timeout=5)
        self.assertEqual(self.post.call_args.kwargs["json"]["max_tokens"],2048)
        view=self.view()
        self.assertEqual((view["pending"],view["held_microusd"],view["spent_microusd"]),(0,0,120))
        self.assertEqual(view["remaining_microusd"],6024)
        self.assertEqual(view["calls"],1)

    def test_failed_primary_holds_enough_for_exactly_one_backup(self):
        self.cap(12288)
        self.post.side_effect=[httpx.Response(502),test_core.ok("备用成功")]
        self.assertEqual(self.chat("a").json()["model"],"backup/m")
        view=self.view()
        self.assertEqual((view["held_microusd"],view["unpriced"],view["spent_microusd"]),(6144,1,120))
        self.assertEqual(self.chat("b").status_code,409)
        self.assertEqual(self.post.call_count,2)
        self.assertEqual(self.view()["calls"],2)
        self.assertEqual({item["kind"] for item in self.alerts()},{"unknown","insufficient"})

    def test_failed_primary_cannot_send_backup_with_no_funds(self):
        self.cap(6144)
        self.post.return_value=httpx.Response(502)
        self.assertEqual(self.chat("a").status_code,409)
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.view()["held_microusd"],6144)
        self.assertEqual(self.c.get(self.path+"/records/turn").json(),[])
        trace=self.c.get(self.path+"/trace/a").json()
        self.assertEqual([a["status"] for a in trace["attempts"]],["502","budget_blocked","budget_blocked"])
        self.assertEqual(trace["unpriced"],1)
        self.assertEqual(gateway.circuit.remaining("backup"),0)

    def test_uncertain_commit_leaves_durable_pending(self):
        self.cap(6144)
        with patch("gateway.db",side_effect=[gateway.db(),gateway.db(),OSError("fixture")]):
            with self.assertLogs(level="ERROR"):
                self.assertEqual(self.chat("a").status_code,409)
        store.init()
        self.assertEqual(self.view()["pending"],1)
        self.assertEqual(self.view()["held_microusd"],6144)
        self.assertEqual(self.chat("a").status_code,409)
        self.assertEqual(self.chat("b").status_code,409)
        self.assertEqual(self.post.call_count,1)

    def test_unpriced_route_is_not_free_and_affordable_backup_can_run(self):
        self.cap(10000)
        routes=[dict(self.routes[0],usd_in=0),dict(self.routes[1],usd_out=100),self.routes[2]]
        with patch.dict(os.environ,PROVIDERS=json.dumps(routes)):
            self.assertEqual(self.chat("a").json()["model"],"last/m")
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.view()["calls"],1)
        self.assertEqual({n["kind"] for n in self.alerts()},{"unpriced","insufficient"})

    def test_unknown_prior_charges_block_until_new_day(self):
        self.post.return_value=httpx.Response(200,json={"choices":[{"message":{"content":"收到"}}]})
        self.assertEqual(self.chat("a").status_code,200)
        self.assertEqual(self.cap(9000)["level"],"unknown")
        self.assertEqual(self.chat("b").status_code,409)
        self.stamp = instant("00:00")+1440*life.MINUTE
        self.assertEqual(self.view()["level"],"normal")
        self.post.return_value=test_core.ok("收到")
        self.assertEqual(self.chat("b").status_code,200)
        self.stamp-=life.MINUTE
        self.assertEqual(self.view()["level"],"clock")
        self.assertEqual(self.chat("c").status_code,409)
        self.assertEqual(self.post.call_count,2)

    def test_overrun_blocks_and_keeps_actual_estimate(self):
        self.cap(50000)
        self.post.return_value=httpx.Response(200,json={"choices":[{"message":{"content":"收到"}}],
                                         "usage":{"prompt_tokens":7000,"completion_tokens":80}})
        self.generate(self.f,"a")
        self.assertEqual(self.view()["level"],"overrun")
        self.assertEqual(self.view()["spent_microusd"],7160)
        self.assertEqual(self.chat("b").status_code,409)
        self.assertEqual(self.post.call_count,1)
        self.assertEqual([n["kind"] for n in self.alerts()],["overrun"])

    def test_thresholds_ack_and_new_day(self):
        self.chat("a")
        for cap,kind in [(150,"low"),(125,"critical"),(120,"exhausted")]:
            self.assertEqual(self.cap(cap)["level"],kind)
            item,=self.alerts()
            self.assertEqual((item["target"],item["kind"]),("",kind))
            url="/household/alerts/"+item["id"]+"/ack"
            first=self.c.post(url).json()
            self.stamp+=1
            self.assertEqual(self.c.post(url).json(),first)
            self.cap(cap)
            self.assertFalse(self.alerts())
        self.assertEqual(self.c.post("/household/alerts/absent/ack").status_code,404)
        self.stamp+=1440*life.MINUTE
        self.cap(0)
        self.assertEqual(len(self.alerts()),1)
        self.assertEqual(self.alerts()[0]["day"],"2030-01-02")
        self.assertEqual(self.post.call_count,1)

    def test_tool_continuation_is_separately_authorized(self):
        self.cap(6144)
        call=dict(type="function",id="t",function=dict(name="recall",arguments='{"topic":"茶"}'))
        self.post.return_value=test_core.ok(None,tool_calls=[call])
        self.assertEqual(self.chat("tool",tool=True).status_code,409)
        self.assertEqual(self.post.call_count,1)
        trace=self.c.get(self.path+"/trace/tool").json()
        self.assertEqual(trace["attempts"][-1]["stage"],"after_tool")
        self.assertEqual(self.view()["spent_microusd"],120)
        self.assertEqual(self.view()["calls"],1)

        self.cap(20000)
        self.post.return_value=test_core.ok("重复调用")
        self.assertEqual(self.chat("tool",tool=True).status_code,409)
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.view()["spent_microusd"],120)

    def test_pause_blocks_rooms_and_reflection_but_free_reminder_works(self):
        self.c.patch(self.path+"/life",json=dict(enabled=True,reflect=True))
        self.c.post(self.path+"/chat",json=dict(request_id="video",text="看完了",video_event="one"))
        neutral=dict(self.routes[0],key_env="Q_KEY",id="q",model="q")
        self.cap(0)
        with patch.dict(os.environ,REFLECTION_PROVIDERS=json.dumps([neutral]),Q_KEY="mock"):
            result=self.c.post(self.path+"/reflections/video/run").json()
            self.assertEqual(result["status"],"budget_blocked")
        for who in ("@owner",self.f):
            self.c.post("/rooms/"+who+"/move/hall")
        res=self.c.post("/rooms/say",json=dict(text="你好",replies=1))
        self.assertEqual(res.json()["status"],"budget_blocked")
        self.c.post(self.path+"/promises",json=dict(id="timer",body="喝水",due=self.stamp+30000))
        self.stamp+=30000
        app.tick()
        self.assertEqual(self.c.get(self.path+"/inbox").json()[0]["body"],"喝水")
        self.assertEqual(self.post.call_count,1)

    def test_house_rejection_returns_resident_allowance(self):
        self.cap(0)
        note=dict(self.routes[0],id="note",key_env="INITIATIVE_KEY")
        with patch.dict(os.environ,INITIATIVE_PROVIDERS=json.dumps([note]),INITIATIVE_KEY="mock"):
            self.c.patch(self.path+"/life",json=dict(enabled=True,share_daily=True,share_model=True,
                       daily_share_calls=1,daily_share_microusd=4000))
            def draft():
                with store.db() as q:
                    s=life.load(q,self.f,self.stamp)
                    s.update(share_candidate=dict(at=self.stamp,activity="绘画"))
                    life.save(q,self.f,s)
                job,=app.life_tick(resident=self.f)
                app.process_share(*job)

            draft()
            own=self.c.get(self.path+"/budget").json()["initiative"]
            self.assertEqual((own["calls_used"],own["held_microusd"]),(0,0))
            self.assertEqual(self.view()["calls"],0)
            self.assertEqual(self.c.get(self.path+"/inbox").json(),[])
            self.post.assert_not_called()
            from contextlib import contextmanager
            changed=[]
            @contextmanager
            def pause_after_commit():
                with store.db() as q:
                    yield q
                if not changed:
                    changed.append(self.cap(0))
            self.cap(4000)
            with patch("gateway.db",pause_after_commit):
                draft()
            self.assertEqual(changed[0]["held_microusd"],2304)
            self.post.assert_not_called()
            own=self.c.get(self.path+"/budget").json()["initiative"]
            self.assertEqual((own["calls_used"],own["held_microusd"]),(0,0))
            self.assertEqual(self.view()["held_microusd"],0)
            self.cap(4000)
            self.post.return_value=test_core.ok("我想再画一张。")
            draft()
            self.assertEqual(self.view()["spent_microusd"],120)
            self.assertEqual(self.c.get(self.path+"/budget").json()["initiative"]["spent_microusd"],120)
            alerts=[row for row in self.alerts() if row["scope"]=="initiative"]
            self.assertEqual([a["target"] for a in alerts],[self.f])
            self.assertEqual(self.post.call_count,1)

    def test_backup_keeps_policy_and_ack_out_of_single_resident_archive(self):
        self.cap(0)
        item,=self.alerts()
        self.c.post("/household/alerts/"+item["id"]+"/ack")
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            key="28"*32
            filename=household.capture(folder,key)["name"]
            target=folder/"house.sqlite"
            household.recover(folder/filename,key,target)
            with store.db(sqlite_path=target) as q:
                self.assertEqual(spending.report(q,self.stamp)["daily_microusd"],0)
                self.assertEqual(q("SELECT acknowledged FROM budget_notice")[0]["acknowledged"],self.stamp)
            single=folder/"single.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),single)
            with store.db(sqlite_path=single) as q:
                self.assertEqual(q("SELECT * FROM house_budget"),[])
                self.assertEqual(q("SELECT * FROM budget_notice"),[])
        self.post.assert_not_called()

    def test_long_context_needs_larger_hold(self):
        self.cap(6500)
        self.assertEqual(self.chat("long","画"*3000).status_code,409)
        self.post.assert_not_called()
        self.assertEqual(self.view()["spent_microusd"],0)
        self.assertEqual(self.view()["calls"],0)

    def test_fractional_prices_round_up_without_extra_call(self):
        self.cap(42)
        tiny=dict(self.routes[0],usd_in=.01,usd_out=.01)
        gateway.generate(self.f,"round",[dict(role="user",content="测试")],only=tiny)
        self.assertEqual(self.view()["spent_microusd"],2)
        self.assertEqual(self.view()["remaining_microusd"],40)
        with self.assertRaises(gateway.BudgetBlocked):
            gateway.generate(self.f,"round2",[dict(role="user",content="测试")],only=tiny)
        self.assertEqual(self.post.call_count,1)

    def test_settlement_after_midnight_uses_original_day(self):
        self.stamp=instant("23:59")
        self.cap(6500)
        started=self.stamp
        def delayed(*args,**kwargs):
            self.stamp+=2*life.MINUTE
            self.cap(6500)
            return test_core.ok("回答")
        self.post.side_effect=delayed
        self.generate(self.f,"late")
        self.assertEqual(self.view()["calls"],0)
        self.assertFalse(self.alerts())
        with store.db() as q:
            self.assertEqual(spending.report(q,started)["spent_microusd"],120)

    def test_resume_interrupted_request_warns_once_and_reserves(self):
        self.cap(10000)
        with store.db() as q:
            q("""INSERT INTO attempt(resident,request_id,status,created,reserved_microusd)
                 VALUES(?,?,'pending',?,?)""",self.f,"lost",self.stamp,7000)
        for _ in range(2):
            with store.db() as q:
                spending.resume(q,self.stamp)
        self.assertEqual([row["kind"] for row in self.alerts()],["unknown"])
        self.assertEqual(self.view()["remaining_microusd"],3000)
        self.assertEqual(self.chat("another").status_code,409)
        self.post.assert_not_called()

        self.assertEqual(self.view()["pending"],0)
        self.assertEqual(self.chat("lost").status_code,409)
        self.assertEqual(self.cap(8000)["level"],"low")
        self.assertIn("low",[row["kind"] for row in self.alerts()])
        self.post.assert_not_called()

    def test_preupgrade_charge_is_included(self):
        with store.db() as q:
            q("""INSERT INTO attempt(resident,request_id,status,created,estimated_usd)
                 VALUES(?,?,'ok',?,?)""",self.d,"legacy",self.stamp,0.00012)
        self.assertEqual(self.cap(6200)["spent_microusd"],120)
        self.assertEqual(self.chat("a").status_code,409)
        self.post.assert_not_called()

    def test_unknown_zero_usage_before_limit(self):
        self.post.return_value=httpx.Response(200,json=dict(choices=[dict(message=dict(content="成功"))],
            usage=dict(prompt_tokens=0,completion_tokens=0)))
        self.assertEqual(self.chat("zero").status_code,200)
        self.assertEqual(self.cap(10000)["level"],"unknown")
        self.assertEqual(self.chat("next").status_code,409)
        self.assertEqual(self.post.call_count,1)

    def test_old_zero_usage_is_unknown_even_after_restore(self):
        with store.db() as q:
            q("""INSERT INTO attempt(resident,request_id,status,created,input_tokens,output_tokens,
                 estimated_usd,charge_microusd,stage,ms) VALUES(?,?,'ok',?,0,0,0,0,'chat',12)""",
              self.f,"old",self.stamp)
        self.assertEqual(self.view()["unpriced"],1)
        self.assertEqual(self.c.get(self.path+"/budget").json()["unpriced"],1)
        self.assertEqual(self.c.get(self.path+"/trace/old").json()["unpriced"],1)
        self.assertEqual(self.cap(25000)["level"],"unknown")
        self.assertEqual(self.chat("later").status_code,409)
        self.post.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/"old.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),target)
            with store.db(sqlite_path=target) as q:
                self.assertEqual(spending.report(q,self.stamp)["uncovered"],1)
                self.assertEqual(q("SELECT estimated_usd FROM attempt WHERE request_id='old'")[0]["estimated_usd"],0)
        self.stamp+=86400000
        self.assertEqual(self.view()["unpriced"],0)

    def test_policy_changes_during_dispatch_check(self):
        self.cap(9000)
        with store.db() as q:
            reads=[]
            def changed(sql,*args):
                reads.append(sql)
                self.cap(0)
                return q(sql,*args)
            self.assertFalse(spending.permits_dispatch(changed,self.stamp,require_limit=True))
            self.assertEqual(len(reads),1)
        self.assertEqual(self.view()["daily_microusd"],0)

    def test_concurrent_settlement_before_final_authorization(self):
        # Settle a real second gateway call (mock HTTP) at the last database
        # read. Settlement changes the ledger, not the policy revision.
        revision=self.cap(20000)["revision"]
        started,release=threading.Event(),threading.Event()
        def delayed(*args,**kwargs):
            started.set()
            if not release.wait(10):
                raise RuntimeError("settlement timeout")
            return httpx.Response(200,json=dict(choices=[dict(message=dict(content="收到"))],
                usage=dict(prompt_tokens=8000,completion_tokens=10)))
        self.post.side_effect=delayed
        with ThreadPoolExecutor(1) as pool,store.db() as q:
            other=pool.submit(self.generate,self.d,"concurrent")
            try:
                self.assertTrue(started.wait(10))
                self.assertTrue(spending.permits_dispatch(q,self.stamp,require_limit=True))
                reads=[]
                def interleave(sql,*args):
                    reads.append(sql)
                    # On the old split path, release only before the final
                    # revision read. On the fixed path, before the single query.
                    if "house_budget" in sql and ("attempt" in sql or "SELECT revision" in sql):
                        release.set()
                        other.result(timeout=10)
                    return q(sql,*args)
                self.assertFalse(spending.permits_dispatch(interleave,self.stamp,require_limit=True))
                self.assertEqual(len(reads),1)
            finally:
                release.set()
        view=self.view()
        self.assertEqual((view["revision"],view["overruns"],view["calls"]),(revision,1,1))
        self.assertEqual(self.post.call_count,1)

    def test_reflection_budget_revoked_after_reservation(self):
        self.c.patch(self.path+"/life",json=dict(enabled=True,reflect=True))
        self.c.post(self.path+"/chat",json=dict(request_id="video",text="看完了",video_event="one"))
        neutral=dict(self.routes[0],key_env="Q_KEY",id="q",model="q")
        self.cap(100000)
        original=gateway.generate
        def wrapped(*args,**kw):
            check=kw["before_send"]
            def revoke():
                self.cap(0)
                return check()
            kw["before_send"]=revoke
            return original(*args,**kw)
        with patch.dict(os.environ,REFLECTION_PROVIDERS=json.dumps([neutral]),Q_KEY="mock"), \
                patch("gateway.generate",side_effect=wrapped):
            result=self.c.post(self.path+"/reflections/video/run").json()
        self.assertEqual(result["status"],"skipped")
        view=self.view()
        self.assertEqual((view["daily_microusd"],view["held_microusd"],view["calls"]),(0,0,1))
        self.assertEqual(self.post.call_count,1)

    def test_chat_zero_after_admission(self):
        self.cap(100000)
        def revoke():
            self.cap(0)
            return self.stamp
        real=gateway.spending.permits_dispatch
        def check(q,stamp,**kw):
            revoke()
            return real(q,stamp,**kw)
        with patch("spending.permits_dispatch",side_effect=check):
            self.assertEqual(self.chat("late").status_code,409)
        self.post.assert_not_called()
        self.assertEqual(self.view()["held_microusd"],0)

    def test_paid_length_not_replayed(self):
        response=test_core.ok("未完").json()
        response["choices"][0]["finish_reason"]="length"
        self.post.return_value=gateway.httpx.Response(200,json=response)
        self.assertEqual(self.chat("cut").status_code,503)
        self.post.reset_mock()
        self.assertEqual(self.chat("cut").status_code,409)
        self.post.assert_not_called()

    def test_placeholder_output(self):
        response=test_core.ok("非空").json()
        response["usage"]["completion_tokens"]=0
        self.post.return_value=gateway.httpx.Response(200,json=response)
        self.cap(100000)
        self.assertEqual(self.chat("zero").status_code,200)
        self.assertEqual(self.view()["unpriced"],1)
        self.assertGreater(self.view()["held_microusd"],0)

    def test_authorization_db_failure(self):
        self.cap(100000)
        with self.assertLogs(level="ERROR"),patch("gateway.db",side_effect=[
                gateway.db(),OSError("check"),gateway.db()]):
            self.assertEqual(self.chat("verify").status_code,409)
        self.post.assert_not_called()
        self.assertEqual(self.view()["held_microusd"],0)
        self.assertEqual(self.chat("verify").status_code,200)
        self.post.assert_called_once()

    def test_authorization_and_cleanup_failure(self):
        self.cap(100000)
        with self.assertLogs(level="ERROR"),patch("gateway.db",side_effect=[
                gateway.db(),OSError("check"),OSError("cleanup")]):
            self.assertEqual(self.chat("verify").status_code,409)
        self.assertEqual(self.chat("verify").status_code,409)
        self.post.assert_not_called()
        self.assertGreater(self.view()["held_microusd"],0)

    def test_backup_cancel_after_sent(self):
        self.cap(100000)
        self.post.return_value=gateway.httpx.Response(502)
        with patch("spending.permits_dispatch",side_effect=[True,False]):
            response=self.chat("prior")
        self.assertEqual(response.status_code,409)
        self.assertIn("待核账",response.text)
        self.assertNotIn("使用原编号重试",response.text)
        self.post.assert_called_once()
