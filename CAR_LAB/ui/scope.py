
from collections import deque
from math import isfinite
from typing import cast
import time
import pyqtgraph as pg
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QListWidget,
    QListWidgetItem, QLineEdit, QComboBox, QDoubleSpinBox, QFrame,
    QFileDialog
)

from core.wave_store import load_wave_csv, save_wave_csv
from core.scope_math import DERIVED_CHANNELS, DERIVED_PRESET, derive_channels
from core.paths import data_root
import ui.theme as theme

from datetime import datetime


def waves_dir():
    d = data_root() / "reports" / "waves"
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_wave_name():
    return f"波形_{datetime.now():%Y%m%d_%H%M%S}.csv"

CHANNEL_NAMES = {
    "target_rpm": ("目标转速", "Target RPM"),
    "actual_rpm": ("实际转速", "Actual RPM"),
    "speed_error": ("速度误差", "Speed Error"),
    "motor_pwm": ("电机 PWM", "Motor PWM"),
    "left_rpm": ("左轮转速", "Left RPM"),
    "right_rpm": ("右轮转速", "Right RPM"),
    "left_pwm": ("左轮 PWM", "Left PWM"),
    "right_pwm": ("右轮 PWM", "Right PWM"),
    "left_encoder": ("左编码器", "Left Encoder"),
    "right_encoder": ("右编码器", "Right Encoder"),
    "target_yaw": ("目标航向角", "Target Yaw"),
    "yaw": ("实际航向角", "Yaw"),
    "yaw_error": ("航向角误差", "Yaw Error"),
    "target_yaw_rate": ("目标角速度", "Target Yaw Rate"),
    "gyro_z": ("横摆角速度", "Gyro Z"),
    "steering_output": ("转向输出", "Steering Output"),
    "speed": ("车速", "Speed"),
    "battery": ("电池电压", "Battery"),
    "battery_raw": ("ADC 原始值", "Battery ADC"),
    "left_current": ("左电机电流", "Left Current"),
    "right_current": ("右电机电流", "Right Current"),
    "tracking_error": ("循迹误差", "Tracking Error"),
    "curvature": ("赛道曲率", "Curvature"),
    "track_progress": ("赛道进度", "Track Progress"),
    "lap_trigger": ("计圈触发", "Lap Trigger"),
    "custom_target": ("自定义目标", "Custom Target"),
    "custom_feedback": ("自定义反馈", "Custom Feedback"),
    "custom_error": ("自定义误差", "Custom Error"),
    "custom_output": ("自定义输出", "Custom Output"),
    # 麦克纳姆轮全向底盘：运动解算 + 四轮
    "target_vx": ("目标 Vx", "Target Vx"),
    "vx": ("实际 Vx", "Vx"),
    "target_vy": ("目标 Vy", "Target Vy"),
    "vy": ("实际 Vy", "Vy"),
    "target_wz": ("目标 Wz", "Target Wz"),
    "wz": ("实际 Wz", "Wz"),
    "vx_output": ("Vx 输出", "Vx Output"),
    "vy_output": ("Vy 输出", "Vy Output"),
    "wz_output": ("Wz 输出", "Wz Output"),
    "fl_rpm": ("左前轮 RPM", "FL RPM"),
    "fr_rpm": ("右前轮 RPM", "FR RPM"),
    "rl_rpm": ("左后轮 RPM", "RL RPM"),
    "rr_rpm": ("右后轮 RPM", "RR RPM"),
    "fl_pwm": ("左前轮 PWM", "FL PWM"),
    "fr_pwm": ("右前轮 PWM", "FR PWM"),
    "rl_pwm": ("左后轮 PWM", "RL PWM"),
    "rr_pwm": ("右后轮 PWM", "RR PWM"),
    "fl_current": ("左前轮电流", "FL Current"),
    "fr_current": ("右前轮电流", "FR Current"),
    "rl_current": ("左后轮电流", "RL Current"),
    "rr_current": ("右后轮电流", "RR Current"),
}

PRESETS = {
    "速度": ["target_rpm","actual_rpm","speed_error","motor_pwm"],
    "航向": ["target_yaw","yaw","yaw_error"],
    "角速度": ["target_yaw_rate","gyro_z","steering_output"],
    "电源": ["battery","battery_raw","left_current","right_current"],
    "电机": ["left_rpm","right_rpm","left_pwm","right_pwm"],
    "循迹": ["speed","tracking_error","curvature","gyro_z"],
    # 麦轮专属工作组：目标/实际 Vx/Vy/Wz + 四轮 RPM/PWM + 电流，一键选通道。
    "麦轮运动": ["target_vx","vx","target_vy","vy","target_wz","wz",
              "fl_rpm","fr_rpm","rl_rpm","rr_rpm",
              "fl_pwm","fr_pwm","rl_pwm","rr_pwm",
              "fl_current","fr_current","rl_current","rr_current"],
}

def channel_name(key):
    label, _ = CHANNEL_NAMES.get(key, (key, key))
    return label

def channel_tip(key):
    label, en = CHANNEL_NAMES.get(key, (key, key))
    return f"{label}\n{en}\n协议字段：{key}"

class ScopePage(QWidget):
    def __init__(self,bus,config):
        super().__init__()
        self.bus=bus; self.config=config
        # 车型可在 YAML 里用 channel_names / scope_presets 扩展中文通道名与工作组，与内置合并。
        self.channel_names=dict(CHANNEL_NAMES)
        self.channel_names.update(DERIVED_CHANNELS)
        for k,v in (config.get("channel_names",{}) or {}).items():
            if isinstance(v,(list,tuple)):
                self.channel_names[str(k)]=(str(v[0]), str(v[1]) if len(v)>1 else str(v[0]))
            else:
                self.channel_names[str(k)]=(str(v), str(k))
        self.presets=dict(PRESETS)
        self.presets.update(DERIVED_PRESET)
        for name,keys in (config.get("scope_presets",{}) or {}).items():
            if isinstance(keys,(list,tuple)):
                self.presets[str(name)]=[str(x) for x in keys]
        self.default_preset=next(iter(config.get("scope_presets",{}) or {}), "速度")
        self.window_s=20.0; self.auto_y=True; self.scale_mode="局部"
        self.t=deque(maxlen=6000); self.channels=[]
        self.data: dict[str, deque[float | None] | list[float | None]] = {}
        self.t0=time.monotonic(); self.freeze=False
        self.recording=False; self.record_t=[]; self.record_data={}
        self.record_cap=60000; self.record_truncated=False
        self.replay_mode=False; self._replay_title="实时示波器"
        self.cursor_a=None; self.cursor_b=None; self.overlay_lines=[]
        # 持久曲线：每个通道一个 PlotDataItem，只更新数据而不是每帧重建，多通道下更省 CPU。
        # 颜色从主题令牌取（_color_for），深浅主题各有一套曲线色板。
        self._curves={}; self._color_idx={}; self._next_color=0
        self._curve_theme = theme.current_theme
        root=QVBoxLayout(self); root.setContentsMargins(8,8,8,8); root.setSpacing(8)

        top=QHBoxLayout()
        self.preset=QComboBox(); self.preset.addItems(list(self.presets.keys())); self.preset.currentTextChanged.connect(self.apply_preset)
        top.addWidget(QLabel("工作组")); top.addWidget(self.preset)
        self.search=QLineEdit(); self.search.setPlaceholderText("搜索通道"); self.search.textChanged.connect(self.filter_channels); top.addWidget(self.search,1)
        self.search.setMinimumWidth(110)
        self.search.setAccessibleName("搜索通道")
        self.search.setClearButtonEnabled(True)
        self.freeze_btn=QPushButton("冻结"); self.freeze_btn.clicked.connect(self.toggle_freeze); top.addWidget(self.freeze_btn)
        self.follow_btn=QPushButton("跟随最新"); self.follow_btn.clicked.connect(self.follow_latest); top.addWidget(self.follow_btn)
        self.record_btn=QPushButton("开始录制"); self.record_btn.clicked.connect(self.toggle_record)
        self.record_btn.setObjectName("primary")
        self.export_btn=QPushButton("导出 CSV"); self.export_btn.clicked.connect(lambda:self._export_wave())
        self.load_btn=QPushButton("加载 CSV 回看"); self.load_btn.clicked.connect(lambda:self._load_wave())
        self.exit_replay_btn=QPushButton("退出回看"); self.exit_replay_btn.setEnabled(False); self.exit_replay_btn.clicked.connect(self.exit_replay)
        top.addWidget(QLabel("时间窗"))
        self.window_spin=QDoubleSpinBox()
        self.window_spin.setRange(2,300); self.window_spin.setValue(20); self.window_spin.setSuffix(" s")
        self.window_spin.valueChanged.connect(lambda v:setattr(self,"window_s",float(v)))
        top.addWidget(self.window_spin)
        self.y_mode=QComboBox(); self.y_mode.addItems(["局部","全范围","固定"]); self.y_mode.currentTextChanged.connect(self._y_mode_changed)
        top.addWidget(QLabel("Y轴")); top.addWidget(self.y_mode)
        root.addLayout(top)

        split=QHBoxLayout()
        left=QFrame(); left.setObjectName("panel"); ll=QVBoxLayout(left); ll.addWidget(QLabel("通道"))
        self.list=QListWidget(); self.list.itemChanged.connect(lambda _item:self._draw()); ll.addWidget(self.list,1)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.setMinimumWidth(146)
        left.setMaximumWidth(240)
        split.addWidget(left,2)

        center=QVBoxLayout()
        self.plot=pg.PlotWidget(title="实时示波器")
        self.plot.showGrid(x=True,y=True,alpha=.18); self.legend=self.plot.addLegend(); self.plot.setLabel("bottom","时间",units="s")
        self.plot.setLabel("left","数值")
        scene=cast(pg.GraphicsScene,self.plot.scene())
        scene.sigMouseMoved.connect(self._mouse_moved)
        scene.sigMouseClicked.connect(self._mouse_clicked)
        self.view=cast(pg.ViewBox,self.plot.getViewBox())
        center.addWidget(self.plot,1)
        buttons=QHBoxLayout()
        for text,fn in [("清除 A/B",self.clear_ab_cursor),("局部放大",self.local_view),("重置视图",self.reset_view)]:
            b=QPushButton(text); b.clicked.connect(fn); buttons.addWidget(b)
        buttons.addStretch()
        for control in (self.record_btn, self.export_btn, self.load_btn, self.exit_replay_btn):
            buttons.addWidget(control)
        split.addLayout(center,7)

        right=QFrame(); right.setObjectName("panel"); rl=QVBoxLayout(right)
        rl.addWidget(QLabel("数据探针"))
        self.probe=QLabel("把鼠标移动到曲线上即可读取"); self.probe.setAlignment(Qt.AlignmentFlag.AlignTop|Qt.AlignmentFlag.AlignLeft); self.probe.setWordWrap(True); rl.addWidget(self.probe)
        self.cursor_info=QLabel("A/B：未锁定"); self.cursor_info.setWordWrap(True); rl.addWidget(self.cursor_info)
        self.status=QLabel("RX -- Hz"); self.status.setObjectName("muted"); rl.addStretch(); rl.addWidget(self.status)
        right.setMinimumWidth(144)
        right.setMaximumWidth(228)
        split.addWidget(right,2)
        root.addLayout(split,1)
        root.addLayout(buttons)

        bus.telemetry.connect(self._tel)
        timer=QTimer(self); timer.timeout.connect(self._draw_if_visible); timer.start(50)
        self.preset.blockSignals(True); self.preset.setCurrentText(self.default_preset); self.preset.blockSignals(False)
        self.apply_preset(self.default_preset)

    def _cname(self,key):
        label,_=self.channel_names.get(key,(key,key)); return label

    def _ctip(self,key):
        if key.startswith("@"):
            label,en=self.channel_names.get(key,(key,key))
            return f"{label}\n{en}\n上位机派生通道（由原始字段计算，非 MCU 字段）"
        label,en=self.channel_names.get(key,(key,key)); return f"{label}\n{en}\n协议字段：{key}"

    def apply_preset(self,name):
        keys=self.presets.get(name,[])
        for k in keys:
            if k not in self.channels: self.channels.append(k)
        self._rebuild_list(keys)

    def _rebuild_list(self,checked=()):
        checked=set(checked)
        self.list.blockSignals(True); self.list.clear()
        for k in self.channels:
            item=QListWidgetItem(self._cname(k))
            item.setData(Qt.ItemDataRole.UserRole,k)
            item.setToolTip(self._ctip(k))
            item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if k in checked else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.filter_channels(self.search.text())

    def filter_channels(self,text):
        t=text.lower().strip()
        for i in range(self.list.count()):
            item=self.list.item(i)
            item.setHidden(t not in item.text().lower() and t not in str(item.data(Qt.ItemDataRole.UserRole)).lower())

    def _selected(self):
        return [str(self.list.item(i).data(Qt.ItemDataRole.UserRole))
                for i in range(self.list.count()) if self.list.item(i).checkState()==Qt.CheckState.Checked]

    def _tel(self,d):
        if not d or self.replay_mode:return
        now=self.bus.sample_time()-self.t0; self.t.append(now)
        for values in self.data.values():
            values.append(None)
        added=False
        for k,v in list(d.items()) + list(derive_channels(d,self.config).items()):
            if isinstance(v,(int,float)) and not isinstance(v,bool):
                if k not in self.channels:
                    self.channels.append(k)
                    added=True
                if k not in self.data:
                    self.data[k]=deque[float | None]([None]*len(self.t),maxlen=6000)
                self.data[k][-1]=float(v)
        if added:
            self._rebuild_list(self._selected())
        if self.recording:
            if len(self.record_t)>=self.record_cap:
                self.record_truncated=True; self.toggle_record()
            else:
                self.record_t.append(now)
                for k in self.record_data:
                    self.record_data[k].append(None)
                for k,v in d.items():
                    if isinstance(v,(int,float)):
                        if k not in self.record_data:
                            self.record_data[k]=[None]*len(self.record_t)
                        self.record_data[k][-1]=float(v)
                n=len(self.record_t)
                self.record_btn.setText(f"停止录制({n})")
        self.status.setText(f"实时接收 · {len(d)} 个字段" +
                            (" · 录制中" if self.recording else "") +
                            (" · 回看模式" if self.replay_mode else ""))

    def toggle_record(self):
        if self.replay_mode:return
        self.recording=not self.recording
        if self.recording:
            self.record_t=[]; self.record_data={}; self.record_truncated=False
            self.record_btn.setText("停止录制(0)")
        else:
            n=len(self.record_t)
            note="（已达上限截断）" if self.record_truncated else ""
            self.record_btn.setText(f"开始录制")
            self.status.setText(f"录制结束 · {n} 个样本{note}")

    def _export_wave(self,path=None):
        if self.replay_mode and path is None:
            self.status.setText("回看模式下请直接用「另存为」原文件"); return
        if self.recording:
            self.toggle_record()
        if path is None:
            default=str(waves_dir()/default_wave_name())
            path,_=QFileDialog.getSaveFileName(self,"导出波形CSV",default,"CSV (*.csv)")
            if not path:return
        times,channels=self._export_source()
        if not times:
            self.status.setText("没有可导出的数据"); return
        save_wave_csv(path,times,channels)
        self.status.setText(f"已导出 {len(times)} 个样本 → {path}")
        return path

    def _export_source(self):
        if self.record_t:
            return list(self.record_t),{k:list(v) for k,v in self.record_data.items()}
        times=list(self.t)
        return times,{k:list(v) for k,v in self.data.items()}

    def _load_wave(self,path=None):
        if path is None:
            start=str(waves_dir()/default_wave_name())
            path,_=QFileDialog.getOpenFileName(self,"加载波形CSV回看",start,"CSV (*.csv)")
            if not path:return
        try:
            times,channels=load_wave_csv(path)
        except Exception as e:
            self.status.setText(f"加载失败：{e}"); return
        if not times:
            self.status.setText("文件里没有样本"); return
        self._enter_replay(times,channels,str(path))
        return path

    def _enter_replay(self,times,channels,source=""):
        self.replay_mode=True; self.recording=False
        self.t=list(times)
        self.data={k:list(v) for k,v in channels.items()}
        for k in self.data:
            if k not in self.channels:
                self.channels.append(k)
        self._rebuild_list(list(self.data.keys()))
        self._replay_title="示波器（回看）"
        self.plot.setTitle(self._replay_title)
        self.exit_replay_btn.setEnabled(True)
        self.record_btn.setEnabled(False)
        self.cursor_a=None; self.cursor_b=None
        self.reset_view(); self._draw()
        self.status.setText(f"回看模式 · {len(times)} 个样本" + (f" · {source}" if source else ""))

    def exit_replay(self):
        self.replay_mode=False
        self.t=deque(maxlen=6000); self.data.clear()
        self.plot.setTitle("实时示波器")
        self.exit_replay_btn.setEnabled(False)
        self.record_btn.setEnabled(True)
        self.cursor_a=None; self.cursor_b=None
        self._rebuild_list(self._selected())
        self.reset_view(); self._draw()
        self.status.setText("已退出回看，回到实时")

    def _times_values(self,k):
        vals=list(self.data.get(k,[])); ts=list(self.t); n=min(len(vals),len(ts))
        ts=ts[-n:]; vals=vals[-n:]
        pairs=[(t,v) for t,v in zip(ts,vals) if v is not None and isfinite(v)]
        if not pairs:return [],[]
        return [p[0] for p in pairs],[p[1] for p in pairs]

    def _color_for(self,k):
        if k not in self._color_idx:
            self._color_idx[k]=self._next_color%8; self._next_color+=1
        return theme.plot_color(self._color_idx[k])

    def _draw_if_visible(self):
        if self.isVisible():
            self._draw()

    def _draw(self):
        if self._curve_theme != theme.current_theme:
            for key, curve in self._curves.items():
                curve.setPen(pg.mkPen(self._color_for(key), width=2))
            self._curve_theme = theme.current_theme
            self._style_legend()
        if self.freeze:return
        selected=self._selected(); selset=set(selected)
        # 移除不再选中的曲线（连同图例项）
        for k in list(self._curves):
            if k not in selset:
                try:self.plot.removeItem(self._curves[k])
                except Exception:pass
                del self._curves[k]
        all_vals=[]
        left = self.t[-1] - self.window_s if self.t else 0.0
        for k in selected:
            x,y=self._times_values(k)
            curve=self._curves.get(k)
            if curve is None:
                curve=self.plot.plot([],[],name=self._cname(k),pen=pg.mkPen(self._color_for(k),width=2))
                self._curves[k]=curve
                self._style_legend()
            curve.setData(x,y)
            if self.scale_mode == "局部":
                all_vals.extend(v for stamp, v in zip(x, y) if stamp >= left)
            else:
                all_vals.extend(y)
        if self.auto_y and all_vals:
            lo=min(all_vals); hi=max(all_vals)
            if self.scale_mode=="局部":
                pad=max(.5,(hi-lo)*.12)
            elif self.scale_mode=="全范围":
                pad=max(1,(hi-lo)*.05)
            else:
                lo,hi=-100,100; pad=0
            if hi-lo<1e-9: lo-=1; hi+=1
            self.view.setYRange(lo-pad,hi+pad,padding=0)
        if self.t:
            right=self.t[-1]; self.view.setXRange(max(0,right-self.window_s),right,padding=0)
        self._draw_cursors()

    def _style_legend(self):
        palette = theme.tokens(theme.current_theme)
        color = pg.mkColor(palette["surface"])
        color.setAlpha(224)
        self.legend.setBrush(pg.mkBrush(color))
        self.legend.setLabelTextColor(palette["text"])

    def _remove_overlays(self):
        for line in self.overlay_lines:
            try:self.view.removeItem(line)
            except Exception:pass
        self.overlay_lines=[]

    def _draw_cursors(self):
        self._remove_overlays()
        t = theme.tokens(theme.current_theme)
        for x, key in ((self.cursor_a, "focus"), (self.cursor_b, "danger")):
            if x is not None:
                line=pg.InfiniteLine(pos=x,angle=90,movable=False,pen=pg.mkPen(t[key],width=1))
                self.view.addItem(line,ignoreBounds=True); self.overlay_lines.append(line)

    def _nearest_index(self,seq,target):
        return min(range(len(seq)),key=lambda i:abs(seq[i]-target)) if seq else None

    def _update_probe(self,x):
        lines=[f"时间：{x:.3f} s"]
        for k in self._selected():
            ts,ys=self._times_values(k); i=self._nearest_index(ts,x)
            if i is not None: lines.append(f"{self._cname(k)}：{ys[i]:.5g}  ({k})")
        self.probe.setText("\n".join(lines))
        if self.cursor_a is not None and self.cursor_b is not None:
            extra=[f"A = {self.cursor_a:.3f} s","B = {self.cursor_b:.3f} s",f"Δt = {abs(self.cursor_b-self.cursor_a):.3f} s"]
            for k in self._selected():
                ts,ys=self._times_values(k)
                ia=self._nearest_index(ts,self.cursor_a); ib=self._nearest_index(ts,self.cursor_b)
                if ia is not None and ib is not None:
                    extra.append(f"{self._cname(k)}：Δ {ys[ib]-ys[ia]:+.5g}")
            self.cursor_info.setText("\n".join(extra))
        else:
            self.cursor_info.setText("A/B：左键依次点击曲线锁定")

    def _mouse_moved(self,pos):
        if not self.plot.sceneBoundingRect().contains(pos): return
        point=self.view.mapSceneToView(pos)
        self._update_probe(float(point.x()))

    def _mouse_clicked(self,ev):
        if ev.button()!=Qt.MouseButton.LeftButton:return
        point=self.view.mapSceneToView(ev.scenePos()); x=float(point.x())
        if self.cursor_a is None:self.cursor_a=x
        elif self.cursor_b is None:self.cursor_b=x
        else:self.cursor_a=x; self.cursor_b=None
        self._draw()

    def clear_ab_cursor(self):
        self.cursor_a=None; self.cursor_b=None; self._draw()

    def toggle_freeze(self):
        self.freeze=not self.freeze; self.freeze_btn.setText("继续" if self.freeze else "冻结")

    def follow_latest(self):
        if self.t:
            right=self.t[-1]; self.view.setXRange(max(0,right-self.window_s),right,padding=0)

    def local_view(self):
        vals=[]
        for k in self._selected():
            _,ys=self._times_values(k); vals.extend(ys[-400:])
        if vals:
            lo=min(vals); hi=max(vals); pad=max(.1,(hi-lo)*.08)
            self.view.setYRange(lo-pad,hi+pad,padding=0)

    def reset_view(self):
        self.plot.enableAutoRange(axis=pg.ViewBox.YAxis)
        self.follow_latest()

    def _y_mode_changed(self,text):
        self.scale_mode=text
