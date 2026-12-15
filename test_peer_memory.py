"""Opt-in directed memory. All speakers, time, model calls and stores are disposable."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import app
import archive
import household
import life
import peer_memory
import rooms
import social
import store
import test_core
import test_social
import test_spending

DAY = peer_memory.DAY


class Peers(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("app.visit_loop", test_social.idle))
        self.enterContext(patch.dict(os.environ, AUTO_MEMORY="1"))
        test_spending.Spending.setUp(self)
        self.enterContext(patch("store.now", side_effect=lambda: self.stamp))
        self.a = self.path+"/peers/"+self.d
        self.b = "/residents/"+self.d+"/peers/"+self.f
        self.room = "/rooms/"+self.f+"/initiate"
        for who in (self.f, self.d):
            self.assertEqual(self.c.post(f"/rooms/{who}/move/hall").status_code, 200)

    def configure(self, who, **data):
        response = self.c.patch(f"/residents/{who}/life", json=data)
        self.assertEqual(response.status_code, 200, response.text)

    def enable(self):
        self.configure(self.f, peer_memory=True, interests=["绘画"])
        self.configure(self.d, peer_memory=True, interests=["阅读"])

    def talk(self, first="来画画吧！", last="好啊", key=None):
        self.post.side_effect = [test_core.ok(first), test_core.ok(last)]
        response = self.c.post(self.room, params={"request_id":key} if key else {})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["messages"][-1]["event_id"]

    def state(self, path):
        response = self.c.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def mark(self, path, reply_id, key, kind, status=200, **values):
        result = self.c.post(path+"/events", json=dict(
            reply_id=reply_id, id=key, kind=kind, **values))
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    def test_opt_in_is_directional_no_backfill(self):
        self.talk()
        self.assertEqual(self.state(self.a+"/history"), [])
        self.configure(self.f, peer_memory=True)
        self.talk()
        self.assertEqual(self.state(self.a)["familiarity"], 1)
        self.assertEqual(self.state(self.b)["ordinal"], 0)
        with patch.dict(os.environ, AUTO_MEMORY="0"):
            reply = self.talk("来看看夜景", "好")
            self.mark(self.a, reply, "e", "kept", 409)
            self.assertFalse(self.state(self.a)["enabled"])
        self.configure(self.f, peer_memory=False)
        self.talk("我想听音乐", "听哪首")
        self.assertEqual(self.state(self.a)["ordinal"], 1)
        self.assertEqual(self.state(self.b+"/history"), [])
        self.assertEqual(self.c.patch(self.path+"/life", json={"peer_memory":1}).status_code, 422)
        for peer in ("@owner", self.f, "unknown"):
            self.assertEqual(self.c.get(self.path+"/peers/"+peer).status_code, 404)
        self.assertEqual(self.c.get(self.a, headers={"Authorization":""}).status_code, 401)

    def test_views_diverge_without_trust_or_private_context(self):
        self.enable()
        for i in range(5):
            self.talk("我画了一片云，编号"+str(i), "我看到了")
            self.stamp += DAY
        a, b = self.state(self.a), self.state(self.b)
        self.assertEqual((a["stage"], a["familiarity"], a["rapport"], a["version"]),
                         ("聊得来", 5, 5, 2))
        self.assertEqual((b["stage"], b["familiarity"], b["rapport"], b["version"]),
                         ("熟悉", 5, 0, 1))
        self.assertEqual(a["trust"], 0)
        self.assertEqual(b["trust"], 0)
        self.assertTrue(a["impression"].startswith("我先"))
        self.assertIn("我接了话", b["impression"])
        self.assertNotIn("感兴趣", b["impression"])
        self.assertEqual(self.state(self.path+"/relationship")["familiarity"], 0)
        self.assertNotIn("聊得来", str(self.post.call_args_list))
        self.assertNotIn("我接了话", str(self.post.call_args_list))
        self.assertEqual(self.post.call_count, 10)
        self.stamp += 90*DAY
        self.assertEqual(self.state(self.a)["stage"], a["stage"])
        self.assertEqual(self.state(self.a)["inactive_days"], 91)
        rows = self.state(self.a+"/history?before=4")
        self.assertEqual([x["ordinal"] for x in rows], [3, 2, 1])
        self.assertEqual(rows[0]["changes"]["delta"], {"familiarity":1,"rapport":1,"trust":0})
        self.assertTrue(rows[0]["changes"]["summary_changed"])

    def test_daily_limit_dedup_echo_and_clock(self):
        self.enable()
        reply = self.talk(key="once")
        self.assertEqual(self.talk(key="once"), reply)
        self.assertEqual(self.post.call_count, 2)
        self.talk("换个画笔", "多大号")
        self.assertEqual(self.state(self.a+"/history")[0]["detail"]["reason"], "daily_limit")
        self.stamp += DAY
        repeat = self.talk("好 啊。", "来画画吧")
        self.assertEqual(self.state(self.a+"/history")[0]["detail"]["reason"], "repeat")
        self.mark(self.a, repeat, "e", "kept", 422)
        self.talk("你好", "你好！")
        self.assertEqual(self.state(self.a)["familiarity"], 1)
        self.stamp -= 2*DAY
        self.talk("我画了棵树", "挺漂亮的")
        self.assertEqual(self.state(self.a+"/history")[0]["detail"]["reason"], "clock_rollback")
        self.assertEqual(self.state(self.a)["rapport"], 1)
        self.stamp += 9*DAY
        self.talk()
        self.assertEqual(self.state(self.a)["familiarity"], 2)

    def test_no_credit_for_bystanders_owner_skip_or_interruption(self):
        self.enable()
        self.c.post("/residents", json={"id":"z","persona":"旁听者"})
        self.configure("z", peer_memory=True)
        self.c.post("/rooms/z/move/hall")
        self.c.post("/rooms/@owner/move/hall")
        self.assertEqual(self.c.post("/rooms/say", json={"text":"早","replies":2}).status_code, 200)
        self.talk("画一只鸟", "SKIP")
        self.assertEqual(self.state(self.a)["ordinal"], 0)
        self.talk()
        self.assertEqual(self.state(self.a)["ordinal"], 1)
        self.assertEqual(self.state("/residents/z/peers/"+self.f)["ordinal"], 0)
        self.assertEqual(self.state(self.path+"/peers/z")["ordinal"], 0)
        self.assertTrue(self.state("/residents/z/scenes"))

        def stop(*args, **kwargs):
            if self.post.call_count == 2:
                rooms.stop_peer(self.f)
            return test_core.ok("中途停下")
        self.post.reset_mock()
        self.post.side_effect = stop
        result = self.c.post(self.room).json()
        self.assertEqual((result["status"], len(result["messages"])), ("interrupted", 1))
        self.assertEqual(self.state(self.a)["ordinal"], 1)
        self.assertEqual(self.state(self.b)["ordinal"], 1)

    def test_event_scoping_idempotency_and_repair(self):
        self.enable()
        early = self.talk("你好吗", "很好")
        dispute = self.talk("一起去散步吗", "我忘记了")
        a = self.mark(self.a, dispute, "fail", "broken", importance=2, confidence=.75)
        self.assertEqual((a["trust"], a["open"]), (-1.5, ["fail"]))
        self.assertEqual(self.mark(self.a, dispute, "fail", "broken", importance=2, confidence=.75), a)
        self.mark(self.a, dispute, "repeat", "broken", 409)
        self.mark(self.a, early, "fail", "kept", 409)
        self.mark(self.a, early, "x", "repair", 422, resolves="fail")
        self.mark(self.a, "0"*32, "x", "kept", 422)
        self.mark(self.a, early, "x", "kept", 422, trust=10)
        self.assertEqual(self.state(self.b)["trust"], 0)
        self.assertEqual(self.state(self.b)["open"], [])
        self.mark(self.b, dispute, "other", "disagree")
        later = self.talk("说开就好", "下次我会提前说")
        self.mark(self.b, later, "x", "repair", 422, resolves="fail")
        self.mark(self.a, later, "repair", "repair", 422)
        self.mark(self.a, later, "agree", "kept", 422, resolves="fail")
        fixed = self.mark(self.a, later, "fix", "repair", resolves="fail")
        self.assertEqual((fixed["trust"], fixed["open"]), (-1.5, []))
        self.assertEqual(self.state(self.b)["open"], ["other"])
        self.assertEqual(self.state(self.a+"/history")[0]["changes"]["resolved"], ["fail"])
        self.assertNotIn("下次我会提前说", str(self.state(self.a+"/history")))
        self.assertNotIn("fail", str(self.post.call_args_list))
        self.assertEqual(self.state(self.path+"/relationship")["open"], [])

    def test_one_bad_day_does_not_erase_rapport(self):
        self.enable()
        for i in range(5):
            self.talk("来画画"+str(i))
            self.stamp += DAY
        first = self.talk("书还没还")
        second = self.talk("忘了取画笔")
        self.assertEqual(self.mark(self.a, first, "one", "broken")["stage"], "聊得来")
        self.stamp += DAY
        # Marking the same day's second incident later is still one day.
        self.assertEqual(self.mark(self.a, second, "two", "broken")["stage"], "聊得来")
        self.mark(self.a, self.talk("今天想法不同"), "three", "disagree")
        self.assertEqual(self.state(self.a)["stage"], "聊得来")
        last = self.mark(self.a, self.talk("又忘了带书"), "four", "broken")
        self.assertEqual((last["stage"], last["trust"]), ("熟悉", -3))
        self.assertEqual(self.state(self.b)["trust"], 0)
        repaired = self.mark(self.a, self.talk("借书的事说开了"), "five", "repair", resolves="four")
        self.assertEqual((repaired["stage"], repaired["trust"]), ("熟悉", -3))
        self.assertNotIn("four", repaired["broken_days"])

    def test_trust_caps_and_rapport_daily(self):
        self.enable()
        for i in range(2):
            self.mark(self.a, self.talk("约定"+str(i)), "kept"+str(i), "kept", importance=3)
        self.assertEqual(self.state(self.a)["trust"], 4)
        self.mark(self.a, self.talk("一起去读书"), "work", "cooperate")
        self.mark(self.a, self.talk("一起做饭"), "work2", "cooperate")
        self.assertEqual(self.state(self.a)["rapport"], 1)
        self.stamp += DAY
        self.mark(self.a, self.talk("明天再来"), "b", "broken")
        self.assertEqual(self.state(self.a)["trust"], 3)

    def test_space_is_local_temporary_and_not_a_penalty(self):
        self.enable()
        self.talk("来画画吧", "我想先静一静。")
        self.assertFalse(self.state(self.a)["wants_space"])
        self.assertTrue(self.state(self.b)["wants_space"])
        for path in (self.a, self.b):
            state = self.state(path)
            self.assertEqual((state["familiarity"], state["trust"], state["open"]), (0, 0, []))
        for who, peer in ((self.f,self.d),(self.d,self.f)):
            self.configure(who, enabled=True, visit_peers=[peer])
        with store.db() as q:
            self.assertIsNone(social.ready_pair(q, self.f, self.d, self.stamp))
            self.assertIsNone(social.ready_pair(q, self.d, self.f, self.stamp))
            with patch.dict(os.environ, AUTO_MEMORY="0"):
                self.assertIsNotNone(social.ready_pair(q, self.f, self.d, self.stamp))
        self.stamp += 2*DAY
        self.assertFalse(self.state(self.b)["wants_space"])
        self.talk("大家都想休息", "他说我累了。")
        self.assertFalse(self.state(self.b)["wants_space"])
        self.assertEqual(self.state(self.b)["familiarity"], 1)

    def test_single_export_keeps_only_own_impressions_and_family_restores_both(self):
        self.enable()
        reply = self.talk()
        self.mark(self.b, reply, "private_note_123", "disagree")
        key = "ab"*32
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = archive.export(self.f)
            with ZipFile(io.BytesIO(data)) as z:
                self.assertEqual(json.loads(z.read("manifest.json"))["version"], 9)
                for name in ("memory.txt", "restore.jsonl"):
                    text = z.read(name).decode("utf-8-sig")
                    self.assertIn("我先开了口", text)
                    self.assertNotIn("private_note_123", text)
                    self.assertNotIn("我接了话", text)
            single = root/"one.sqlite"
            counts = archive.restore(io.BytesIO(data), single)
            self.assertEqual((counts["resident"], counts["peer_log"]), (1, 1))
            with store.db(sqlite_path=single) as q:
                app.check_peer(q, self.f, self.d)
                self.assertEqual(peer_memory.view(q, self.f, self.d, self.stamp), self.state(self.a))
                self.assertFalse(q("SELECT 1 FROM resident WHERE id=?", self.d))
            result = household.capture(root, key)
            family = root/"both.sqlite"
            report = household.recover(root/result["name"], key, family)
            self.assertEqual(report["counts"]["peer_log"], 3)
            with store.db(sqlite_path=family) as q:
                for path, who, peer in ((self.a,self.f,self.d),(self.b,self.d,self.f)):
                    self.assertEqual(peer_memory.view(q, who, peer, self.stamp), self.state(path))
                    self.assertEqual(peer_memory.history(q, who, peer, None), self.state(path+"/history"))

    def test_previous_archives_upgrade_empty_without_replaying_old_scenes(self):
        self.talk()
        key = "12"*32
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(archive, "TABLES", archive.V8_TABLES):
                original = archive.export(self.f)
            old = io.BytesIO()
            with ZipFile(io.BytesIO(original)) as z, ZipFile(old, "w") as out:
                meta = json.loads(z.read("manifest.json"))
                meta["version"] = 8
                out.writestr("manifest.json", archive.encode(meta))
                for name in ("memory.txt", "restore.jsonl"):
                    out.writestr(name, z.read(name))
            counts = archive.restore(old, root/"v8.sqlite")
            self.assertEqual((counts["shared_scene"], counts["peer_log"]), (2, 0))

            # Build a real previous-format encrypted manifest, without a peer table.
            counts = dict.fromkeys(household.V2_TABLES, 0)
            parts = []
            with patch.object(household, "TABLES", household.V2_TABLES), store.db() as q:
                for block in household.blocks(q, counts):
                    name = household.identifier(key, block)+".part"
                    (root/name).write_bytes(household.seal(key, name, block))
                    parts.append(name)
            meta = dict(version=2, created=self.stamp, counts=counts, parts=parts)
            data = household.seal(key, "household-v1", archive.encode(meta))
            source = root/f"{self.stamp}-{archive.digest(data)}.home"
            source.write_bytes(data)
            household.recover(source, key, root/"v2.sqlite")
            with store.db(sqlite_path=root/"v2.sqlite") as q:
                self.assertEqual(len(q("SELECT * FROM shared_scene")), 4)
                self.assertEqual(q("SELECT * FROM peer_log"), [])

    def test_rollback_after_first_direction_does_not_publish_partial_reply(self):
        self.enable()
        save = peer_memory.save
        def fail_on_second(q, r, *args, **kwargs):
            if r == self.d:
                raise RuntimeError("mock disk error")
            return save(q, r, *args, **kwargs)
        with patch("peer_memory.save", side_effect=fail_on_second), self.assertRaises(RuntimeError):
            self.talk()
        for who, path in ((self.f,self.a), (self.d,self.b)):
            self.assertEqual(self.state(path)["ordinal"], 0)
            self.assertEqual([x["speaker"] for x in rooms.memories(who)], [self.f])
        self.talk()
        self.assertEqual(self.state(self.a)["ordinal"], 1)

    def test_local_template_tagged_and_not_eligible_for_trust(self):
        self.enable()
        for who in (self.f, self.d):
            self.c.post(f"/rooms/{who}/move/home")
        self.configure(self.f, enabled=True, visit_peers=[self.d], explore=False)
        self.configure(self.d, enabled=True, visit_peers=[self.f], daily_minutes=0)
        for _ in range(6):
            self.stamp += 5*life.MINUTE
            app.life_tick()
        item = rooms.outing
        self.assertIsNotNone(item)
        self.stamp += 5000
        with patch("rooms.monotonic", return_value=item.answer_at+1):
            social.process(item, app.lock, app.now)
        entry = self.state(self.a+"/history")[0]
        self.assertEqual(entry["detail"]["origin"], "local")
        self.mark(self.a, entry["reply_id"], "no", "broken", 422)
        self.assertEqual(self.state(self.b)["trust"], 0)
        self.post.assert_not_called()

    def test_pause_punctuation_cannot_repair_or_strengthen(self):
        self.enable()
        self.mark(self.a,self.talk(),"conflict","disagree")
        self.stamp+=DAY
        for end in (".","。","……","!","！？","~","，"):
            reply=self.talk("再画画吧","我想先静一静"+end)
            self.assertEqual(self.state(self.a+"/history")[0]["detail"]["reason"],"pause")
            self.mark(self.a,reply,"fix","repair",422,resolves="conflict")
            self.assertTrue(self.state(self.b)["wants_space"])
            self.assertEqual(self.state(self.a)["familiarity"],1)
        self.assertFalse(peer_memory.pause("他说“我想先静一静。”"))
        self.assertTrue(peer_memory.pause("我有点累了."))
