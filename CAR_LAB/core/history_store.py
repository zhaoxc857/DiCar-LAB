from __future__ import annotations
from contextlib import closing, contextmanager
import json
import math
import shutil
import sqlite3
import tempfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import Any, Iterable

from core.paths import data_root

DB_PATH = data_root() / "data" / "car_lab_history.db"
MEMBER = "experiments-v1.jsonl"
MAX_RECORD = 2 * 1024 * 1024
MAX_ARCHIVE = 128 * 1024 * 1024
INSERT = ("INSERT INTO experiments(created_at,kind,name,vehicle,notes,parameters_json,metrics_json,samples_json) "
          "VALUES(?,?,?,?,?,?,?,?)")


def _encode_samples(samples: list) -> bytes | str:
    # SQLite also accepts a BLOB in the original TEXT column. Leave old rows untouched.
    text = json.dumps(samples, ensure_ascii=False, separators=(",", ":"))
    if len(text) >= 512:
        raw = text.encode("utf-8")
        compressed = zlib.compress(raw, level=3)
        if len(compressed) < len(raw):
            return compressed
    return text


def _record(row: sqlite3.Row, *, strict=True) -> dict:
    result = {k: row[k] for k in ("created_at", "kind", "name", "vehicle", "notes")}
    for field in ("vehicle", "notes"):
        if result[field] is None:
            result[field] = ""
    for key in ("parameters", "metrics", "samples"):
        raw = row[key + "_json"]
        try:
            if key == "samples" and isinstance(raw, bytes):
                raw = zlib.decompress(raw)
            result[key] = json.loads(raw or ("[]" if key == "samples" else "{}"))
        except (ValueError, zlib.error, RecursionError) as exc:
            if strict:
                raise ValueError(f"实验 #{row['id']} 的 {key} 数据损坏") from exc
            result[key] = [] if key == "samples" else {}
    return result


def _finite(value) -> bool:
    return type(value) in (float, int) and -1e308 < value < 1e308 and math.isfinite(value)


def _validate(record: dict):
    fields = {"created_at", "kind", "name", "vehicle", "notes", "parameters", "metrics", "samples"}
    if not isinstance(record, dict) or set(record) != fields:
        raise ValueError("实验记录字段不完整或格式不兼容")
    ts = record["created_at"]
    if not _finite(ts) or not 0 <= ts <= 4102444800:
        raise ValueError("实验时间无效")
    if not all(isinstance(record[k], str) for k in ("kind", "name", "vehicle", "notes")):
        raise ValueError("实验说明格式无效")
    if not all(isinstance(record[k], dict) for k in ("parameters", "metrics")):
        raise ValueError("参数或指标格式无效")
    samples = record["samples"]
    if not isinstance(samples, list) or len(samples) > 60000:
        raise ValueError("采样数量无效")
    for sample in samples:
        if not isinstance(sample, dict) or any(k in sample and not _finite(sample[k])
                                              for k in ("t", "actual", "target", "output")):
            raise ValueError("采样数据无效")
    # Also reject infinities nested inside sweep metrics and parameter lists.
    json.dumps(record, allow_nan=False)


class HistoryStore:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path)) as con, con:
            con.row_factory = sqlite3.Row
            yield con

    def _init_db(self):
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS experiments(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    vehicle TEXT,
                    notes TEXT,
                    parameters_json TEXT,
                    metrics_json TEXT,
                    samples_json TEXT
                )
                """
            )
            con.execute("CREATE INDEX IF NOT EXISTS idx_experiments_kind_time ON experiments(kind, created_at DESC)")

    def add(self, kind: str, name: str, vehicle: str = "", notes: str = "",
            parameters: dict[str, Any] | None = None,
            metrics: dict[str, Any] | None = None,
            samples: Iterable[dict[str, Any]] | None = None) -> int:
        params = json.dumps(parameters or {}, ensure_ascii=False)
        mets = json.dumps(metrics or {}, ensure_ascii=False)
        sam = _encode_samples(list(samples or []))
        with self._connect() as con:
            cur = con.execute(
                INSERT,
                (time.time(), str(kind), str(name), str(vehicle), str(notes), params, mets, sam),
            )
            assert cur.lastrowid is not None
            return cur.lastrowid

    def list(self, kind: str | None = None, limit: int = 300, offset: int = 0):
        with self._connect() as con:
            if kind:
                rows = con.execute(
                    "SELECT id,created_at,kind,name,vehicle,notes,parameters_json,metrics_json FROM experiments "
                    "WHERE kind=? ORDER BY id DESC LIMIT ? OFFSET ?",
                    (kind, int(limit), int(offset)),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT id,created_at,kind,name,vehicle,notes,parameters_json,metrics_json FROM experiments "
                    "ORDER BY id DESC LIMIT ? OFFSET ?",
                    (int(limit), int(offset)),
                ).fetchall()
        return [dict(r) for r in rows]

    def get(self, exp_id: int):
        with self._connect() as con:
            row = con.execute("SELECT * FROM experiments WHERE id=?", (int(exp_id),)).fetchone()
        if not row:
            return None
        return {**dict(row), **_record(row, strict=False)}

    def export_archive(self, path: Path | str, ids: Iterable[int] | None = None) -> int:
        selected = None if ids is None else set(ids)
        count = total = 0
        if Path(path).exists():
            raise FileExistsError("目标文件已存在，请换一个文件名")
        with tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024) as temp:
            with self._connect() as con, zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
                with archive.open(MEMBER, "w") as stream:
                    query = "SELECT * FROM experiments ORDER BY id"
                    for row in con.execute(query):
                        if selected is not None and row["id"] not in selected:
                            continue
                        record = _record(row)
                        _validate(record)
                        line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                        total += len(line)
                        if len(line) > MAX_RECORD or total > MAX_ARCHIVE:
                            raise ValueError("档案过大，请分批选择实验导出")
                        stream.write(line)
                        count += 1
            if not count:
                raise ValueError("没有可导出的实验")
            temp.seek(0)
            with open(path, "xb") as target:
                shutil.copyfileobj(temp, target)
        return count

    def import_archive(self, path: Path | str) -> int:
        """Stream only the supported member. The entire import is one transaction."""
        if Path(path).stat().st_size > MAX_ARCHIVE + MAX_RECORD:
            raise ValueError("ZIP 文件过大")
        count = 0
        with zipfile.ZipFile(path) as archive, self._connect() as con:
            if archive.namelist() != [MEMBER]:
                raise ValueError("请选择 DiCAR LAB 实验档案 ZIP")
            member = archive.getinfo(MEMBER)
            if not 0 < member.file_size <= MAX_ARCHIVE:
                raise ValueError("档案为空或超出 128 MiB")
            con.execute("BEGIN IMMEDIATE")
            with archive.open(member) as stream:
                while line := stream.readline(MAX_RECORD + 1):
                    if len(line) > MAX_RECORD:
                        raise ValueError("单个实验超过 2 MiB")
                    record = json.loads(line)
                    _validate(record)
                    candidates = con.execute("SELECT * FROM experiments WHERE kind=? AND created_at=?",
                                             (record["kind"], record["created_at"]))
                    if any(_record(row) == record for row in candidates):
                        continue
                    con.execute(INSERT, (record["created_at"], record["kind"], record["name"],
                                         record["vehicle"], record["notes"],
                                         json.dumps(record["parameters"], ensure_ascii=False),
                                         json.dumps(record["metrics"], ensure_ascii=False),
                                         _encode_samples(record["samples"])))
                    count += 1
        return count

    def update_notes(self, exp_id: int, notes: str):
        with self._connect() as con:
            con.execute("UPDATE experiments SET notes=? WHERE id=?", (str(notes), int(exp_id)))

    def delete(self, exp_id: int):
        with self._connect() as con:
            con.execute("DELETE FROM experiments WHERE id=?", (int(exp_id),))
