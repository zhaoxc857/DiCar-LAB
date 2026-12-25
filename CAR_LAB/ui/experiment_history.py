from __future__ import annotations
import csv, json, logging, time
from pathlib import Path
import pyqtgraph as pg
from PySide6.QtCore import QObject, QThreadPool, Signal, Slot
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QTableWidgetItem, QPushButton,
    QPlainTextEdit, QFileDialog, QMessageBox, QAbstractItemView, QLabel, QHeaderView,
)
from core.history_store import HistoryStore
import ui.theme as theme


class _ArchiveJob(QObject):
    finished = Signal(bool, str)

    def __init__(self, store, path, importing, ids):
        super().__init__()
        self.store = store
        self.path = path
        self.importing = importing
        self.ids = ids

    def run(self):
        try:
            if self.importing:
                count = self.store.import_archive(self.path)
                result = f"新增 {count} 条实验，重复记录已跳过。"
            else:
                count = self.store.export_archive(self.path, self.ids)
                result = f"已导出 {count} 条实验，原记录保留。\n{self.path}"
        except Exception as exc:
            self.finished.emit(False, str(exc))
        else:
            self.finished.emit(True, result)


class ExperimentHistoryPage(QWidget):
    PAGE_SIZE = 300

    def __init__(self,bus,transport,config):
        super().__init__();self.store=HistoryStore();self.current_id=None
        root = QVBoxLayout(self)
        row = QHBoxLayout()
        self.archive_buttons = []
        self.job = None
        for text, callback in (
            ("刷新", self._refresh), ("导出当前 CSV", self._export),
            ("导出所选 ZIP", self._export_selected), ("导出全部 ZIP", self._export_all),
            ("导入 ZIP", self._import_zip), ("删除当前记录", self._delete),
        ):
            button = QPushButton(text)
            button.clicked.connect(callback)
            row.addWidget(button)
            self.archive_buttons.append(button)
        row.addStretch()
        root.addLayout(row)
        self.summary = QLabel()
        self.page_number = 0
        pager = QHBoxLayout()
        self.previous_page = QPushButton("上一页")
        self.next_page = QPushButton("下一页")
        self.previous_page.clicked.connect(lambda: self._change_page(-1))
        self.next_page.clicked.connect(lambda: self._change_page(1))
        pager.addWidget(self.summary, 1)
        pager.addWidget(self.previous_page)
        pager.addWidget(self.next_page)
        root.addLayout(pager)
        self.table=QTableWidget(0,6)
        self.table.setHorizontalHeaderLabels(["ID","时间","类型","名称","车型","备注"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for col in (0, 1, 2):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._select)
        root.addWidget(self.table,1)
        self.plot=pg.PlotWidget(title="阶跃响应");self.plot.showGrid(x=True,y=True,alpha=.2);self.plot.addLegend();root.addWidget(self.plot,1)
        self.plot.setLabel("bottom","时间",units="s")
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True);root.addWidget(self.detail,1);self._refresh()
    def _change_page(self, delta):
        self.page_number = max(0, self.page_number + delta)
        self._refresh()

    def _refresh(self):
        self.table.clearSelection()
        self.current_id = None
        self.plot.clear()
        self.detail.clear()
        rows = self.store.list(limit=self.PAGE_SIZE+1, offset=self.page_number*self.PAGE_SIZE)
        if not rows and self.page_number:
            self.page_number = 0
            self._refresh()
            return
        self.previous_page.setEnabled(self.page_number > 0)
        self.next_page.setEnabled(len(rows) > self.PAGE_SIZE)
        rows = rows[:self.PAGE_SIZE]
        self.table.setRowCount(len(rows))
        size = self.store.path.stat().st_size / 1048576 if isinstance(self.store.path, Path) else 0
        self.summary.setText(f"第 {self.page_number + 1} 页 · 本页 {len(rows)} 条 · 数据库 {size:.2f} MiB · Ctrl 多选")
        for r,d in enumerate(rows):
            vals=[d["id"],time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(d["created_at"])),d["kind"],d["name"],d.get("vehicle","") or "",d.get("notes","") or ""]
            for c,v in enumerate(vals):self.table.setItem(r,c,QTableWidgetItem(str(v)))
    def _select(self):
        r=self.table.currentRow()
        if r<0 or not self.table.selectedItems():
            self.current_id = None
            return
        selected = self.table.selectionModel().selectedRows()
        if selected and r not in {index.row() for index in selected}:
            r = selected[0].row()
        item = self.table.item(r,0)
        if item is None:
            return
        self.current_id=int(item.text());d=self.store.get(self.current_id);self.plot.clear()
        if not d:return
        self.detail.setPlainText(json.dumps({"parameters":d.get("parameters",{}),"metrics":d.get("metrics",{}),"notes":d.get("notes","")},ensure_ascii=False,indent=2))
        s=d.get("samples",[]) or []
        if s and "t" in s[0]:
            x=[float(z.get("t",i)) for i,z in enumerate(s)]
            for pen_idx,(k,label) in enumerate((("target","目标"),("actual","实际"),("output","输出"))):
                if any(k in z for z in s):self.plot.plot(x,[float(z.get(k,0)) for z in s],name=label,pen=theme.plot_pen(pen_idx))

    def _export_selected(self):
        ids = [int(item.text()) for item in self.table.selectedItems() if item.column() == 0]
        if not ids:
            QMessageBox.information(self, "实验档案", "请先选择一条或多条实验。")
            return
        self._archive(False, ids)

    def _export_all(self):
        self._archive(False)

    def _import_zip(self):
        self._archive(True)

    def _archive(self, importing, ids=None):
        if self.job is not None:
            return
        if importing:
            path, _ = QFileDialog.getOpenFileName(self, "导入实验档案", "", "DiCAR ZIP (*.zip)")
        else:
            name = time.strftime("DiCAR-%Y%m%d-%H%M%S.zip")
            path, _ = QFileDialog.getSaveFileName(self, "导出实验档案", name, "DiCAR ZIP (*.zip)")
        if not path:
            return
        for button in self.archive_buttons:
            button.setEnabled(False)
        self.previous_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.summary.setText("正在导入实验…" if importing else "正在压缩实验档案…")
        self.job = _ArchiveJob(self.store, path, importing, ids)
        self.job.finished.connect(self._archive_done)
        QThreadPool.globalInstance().start(self.job.run)

    @Slot(bool, str)
    def _archive_done(self, ok, message):
        if ok and self.job is not None and self.job.importing:
            self.page_number = 0
        self.job = None
        for button in self.archive_buttons:
            button.setEnabled(True)
        self._refresh()
        if ok:
            QMessageBox.information(self, "实验档案", message)
        else:
            QMessageBox.warning(self, "档案操作失败", message)

    def _export(self):
        if not self.current_id:return
        d=self.store.get(self.current_id);s=d.get("samples",[]) if d else []
        if not s: QMessageBox.information(self,"导出","当前记录没有逐点 samples。");return
        path,_=QFileDialog.getSaveFileName(self,"导出 CSV",f"experiment_{self.current_id}.csv","CSV (*.csv)")
        if not path:return
        keys=sorted({k for z in s for k in z})
        with open(path,"w",newline="",encoding="utf-8-sig") as f:
            w=csv.DictWriter(f,fieldnames=keys);w.writeheader();w.writerows(s)
    def _delete(self):
        if not self.current_id:return
        answer=QMessageBox.question(self,"实验档案",
            "确定删除当前实验记录吗？此操作不可恢复（记录及其关联数据将一并移除）。")
        if answer!=QMessageBox.StandardButton.Yes:return
        logging.getLogger(__name__).info("删除实验记录 id=%s", self.current_id)
        self.store.delete(self.current_id);self.current_id=None;self.plot.clear();self.detail.clear();self._refresh()
