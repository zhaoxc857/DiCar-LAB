import math
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHeaderView, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

class ParametersPage(QWidget):
    def __init__(self,bus,transport,config):
        super().__init__()
        self.bus=bus; self.transport=transport; self.params=config.get("parameters",[]) or []
        root=QVBoxLayout(self)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索参数名称或 key")
        self.search.setAccessibleName("搜索参数")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(400)
        filters.addWidget(self.search)
        self.pending_only = QCheckBox("仅看未确认")
        filters.addWidget(self.pending_only)
        filters.addStretch()
        self.count = QLabel()
        self.count.setObjectName("muted")
        filters.addWidget(self.count)
        root.addLayout(filters)
        self.table=QTableWidget(len(self.params),4)
        self.table.setHorizontalHeaderLabels(["参数名称","字段 key","当前值 · 双击编辑","同步状态"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(35)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setAlternatingRowColors(True)
        for r,p in enumerate(self.params):
            self.table.setItem(r,0,QTableWidgetItem(str(p.get("label",p.get("key","")))))
            self.table.setItem(r,1,QTableWidgetItem(str(p.get("key",""))))
            self.table.setItem(r,2,QTableWidgetItem(str(p.get("default",0))))
            self.table.setItem(r,3,QTableWidgetItem("待命"))
            for column in (2, 3):
                self._cell(r, column).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            for c in (0,1,3):
                item=self._cell(r,c)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        root.addWidget(self.table)
        row = QHBoxLayout()
        read = QPushButton("读取全部")
        self.send_btn = QPushButton("下发选中行")
        self.send_btn.setObjectName("primary")
        read.clicked.connect(self._read_all)
        self.send_btn.clicked.connect(self._send_selected)
        row.addWidget(read)
        row.addWidget(self.send_btn)
        row.addStretch()
        root.addLayout(row)
        self.progress=QLabel()
        self.confirmed=set()
        self.drafts = set()
        row.addWidget(self.progress)
        self.search.textChanged.connect(self._filter)
        self.pending_only.toggled.connect(self._filter)
        self.table.itemChanged.connect(self._edited)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.currentCellChanged.connect(self._selection)
        self._update_progress()
        bus.parameter_sync.connect(self._sync)
        bus.connection.connect(self._connection)

    def _cell(self,row,col) -> QTableWidgetItem:
        item = self.table.item(row,col)
        assert item is not None  # Every cell is populated at construction.
        return item

    def _update_progress(self):
        self.progress.setText(f"已确认 {len(self.confirmed)}/{len(self.params)}")
        self._filter()

    def _edited(self, item):
        if item.column() == 2:
            row = item.row()
            key = self._cell(row, 1).text()
            self.confirmed.discard(key)
            self.drafts.add(key)
            self._cell(row, 3).setText("已修改 · 未下发")
            self._update_progress()

    def _filter(self):
        query = self.search.text().strip().casefold()
        visible = 0
        for row in range(self.table.rowCount()):
            key = self._cell(row, 1).text()
            match = query in key.casefold() or query in self._cell(row, 0).text().casefold()
            show = match and not (self.pending_only.isChecked() and key in self.confirmed)
            self.table.setRowHidden(row, not show)
            visible += int(show)
        if self.table.currentRow() >= 0 and self.table.isRowHidden(self.table.currentRow()):
            self.table.setCurrentCell(-1, -1)
            self.table.clearSelection()
        self.count.setText(f"显示 {visible} / {len(self.params)} 项" if visible else "没有符合条件的参数")
        self._selection()

    def _selected_row(self):
        row = self.table.currentRow()
        if row < 0 or self.table.isRowHidden(row) or not self._cell(row, 2).isSelected():
            return -1
        return row

    def _selection(self):
        self.send_btn.setEnabled(self._selected_row() >= 0)

    def _connection(self,ok,_text):
        if not ok:
            self.confirmed.clear()
            self._update_progress()
            for r in range(self.table.rowCount()):
                self._cell(r,3).setText("已修改 · 未下发" if self._cell(r, 1).text() in self.drafts else "待命")

    def _read_all(self):
        self.confirmed.clear()
        self.drafts.clear()
        for row in range(self.table.rowCount()):
            self._cell(row, 3).setText("等待读取")
        self._update_progress()
        for p in self.params: self.transport.get_param(p.get("key",""))

    def _send_selected(self):
        r=self._selected_row()
        if r<0:return
        key=self._cell(r,1).text()
        try:
            val=float(self._cell(r,2).text())
            if not math.isfinite(val):
                raise ValueError
        except ValueError:
            self._cell(r,3).setText("输入值非法"); return
        # The simulator can confirm the new value synchronously.
        self.drafts.discard(key)
        self.transport.set_param(key,val)

    def _sync(self,info):
        key=str(info.get("key",""))
        if key in self.drafts:
            return
        mapping={
            "queued":"缓冲中","sending":"发送中","timeout":"ACK超时·重试",
            "retry":"重试中","mismatch":"回读不一致","acked":"已确认 ✓","deferred":"暂存·待重试"
        }
        for r in range(self.table.rowCount()):
            if self._cell(r,1).text()==key:
                self._cell(r,3).setText(mapping.get(info.get("state",""), str(info.get("state",""))))
                if info.get("state")=="acked" and info.get("value") is not None:
                    with QSignalBlocker(self.table):
                        self._cell(r,2).setText(str(info.get("value")))
                    self.confirmed.add(key)
                else:
                    self.confirmed.discard(key)
                self._update_progress()
                break
