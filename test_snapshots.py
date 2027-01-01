import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx
from cryptography.exceptions import InvalidTag

import archive
import gateway
import snapshots
import store
import sync_backup
import test_core


class Versions(unittest.TestCase):
    setUp=test_core.TestCore.setUp
    chat=test_core.TestCore.chat
    key="35"*32

    def test_offline(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("收到")):
            self.chat("a","我最喜欢喝红茶")
            snapshots.capture(self.f,"20300101",self.key)
            self.chat("b","我最喜欢喝绿茶")
            snapshots.capture(self.f,"20300102",self.key)
            snapshots.capture(self.f,"20300102",self.key)
        files=snapshots.versions(self.f)
        self.assertEqual(len(files),2)
        self.assertNotIn("红茶".encode(),files[0].read_bytes())
        with self.assertRaises(InvalidTag):
            snapshots.unlock(files[0].read_bytes(),"42"*32)
        url="/residents/"+self.d+"/snapshots/"+files[0].name
        self.assertEqual(self.c.get(url).status_code,404)
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            self.assertEqual(sync_backup.sync(self.c,self.f,folder),2)
            self.assertEqual(sync_backup.sync(self.c,self.f,folder),0)
            local=folder/("resident-"+self.f)/files[0].name
            local.write_bytes(b"broken")
            self.assertEqual(sync_backup.sync(self.c,self.f,folder),1)
            self.assertEqual(local.read_bytes(),files[0].read_bytes())
            self.assertEqual(next(local.parent.glob("*.damaged")).read_bytes(),b"broken")
            for n,file in enumerate(files):
                raw=snapshots.unlock((local.parent/file.name).read_bytes(),self.key)
                target=folder/f"version{n}.sqlite"
                self.assertEqual(archive.restore(io.BytesIO(raw),target)["turn"],2-n)
            files[0].write_bytes(b"bad")
            local.unlink()
            with self.assertRaises(httpx.HTTPStatusError):
                sync_backup.sync(self.c,self.f,folder)
            self.assertFalse(local.exists())

    def test_retention(self):
        with patch("archive.export",return_value=b"fixture"):
            for i in range(1,32):
                snapshots.capture(self.f,f"203001{i:02}",self.key)
        self.assertEqual(len(snapshots.versions(self.f)),30)
        self.assertTrue(snapshots.versions(self.f)[-1].name.startswith("20300102"))
        self.c.headers.clear()
        self.assertEqual(self.c.get(self.path+"/snapshots").status_code,401)

    def test_schedule(self):
        with patch.dict(os.environ,HOME_ARCHIVE_KEY=self.key,HOME_TIMEZONE="UTC"), \
             patch("store.now",return_value=3600000) as clock, \
             patch("snapshots.capture") as capture:
            snapshots.daily()
            capture.assert_not_called()
            clock.return_value=3*3600000
            snapshots.daily()
            capture.assert_any_call(self.f,"19700101",self.key)

    def test_invalid_connection(self):
        for url in ("http://remote.invalid","https://user@host","file:///foo"):
            with self.assertRaises(ValueError):
                sync_backup.validate(url)
        sync_backup.validate("http://127.0.0.1:18081")
        data=json.loads(os.environ["PROVIDERS"])
        data[0]["key_env"]="HOME_ARCHIVE_KEY"
        with patch.dict(os.environ,PROVIDERS=json.dumps(data)):
            with self.assertRaises(RuntimeError):
                gateway.providers()

    def test_damaged_newest_does_not_block_history(self):
        for day in ("20300101","20300102"):
            snapshots.capture(self.f,day,self.key)
        newest,old=snapshots.versions(self.f)
        newest.write_bytes(b"broken")
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(httpx.HTTPStatusError):
                sync_backup.sync(self.c,self.f,temp)
            self.assertEqual((Path(temp)/("resident-"+self.f)/old.name).read_bytes(),old.read_bytes())

    def test_capacity_warning_and_recovery(self):
        real_capture=snapshots.capture
        def capture(r,day,key):
            if r==self.f:
                real_capture(r,day,key)
        with patch.dict(os.environ,HOME_ARCHIVE_KEY=self.key,HOME_TIMEZONE="UTC"), \
             patch("store.now",return_value=4*3600000),patch("snapshots.capture",side_effect=capture):
            with patch.object(archive,"LIMIT",1), self.assertLogs("snapshots",level="ERROR"):
                self.assertEqual(self.c.get(self.path+"/archive").status_code,413)
                snapshots.daily()
            self.assertEqual(self.c.get(self.path+"/backup-status").json()["error"],"容量超限")
            snapshots.daily()
            self.assertIsNone(self.c.get(self.path+"/backup-status").json()["error"])

    def test_rotation_and_corrupt_duplicate(self):
        for n in range(1,31):
            snapshots.capture(self.f,f"203001{n:02}",self.key)
        old=snapshots.versions(self.f)[0]
        bad=old.with_name("20300130-"+"f"*64+".aih")
        bad.write_bytes(b"truncated")
        for _ in range(3):
            snapshots.capture(self.f,"20300130",self.key)
        self.assertEqual(len(snapshots.versions(self.f)),30)
        self.assertFalse(bad.exists())
        for _ in range(2):
            snapshots.capture(self.f,"20300130","41"*32)
        self.assertEqual(len(snapshots.versions(self.f)),31)
        self.assertTrue(old.exists())
        self.assertEqual(len({p.name[:8] for p in snapshots.versions(self.f)}),30)

    def test_repeated_quarantine_retains_both(self):
        snapshots.capture(self.f,"20300101",self.key)
        old=snapshots.versions(self.f)[0]
        existing=old.with_suffix(".damaged")
        existing.write_bytes(b"first")
        for body in (b"second",b"third"):
            old.write_bytes(body)
            snapshots.capture(self.f,"20300101",self.key)
        self.assertCountEqual([p.read_bytes() for p in old.parent.glob("*.damaged")],
                              [b"first",b"second",b"third"])
        self.assertEqual(len(snapshots.versions(self.f)),1)
