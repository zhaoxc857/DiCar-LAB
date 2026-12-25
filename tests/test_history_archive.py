from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "CAR_LAB"))

from core.history_store import HistoryStore
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
from ui.experiment_history import ExperimentHistoryPage


class ArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = HistoryStore(self.root / "experiments.db")
        self.archive = self.root / "history.zip"
        self.samples = [{"t": i / 50, "target": 100, "actual": i % 90, "output": 0.1} for i in range(3000)]
        self.exp_id = self.store.add("speed_step", "阶跃", "测试车", notes="第一次",
                                     parameters={"kp": 1.2}, metrics={"rise": 0.5}, samples=self.samples)

    def test_compression_and_old_text_samples_coexist(self):
        with closing(sqlite3.connect(self.store.path)) as db, db:
            size = db.execute("SELECT length(samples_json) FROM experiments").fetchone()[0]
            self.assertLess(size, len(json.dumps(self.samples)) // 3)
            self.assertEqual(self.samples, self.store.get(self.exp_id)["samples"])
            db.execute("UPDATE experiments SET samples_json = ?", ('[{"t":0,"actual":5}]',))
        self.assertEqual([{"t": 0, "actual": 5}], self.store.get(self.exp_id)["samples"])

    def test_round_trip_is_idempotent_preserves_time_and_never_replaces(self):
        other = HistoryStore(self.root / "other.db")
        other.add("existing", "保留")
        self.store.add("speed_sweep", "扫参", parameters={"kp": [0.5, 1]}, metrics={"best": {"score": 0}})
        self.assertEqual(2, self.store.export_archive(self.archive))
        with self.assertRaises(FileExistsError):
            self.store.export_archive(self.archive)
        self.assertEqual(2, other.import_archive(self.archive))
        self.assertEqual(0, other.import_archive(self.archive))
        self.assertEqual(3, len(other.list()))
        self.assertEqual("保留", other.get(1)["name"])
        src, dst = self.store.get(self.exp_id), other.get(2)
        for key in ("created_at", "vehicle", "name", "kind", "notes", "parameters", "metrics", "samples"):
            self.assertEqual(src[key], dst[key])
        self.assertEqual({"kp": [0.5, 1]}, other.get(3)["parameters"])

    def test_bad_legacy_field_does_not_hide_other_fields_or_export_corrupt_data(self):
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("UPDATE experiments SET samples_json = ?", ("{bad",))
        record = self.store.get(self.exp_id)
        self.assertEqual({"kp": 1.2}, record["parameters"])
        self.assertEqual([], record["samples"])
        with self.assertRaises(ValueError):
            self.store.export_archive(self.archive)
        self.assertFalse(self.archive.exists())

    def test_invalid_second_record_rolls_back_first_and_rejects_extra_members(self):
        before = self.store.list()
        row = dict(created_at=5000, kind="speed_step", name="import", vehicle="x", notes="",
                   samples=[{"t": 0}], parameters={}, metrics={})
        for issue in ({"samples": [{"t": "bad"}]}, {"created_at": 1e100}, {"name": []}, {"metrics": []}):
            with ZipFile(self.archive, "w") as z:
                z.writestr("experiments-v1.jsonl", json.dumps(row) + "\n" + json.dumps(row | issue))
            with self.assertRaises(ValueError):
                self.store.import_archive(self.archive)
            self.assertEqual(before, self.store.list())
        with ZipFile(self.archive, "w") as z:
            z.writestr("../side-effect.txt", "x")
            z.writestr("experiments-v1.jsonl", json.dumps(row))
        with self.assertRaises(ValueError):
            self.store.import_archive(self.archive)
        self.assertEqual(before, self.store.list())

    def test_selection_exports_only_requested_experiments(self):
        chosen = self.store.add("test", "selected")
        self.assertEqual(1, self.store.export_archive(self.archive, [chosen]))
        with ZipFile(self.archive) as z:
            row = json.loads(z.read("experiments-v1.jsonl"))
        self.assertEqual("selected", row["name"])
        self.assertNotIn("id", row)

    def test_page_exports_selected_row_and_refreshes_imported_data(self):
        with patch("ui.experiment_history.HistoryStore", return_value=self.store):
            page = ExperimentHistoryPage(None, None, {})
        self.addCleanup(page.close)
        buttons = {button.text(): button for button in page.findChildren(QPushButton)}
        self.assertIn("导出所选 ZIP", buttons)
        self.assertIn("导入 ZIP", buttons)
        page.table.selectRow(0)
        with patch("ui.experiment_history.QFileDialog.getSaveFileName", return_value=(str(self.archive), "")), \
                patch("ui.experiment_history.QFileDialog.getOpenFileName", return_value=(str(self.archive), "")), \
                patch.object(QMessageBox, "warning") as error, patch.object(QMessageBox, "information"):
            for label in ("导出所选 ZIP", "导入 ZIP"):
                if label == "导入 ZIP":
                    page.store = HistoryStore(self.root / "target.db")
                    page._refresh()
                    self.assertIsNone(page.current_id)
                buttons[label].click()
                deadline = time.monotonic() + 5
                while not buttons[label].isEnabled() and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(0.005)
                self.assertTrue(buttons[label].isEnabled())
                self.assertFalse(error.called, error.call_args)
            self.assertEqual(1, page.table.rowCount())
            self.assertEqual("阶跃", page.table.item(0, 3).text())
            self.assertEqual(self.samples, page.store.get(1)["samples"])

    def test_older_experiments_remain_selectable_for_batched_export(self):
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.executemany("INSERT INTO experiments(created_at, kind, name) VALUES(1, 'step', ?)",
                           [(str(i),) for i in range(300)])
        with patch("ui.experiment_history.HistoryStore", return_value=self.store):
            page = ExperimentHistoryPage(None, None, {})
        self.addCleanup(page.close)
        buttons = {button.text(): button for button in page.findChildren(QPushButton)}
        self.assertIn("下一页", buttons)
        self.assertEqual(300, page.table.rowCount())
        buttons["下一页"].click()
        self.assertEqual(1, page.table.rowCount())
        page.table.selectRow(0)
        self.assertEqual(self.exp_id, page.current_id)
        self.assertFalse(buttons["下一页"].isEnabled())
        buttons["上一页"].click()
        self.assertIsNone(page.current_id)
