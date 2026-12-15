"""No real database, key, provider or resident is required."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from simulate import simulate


class Simulation(unittest.TestCase):
    def test_disposable_and_reproducible(self):
        with tempfile.TemporaryDirectory() as root:
            sentinel=Path(root)/"do-not-open.sqlite"
            sentinel.write_bytes(b"unchanged")
            with patch.dict(os.environ,HOME_DB=str(sentinel),DATABASE_URL="invalid",
                            HOME_TIMEZONE="invalid",AUTO_MEMORY="0",PROVIDERS="invalid",
                            INITIATIVE_KEY="no",INITIATIVE_PROVIDERS="invalid"):
                first=simulate(7)
                self.assertEqual(first,simulate(7))
                self.assertEqual(os.environ["DATABASE_URL"],"invalid")
            self.assertEqual(sentinel.read_bytes(),b"unchanged")
            self.assertEqual(list(Path(root).iterdir()),[sentinel])
        self.assertEqual(len(first["通过"]),34)
        self.assertEqual(len(first["串门实录"]),2)
        self.assertEqual(first["摘要更新次数"],4)

    def test_year(self):
        report=simulate(365)
        self.assertEqual(report["模拟天数"],365)
        self.assertGreater(report["梦境数量"],0)
        self.assertEqual(report["摘要更新次数"],4)
        self.assertEqual([row[0] for row in report["关系阶段记录"]],[1,2,4])

    def test_bounds(self):
        for value in (0,6,366,9.5,"30"):
            with self.assertRaises(ValueError):
                simulate(value)
