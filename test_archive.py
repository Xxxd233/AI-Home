import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import archive
import store
import test_core


class Archive(unittest.TestCase):
    setUp=test_core.TestCore.setUp
    chat=test_core.TestCore.chat

    def test_owner(self):
        self.c.headers.pop("Authorization")
        self.assertEqual(self.c.get("/backup/").status_code,200)
        self.assertEqual(self.c.get(self.path+"/archive").status_code,401)

    def test_round_trip(self):
        with patch("gateway.httpx.post",return_value=test_core.ok("收到 🐾")):
            self.chat("a","我最喜欢喝绿茶")
            self.chat("b","我现在最喜欢喝红茶")
            self.c.post("/residents/"+self.d+"/chat",json=dict(request_id="a",text="另一位的秘密"))
        self.c.post(self.path+"/promises",json=dict(id="p",body="看书",due=store.now()+600000))
        response=self.c.get(self.path+"/archive")
        self.assertEqual(response.status_code,200)
        self.assertIn("no-store",response.headers["cache-control"])
        buf=io.BytesIO(response.content)
        with ZipFile(buf) as z:
            txt=z.read("memory.txt").decode("utf-8-sig")
            self.assertIn("收到 🐾",txt)
            self.assertIn("绿茶",txt)
            self.assertIn("红茶",txt)
            self.assertIn("看书",txt)
            self.assertNotIn("另一位的秘密",z.read("restore.jsonl").decode())
            self.assertNotIn("a"*40,z.read("restore.jsonl").decode())
            records=[json.loads(line) for line in z.read("restore.jsonl").splitlines()]
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/"新档案.sqlite"
            counts=archive.restore(buf,target)
            self.assertEqual(counts["memory"],2)
            self.assertEqual(counts["promise"],1)
            with store.db(sqlite_path=target) as q:
                for table,order in archive.TABLES.items():
                    self.assertEqual(q(f"SELECT * FROM {table} ORDER BY {order}"),
                                     [row for t,row in records if t==table])
            with self.assertRaises(FileExistsError):
                archive.restore(buf,target)
            self.assertTrue(target.exists())

    def test_corrupt(self):
        original=io.BytesIO(archive.export(self.f))
        bad=io.BytesIO()
        with ZipFile(original) as src, ZipFile(bad,"w") as dst:
            for name in src.namelist():
                dst.writestr(name,b"broken" if name=="restore.jsonl" else src.read(name))
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/"new.sqlite"
            with self.assertRaises(ValueError):
                archive.restore(bad,target)
            self.assertFalse(target.exists())

    def test_tied_ledger_pages(self):
        expected=[(str(i),i) for i in range(1,1001)]
        with store.db() as q:
            q("""INSERT INTO attempt(resident,request_id,status,created,charge_microusd)
              VALUES """+','.join(["(?,?,'ok',123,?)"]*1000),
              *(value for key,n in expected for value in (self.f,key,n)))
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/"restored.sqlite"
            archive.restore(io.BytesIO(archive.export(self.f)),target)
            with store.db(sqlite_path=target) as q:
                rows=q("SELECT request_id,charge_microusd FROM attempt")
                self.assertCountEqual(expected,[(a["request_id"],a["charge_microusd"]) for a in rows])
