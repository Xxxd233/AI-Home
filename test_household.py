import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidTag

import household
import rooms
import snapshots
import store
import test_core


class Household(unittest.TestCase):
    setUp=test_core.TestCore.setUp
    key="14"*32

    def capture(self):
        return household.capture(household.root(),self.key)

    def test_consistent_during_write(self):
        if not os.getenv("DATABASE_URL"):
            with store.db() as q:
                q("PRAGMA journal_mode=WAL")
        residents=[self.f,self.d]
        before=rooms.publish("@hall",residents,"@owner","一起看电影")
        original=household.blocks
        def overlap(q,counts):
            iterator=original(q,counts)
            yield next(iterator)
            rooms.publish("@hall",residents,self.f,"电影结束了")
            yield from iterator
        with patch("household.blocks",overlap):
            first=self.capture()
        second=self.capture()
        self.assertGreater(second["written"],0)
        self.assertLess(second["written"],second["blocks"])
        self.assertEqual(self.capture()["written"],0)
        for n,result in enumerate((first,second),1):
            path=household.root()/f"{n}.sqlite"
            household.recover(household.root()/result["name"],self.key,path)
            with store.db(sqlite_path=path) as q:
                events=[{x["event_id"] for x in q("SELECT event_id FROM shared_scene WHERE resident=?",r)}
                        for r in residents]
                self.assertEqual(events[0],events[1])
                self.assertIn(before["event_id"],events[0])
                self.assertEqual(len(events[0]),n)
                self.assertEqual(q("PRAGMA integrity_check")[0]["integrity_check"],"ok")

    def test_pull_verify_repair(self):
        rooms.publish("@hall",[self.f,self.d],self.f,"秘密台词")
        result=self.capture()
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            self.assertGreater(household.pull(self.c,folder,self.key),0)
            self.assertEqual(household.pull(self.c,folder,self.key),0)
            source=folder/result["name"]
            report=household.recover(source,self.key)
            self.assertEqual(report["counts"],result["counts"])
            target=folder/"new.sqlite"
            with self.assertRaises(InvalidTag):
                household.recover(source,"15"*32,target)
            for p in folder.iterdir():
                self.assertNotIn("秘密台词".encode(),p.read_bytes())
            part=next(folder.glob("*.part"))
            part.unlink()
            with self.assertRaises(FileNotFoundError):
                household.recover(source,self.key,target)
            self.assertFalse(target.exists())
            self.assertEqual(household.pull(self.c,folder,self.key),1)
            part.write_bytes(b"damage")
            with self.assertRaises((InvalidTag,ValueError)):
                household.recover(source,self.key,target)
            self.assertFalse(target.exists())
            self.assertEqual(household.pull(self.c,folder,self.key),1)
            target.write_bytes(b"preserve")
            with self.assertRaises(ValueError):
                household.recover(source,self.key,target)
            self.assertEqual(target.read_bytes(),b"preserve")
            self.c.headers.clear()
            for route in ("status","backups","backups/"+part.name):
                self.assertEqual(self.c.get("/household/"+route).status_code,401)

    def test_receipts_and_interrupted_publish(self):
        with store.db() as q:
            q("INSERT INTO room_request VALUES(?,?,?,NULL)",self.f,self.d,"{}")
            q("INSERT INTO attempt(resident,request_id,status) VALUES(?,?,?)",self.f,"test","pending")
        first=self.capture()
        with patch("snapshots.atomic_write",side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.capture()
        self.assertEqual(household.versions(household.root()),[first["name"]])
        report=household.recover(household.root()/first["name"],self.key)
        self.assertGreaterEqual(report["pending_calls"],1)
        self.assertGreaterEqual(report["pending_rooms"],1)

    def test_schedule(self):
        with patch.dict(os.environ,HOME_TIMEZONE="UTC",HOME_ARCHIVE_KEY=self.key,HOME_FAMILY_BACKUP="1"), \
             patch("store.now",return_value=1893466800000),patch("snapshots.capture"):
            snapshots.daily()
            snapshots.daily()
            status=self.c.get("/household/status").json()
            self.assertTrue(status["enabled"])
            self.assertIsNone(status["error"])
            self.assertEqual(self.c.get("/household/backups").json(),[status["latest"]])

    def test_restored_reminders_and_room_receipt(self):
        import promises
        now=store.now()
        with store.db() as q:
            for key in ("done","waiting"):
                plan=promises.Plan(id=key,body="测试",due=now+60000)
                promises.schedule(q,self.f,plan,now,{},None)
            promises.transition(q,self.f,"waiting","cancel",now)
            promises.dispatch(q,now+60000)
            promises.transition(q,self.f,"done","ack",now+60001)
            q("INSERT INTO room_request VALUES(?,?,?,?)",self.d,self.f,"{}","completed")
        result=self.capture()
        target=household.root()/"check.sqlite"
        household.recover(household.root()/result["name"],self.key,target)
        with store.db(sqlite_path=target) as q:
            promises.dispatch(q,now+120000)
            self.assertEqual([row["state"] for row in q(
                "SELECT state FROM promise WHERE resident=? ORDER BY id",self.f)],["read","cancelled"])
            self.assertEqual(q("SELECT result FROM room_request WHERE initiator=? AND request_id=?",
                               self.d,self.f)[0]["result"],"completed")

    def test_previous_manifest_survives_missing_new_block(self):
        result=self.capture()
        rooms.publish("@hall",[self.f,self.d],self.f,"第二天")
        latest=self.capture()
        def parts(item):
            name=item["name"]
            return set(household.manifest(self.key,name,(household.root()/name).read_bytes())["parts"])
        missing=next(iter(parts(latest)-parts(result)))
        (household.root()/missing).unlink()
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            with self.assertRaises(ValueError):
                household.pull(self.c,folder,self.key)
            self.assertFalse((folder/latest["name"]).exists())
            self.assertEqual(household.recover(folder/result["name"],self.key)["counts"],result["counts"])

    def test_scheduled_authenticates_existing_block_and_repairs(self):
        from datetime import datetime, timezone
        old=self.capture()
        folder=household.root()
        path=folder/old["name"]
        meta=household.manifest(self.key,path.name,path.read_bytes())
        part=folder/meta["parts"][0]
        part.write_bytes(part.read_bytes()[:14])
        stamp=meta["created"]+1
        with patch("store.now",return_value=stamp):
            household.scheduled(datetime.fromtimestamp(meta["created"]/1000,timezone.utc).date(),
                                timezone.utc,self.key)
        self.assertIsNone(household.ERROR)
        self.assertEqual(household.recover(path,self.key)["counts"],old["counts"])

    def test_changed_data_preserves_warning_for_unrecoverable_history(self):
        from datetime import datetime, timezone
        self.enterContext(patch.object(household,"ERROR",None))
        stamp=1893466800000
        day=datetime.fromtimestamp(stamp/1000,timezone.utc).date()
        with patch("store.now",return_value=stamp):
            old=self.capture()
        folder=household.root()
        path=folder/old["name"]
        meta=household.manifest(self.key,path.name,path.read_bytes())
        # Locate the block containing this resident, even in shared PG tests.
        for part in meta["parts"]:
            raw=household.read_block(self.key,part,(folder/part).read_bytes())
            if self.f.encode() in raw and b'"resident"' in raw:
                (folder/part).write_bytes(b"truncated")
                break
        else:
            self.fail("missing resident")
        with store.db() as q:
            q("UPDATE resident SET persona=? WHERE id=?","新版本",self.f)
        with patch("store.now",return_value=stamp+1):
            for _ in range(2):
                household.scheduled(day,timezone.utc,self.key)
                self.assertIn(path.name,household.ERROR)
        names=household.versions(folder)
        self.assertEqual(len(names),2)
        household.recover(folder/names[0],self.key)
