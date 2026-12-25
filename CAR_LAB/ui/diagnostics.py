from collections import deque
import time
import yaml
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QGridLayout, QGroupBox, QLabel, QPlainTextEdit, QPushButton,
    QFileDialog, QMessageBox, QHBoxLayout,
)
from core.config import validate_vehicle_config, vehicle_draft

class DiagnosticsPage(QWidget):
    def __init__(self,bus,transport,config):
        super().__init__()
        self.bus=bus; self.transport=transport; self.last_tel=None; self.tel_intervals=deque(maxlen=200)
        self.last_sample=None
        self.rx=0; self.tx=0; self.protocol_errors=0; self.tx_errors=0
        self.config_issues=validate_vehicle_config(config); self.param_events={}
        root=QVBoxLayout(self)
        box=QGroupBox("实时通信诊断"); g=QGridLayout(box)
        self.conn=QLabel("未连接"); self.rate=QLabel("-- Hz"); self.age=QLabel("-- ms")
        self.counts=QLabel("RX 0 / TX 0"); self.err=QLabel("协议错误 0")
        g.setColumnStretch(1,1)
        g.setHorizontalSpacing(30)
        g.setVerticalSpacing(8)
        for i,(name,w) in enumerate((("连接状态",self.conn),("采样频率",self.rate),("上次收包",self.age),("收发计数",self.counts),("协议错误",self.err))):
            g.addWidget(QLabel(name),i,0); g.addWidget(w,i,1)
        self.device=QLabel("--")
        self.device.setTextFormat(Qt.TextFormat.PlainText)
        self.device.setWordWrap(True)
        self.quality=QLabel("--")
        g.addWidget(QLabel("设备与协议"),5,0); g.addWidget(self.device,5,1)
        g.addWidget(QLabel("采样与丢帧"),6,0); g.addWidget(self.quality,6,1)
        root.addWidget(box)
        self.advice=QPlainTextEdit(); self.advice.setReadOnly(True); root.addWidget(self.advice,1)
        row=QHBoxLayout()
        clear=QPushButton("清空诊断计数"); clear.clicked.connect(self._clear); row.addWidget(clear)
        self.export_draft=QPushButton("导出车型草稿")
        self.export_draft.setToolTip("需要设备通过 HELLO 上报参数。导出文件默认使用仿真连接。")
        self.export_draft.setEnabled(False)
        self.export_draft.clicked.connect(self._save_draft)
        row.addWidget(self.export_draft)
        row.addStretch()
        root.addLayout(row)
        bus.connection.connect(self._connection); bus.telemetry.connect(self._tel); bus.rx_text.connect(self._rx)
        bus.tx_text.connect(self._tx); bus.tx_error.connect(self._tx_error); bus.event.connect(self._event); bus.parameter_sync.connect(self._param_sync)
        timer=QTimer(self); timer.timeout.connect(self._update); timer.start(500)

    def _connection(self,ok,text):
        self.conn.setText(text)
        if not ok:
            self.export_draft.setEnabled(False)
            self.tel_intervals.clear(); self.last_tel=None; self.last_sample=None
            self.device.setText("--"); self.quality.setText("--"); self.param_events.clear()
    def _tel(self,_d):
        sample=self.bus.sample_time()
        if self.last_sample is not None and sample>self.last_sample:
            self.tel_intervals.append(sample-self.last_sample)
        self.last_sample=sample
        self.last_tel=time.monotonic()
    def _rx(self,_): self.rx+=1
    def _tx(self,_): self.tx+=1
    def _tx_error(self,_): self.tx_errors+=1
    def _event(self,typ,_data):
        if typ=="protocol_error": self.protocol_errors+=1
        if typ=="HELLO":
            self.export_draft.setEnabled(vehicle_draft(_data) is not None)

    def _save_draft(self):
        draft=vehicle_draft(self.transport.protocol.hello)
        if draft is None:
            return
        path,_=QFileDialog.getSaveFileName(self,"导出车型草稿","vehicle-draft.yaml","YAML (*.yaml)")
        if not path:
            return
        try:
            with open(path,"x",encoding="utf-8") as f:
                yaml.safe_dump(draft,f,allow_unicode=True,sort_keys=False)
        except FileExistsError:
            QMessageBox.warning(self,"车型草稿","目标文件已存在，请选择新文件名。")
        except OSError as exc:
            QMessageBox.warning(self,"车型草稿",str(exc))
    def _param_sync(self,info):
        key=info.get("key")
        if info.get("state")=="acked":
            self.param_events.pop(key,None)
        else:
            self.param_events[key]=info
    def _clear(self):
        self.rx=self.tx=self.protocol_errors=self.tx_errors=0; self.tel_intervals.clear(); self.param_events.clear()
        self.last_sample=None
        self.transport.protocol.clock.clear_counts()
    def _update(self):
        connected=self.transport.connected
        duration=sum(self.tel_intervals)
        hz=len(self.tel_intervals)/duration if duration>0 else 0
        age=(time.monotonic()-self.last_tel)*1000 if self.last_tel else 999999
        if not connected:
            self.rate.setText("-- Hz"); self.age.setText("-- ms")
        else:
            self.rate.setText(f"{hz:.1f} Hz" if self.tel_intervals else "-- Hz")
            self.age.setText("--" if not self.last_tel else f"{age:.0f} ms")
            hello=self.transport.protocol.hello
            clock=self.transport.protocol.clock
            fields=[str(hello.get(key,"--"))[:64] for key in ("version","vehicle","firmware")]
            params=hello.get("parameters")
            count=len(params) if isinstance(params,dict) else 0
            mode=" · 紧凑模式" if hello.get("compact") is True else ""
            self.device.setText("DCTP " + " · ".join(fields) + f" · {count} 个参数{mode}" if hello else "未上报 HELLO")
            loss=(f"缺 {clock.lost} 帧 ({clock.loss_ratio:.1%}) · 重复 {clock.duplicates} · 乱序 {clock.late}"
                  if clock.numbered else "无序号")
            self.quality.setText(f"{clock.source} 时间 · {loss}" if self.last_tel is not None else "--")
        self.counts.setText(f"RX {self.rx} / TX {self.tx}" + (f" / TX失败 {self.tx_errors}" if self.tx_errors else ""))
        self.err.setText(f"{self.protocol_errors} 次")
        tips=[]
        if self.tx_errors: tips.append(f"串口发送失败 {self.tx_errors} 次：端口可能被占用或已拔出，建议断开后重连。")
        if connected and age>500: tips.append("已连接但超过 500ms 没有 TEL。")
        if connected and 0<hz<20: tips.append("遥测低于 20Hz，实时 PID 曲线会明显变迟钝。")
        if connected and hz>250: tips.append("遥测高于 250Hz，JSON 串口可能成为带宽瓶颈。")
        if self.protocol_errors: tips.append("存在协议解析错误，请查看协议监视器。")
        errors=[x["message"] for x in self.config_issues if x["severity"]=="error"]
        warns=[x["message"] for x in self.config_issues if x["severity"]!="error"]
        if errors: tips.append("参数冲突："+ "；".join(errors[:3]))
        elif warns: tips.append("参数配置提示："+ "；".join(warns[:3]))
        if self.param_events: tips.append(f"仍有 {len(self.param_events)} 个参数未最终确认。")
        if not tips: tips.append("通信与参数状态目前没有明显异常。")
        self.advice.setPlainText("本地诊断\n" + "\n".join("• "+x for x in tips))
