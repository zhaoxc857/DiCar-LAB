from __future__ import annotations
import time
from typing import TypedDict
from collections import deque
from PySide6.QtCore import QTimer, QThread, Signal
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QGroupBox,QLabel,QPushButton,QDoubleSpinBox,QPlainTextEdit,QCheckBox,QMessageBox,QComboBox,QLineEdit,QTableWidget,QTableWidgetItem)
from core.metrics import response_metrics, score_speed_metrics
from core.history_store import HistoryStore
from core.paths import app_settings
from core.sweep import parse_candidates, pick_best
from core.sysid import MIN_SAMPLES, identify_and_tune, to_user_gains, tune_from_fopdt
from core.llm_tuner import (DeepSeekClient, LlmError, TuningContext, bounds_from_vehicle,
                            redact, resolve_api_key, rule_based_suggestions)

SETTINGS_KEY_API = "ai/deepseek_api_key"


class _Validation(TypedDict):
    id: int
    parameters: dict[str, float]


class _LlmWorker(QThread):
    """在后台线程调用 LLM 客户端，结果经信号回到 GUI 线程。"""
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, client, ctx, api_key, parent=None):
        super().__init__(parent)
        self.client = client
        self.ctx = ctx
        self.api_key = api_key

    def run(self):
        try:
            self.done.emit(self.client.suggest(self.ctx))
        except LlmError as exc:
            self.failed.emit(redact(str(exc), self.api_key))
        except Exception as exc:
            self.failed.emit("请求异常：" + redact(f"{type(exc).__name__}: {exc}", self.api_key))


class AITunerPage(QWidget):
    """速度环阶跃分析与调参助手。

    默认只用本地规则给出建议；用户在本机 QSettings 配置 DeepSeek Key 后可请求云端建议，
    建议只展示、需手动应用，不会自动下发到车辆。Key 不写入日志与实验档案。
    """
    def __init__(self,bus,transport,config):
        super().__init__(); self.bus=bus;self.transport=transport;self.config=config;self.cfg=config.get("speed_lab",{});self.samples=deque(maxlen=3000);self.running=False;self.started=0;self.store=HistoryStore()
        self.settings=app_settings()
        self.last_metrics=None;self.last_model=None;self.llm_result=None;self._llm_worker=None
        self.pending_validation: _Validation | None = None
        root=QVBoxLayout(self)
        box=QGroupBox("速度环阶跃分析 / 本地 AI 建议");g=QGridLayout(box)
        self.target=QDoubleSpinBox();self.target.setRange(-10000,10000);self.target.setValue(500);self.seconds=QDoubleSpinBox();self.seconds.setRange(.5,15);self.seconds.setValue(3.0);self.unlock=QCheckBox("我已确认实车已架空/安全，允许发送阶跃目标")
        start=QPushButton("开始一次阶跃分析"); start.setObjectName("primary"); start.clicked.connect(self._start);stop=QPushButton("立即停止");stop.clicked.connect(self._stop)
        g.addWidget(QLabel("目标 RPM"),0,0);g.addWidget(self.target,0,1);g.addWidget(QLabel("采集(s)"),0,2);g.addWidget(self.seconds,0,3);g.addWidget(self.unlock,1,0,1,4);g.addWidget(start,2,0,1,2);g.addWidget(stop,2,2,1,2);root.addWidget(box)
        root.addWidget(self._build_sweep_box())
        root.addWidget(self._build_llm_box())
        self.out=QPlainTextEdit();self.out.setReadOnly(True);root.addWidget(self.out,1)
        self._refresh_key_label()
        bus.telemetry.connect(self._tel);self.timer=QTimer(self);self.timer.timeout.connect(self._tick);self.timer.start(50)
        bus.connection.connect(self._on_connection)
        # 扫参状态机
        self.sweep_phase="idle";self.sweep_candidates=[];self.sweep_idx=0;self.sweep_samples=[];self.sweep_results=[];self.sweep_param_key="";self.sweep_original=None;self.sweep_phase_until=0.0;self.sweep_started=0.0
        self.sweep_timer=QTimer(self);self.sweep_timer.setInterval(50);self.sweep_timer.timeout.connect(self._sweep_tick)

    # ---------- 生命周期（主窗口切车型/断开/关窗前调用） ----------
    def is_busy(self):
        """阶跃/扫参进行中，或 LLM 请求线程仍在运行。"""
        return bool(self.running or self.sweep_phase!="idle" or (self._llm_worker is not None and self._llm_worker.isRunning()))

    def dispose(self):
        """安全收尾：目标归零、恢复扫参原始参数、停止定时器、等待 LLM 线程结束。"""
        if self.sweep_phase!="idle":
            self._sweep_stop()
        if self.running:
            self._stop()
        self.timer.stop();self.sweep_timer.stop()
        self._finish_llm_worker()

    def _finish_llm_worker(self):
        w=self._llm_worker
        self._llm_worker=None
        if w is None:return
        if w.isRunning():
            # 页面即将销毁：不再回调 GUI，但必须等线程退出，否则 Qt 会以 fatal 终止进程
            try:w.done.disconnect(self._on_llm_done);w.failed.disconnect(self._on_llm_failed)
            except (RuntimeError,TypeError):pass
            w.wait()
        w.deleteLater()

    def _on_connection(self,ok,_message):
        if ok:return
        # 链路断开：定时器不能再向已断开的 transport 发 command/set_param
        if self.sweep_phase!="idle":
            self.sweep_phase="idle";self.sweep_timer.stop();self.sweep_btn.setEnabled(True)
            self.out.appendPlainText("连接已断开，扫参中止；原始参数未能恢复，重连后请检查。")
        self.running=False
    def _start(self):
        if self.transport.kind!="sim" and not self.unlock.isChecked():
            QMessageBox.warning(self,"安全确认","实车阶跃会让电机动作。请先架空车辆并勾选安全确认。") ;return
        self.samples.clear();self.running=True;self.started=time.monotonic();self.transport.command(self.cfg.get("target_command_key","target_rpm"),self.target.value());self.out.setPlainText("采集中...\n完成后给出本地规则建议；配置 DeepSeek Key 后可再请求 AI 建议。")
    def _stop(self):
        self.transport.command(self.cfg.get("target_command_key","target_rpm"),0.0);self.running=False
    def _build_sweep_box(self):
        box=QGroupBox("自动扫参（逐档下发参数并实测阶跃，自动评分排序）")
        layout=QVBoxLayout(box)
        row=QHBoxLayout()
        row.addWidget(QLabel("参数"))
        self.sweep_param=QComboBox()
        for label,key in (self.cfg.get("params",{}) or {}).items():
            self.sweep_param.addItem(str(label),str(key))
        row.addWidget(self.sweep_param)
        row.addWidget(QLabel("候选值"))
        self.sweep_values=QLineEdit("0.6,0.8,1.0,1.2")
        self.sweep_values.setToolTip("逗号分隔，按从小到大自动排序")
        row.addWidget(self.sweep_values,1)
        self.sweep_btn=QPushButton("开始扫参"); self.sweep_btn.setObjectName("primary"); self.sweep_btn.clicked.connect(self._sweep_start)
        self.sweep_stop=QPushButton("停止");self.sweep_stop.clicked.connect(self._sweep_stop)
        self.sweep_apply=QPushButton("应用最优参数");self.sweep_apply.setEnabled(False);self.sweep_apply.clicked.connect(self._sweep_apply_best)
        row.addWidget(self.sweep_btn);row.addWidget(self.sweep_stop);row.addWidget(self.sweep_apply)
        layout.addLayout(row)
        self.sweep_table=QTableWidget(0,6)
        self.sweep_table.setHorizontalHeaderLabels(["参数值","超调","上升时间","整定时间","稳态误差","评分"])
        self.sweep_table.setMaximumHeight(140)
        self.sweep_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.sweep_table)
        return box

    SWEEP_SETTLE_S=0.8

    def _sweep_start(self):
        if self.transport.kind!="sim" and not self.unlock.isChecked():
            QMessageBox.warning(self,"安全确认","扫参会连续发送阶跃目标让电机反复动作。请先架空车辆并勾选安全确认。");return
        key=str(self.sweep_param.currentData() or "")
        if not key:
            QMessageBox.warning(self,"自动扫参","车型 YAML 的 speed_lab.params 未配置参数映射。");return
        try:
            candidates=parse_candidates(self.sweep_values.text())
        except ValueError:
            QMessageBox.warning(self,"自动扫参","候选值格式不对，示例：0.6, 0.8, 1.0, 1.2");return
        if len(candidates)<2:
            QMessageBox.warning(self,"自动扫参","至少需要两个候选值才能对比。");return
        self.sweep_param_key=key
        self.sweep_original=self.transport.param_cache.get(key)
        self.sweep_candidates=candidates;self.sweep_idx=0;self.sweep_results=[]
        self.sweep_table.setRowCount(0)
        self.out.setPlainText(f"扫参开始：{key} ∈ {candidates}，每档采集 {self.seconds.value():.1f}s…")
        self.sweep_btn.setEnabled(False);self.sweep_apply.setEnabled(False)
        self.sweep_timer.start()
        self._sweep_next_candidate()

    def _sweep_next_candidate(self):
        value=self.sweep_candidates[self.sweep_idx]
        self.transport.set_param(self.sweep_param_key,value)
        self.sweep_samples=[]
        self.sweep_phase="settle"
        self.sweep_phase_until=time.monotonic()+self.SWEEP_SETTLE_S
        self.sweep_started=time.monotonic()

    def _sweep_tick(self):
        now=time.monotonic()
        if self.sweep_phase=="pause" and now>=self.sweep_phase_until:
            self._sweep_next_candidate()
        elif self.sweep_phase=="settle" and now>=self.sweep_phase_until:
            self.sweep_phase="collect"
            self.sweep_started=now
            self.sweep_samples=[]
            self.transport.command(self.cfg.get("target_command_key","target_rpm"),self.target.value())
        elif self.sweep_phase=="collect" and now>=self.sweep_started+self.seconds.value():
            self.transport.command(self.cfg.get("target_command_key","target_rpm"),0.0)
            self._sweep_eval()

    def _sweep_eval(self):
        base=self.sweep_samples[0]["t"] if self.sweep_samples else 0.0
        samples=[{"t":s["t"]-base,"target":s["target"],"actual":s["actual"]} for s in self.sweep_samples]
        m=response_metrics(samples)
        score=score_speed_metrics(m,self.cfg.get("score_weights"))
        value=self.sweep_candidates[self.sweep_idx]
        result={"value":value,"score":score,**m}
        self.sweep_results.append(result)
        r=self.sweep_table.rowCount();self.sweep_table.insertRow(r)
        cells=[f"{value:g}",f"{float(m.get('overshoot_pct',0)):.1f}%",
               ("--" if m.get("rise_time_s") is None else f"{m['rise_time_s']:.2f}s"),
               ("--" if m.get("settling_time_s") is None else f"{m['settling_time_s']:.2f}s"),
               f"{float(m.get('steady_error',0)):.2f}",f"{score:.1f}"]
        for c,text in enumerate(cells):self.sweep_table.setItem(r,c,QTableWidgetItem(text))
        self.sweep_idx+=1
        if self.sweep_idx<len(self.sweep_candidates):
            self.sweep_phase="pause";self.sweep_phase_until=time.monotonic()+self.SWEEP_SETTLE_S
        else:
            self._sweep_finish()

    def _sweep_finish(self):
        self.sweep_phase="idle";self.sweep_timer.stop()
        if self.sweep_original is not None:
            self.transport.set_param(self.sweep_param_key,self.sweep_original)
        best=pick_best(self.sweep_results)
        self.sweep_btn.setEnabled(True);self.sweep_apply.setEnabled(best is not None)
        lines=[f"扫参完成（{self.sweep_param_key}），原始值 {self.sweep_original} 已恢复。"]
        if best is not None:
            lines.append(f"最优：{self.sweep_param_key}={best['value']:g}（评分 {float(best['score']):.1f}，超调 {float(best.get('overshoot_pct',0)):.1f}%）")
        self.out.setPlainText("\n".join(lines))
        self.store.add("speed_sweep","速度环扫参",self.config.get("vehicle",{}).get("display_name",""),
                       parameters={self.sweep_param_key:list(self.sweep_candidates)},
                       metrics={"best":best or {}})

    def _sweep_stop(self):
        if self.sweep_phase=="idle":return
        self.transport.command(self.cfg.get("target_command_key","target_rpm"),0.0)
        if self.sweep_original is not None:
            self.transport.set_param(self.sweep_param_key,self.sweep_original)
        self.sweep_phase="idle";self.sweep_timer.stop()
        self.sweep_btn.setEnabled(True)
        self.out.appendPlainText("扫参已中止，目标已归零、原始参数已恢复。")

    def _sweep_apply_best(self):
        best=pick_best(self.sweep_results)
        if best is None:return
        self.transport.set_param(self.sweep_param_key,best["value"])
        self.out.appendPlainText(f"已下发最优参数 {self.sweep_param_key}={best['value']:g}（等待 ACK 回读确认）。")

    def _tel(self,d):
        now=self.bus.sample_time()
        if self.sweep_phase=="collect":
            tk=self.cfg.get("target_key","target_rpm");ak=self.cfg.get("actual_key","actual_rpm")
            self.sweep_samples.append({"t":now,"target":float(d.get(tk,self.target.value())),"actual":float(d.get(ak,0))})
        if not self.running:return
        now=max(0.0,now-self.started);tk=self.cfg.get("target_key","target_rpm");ak=self.cfg.get("actual_key","actual_rpm")
        self.samples.append({"t":now,"target":float(d.get(tk,self.target.value())),"actual":float(d.get(ak,0)),"output":float(d.get(self.cfg.get("output_key","motor_pwm"),0))})
    def _tick(self):
        if not self.running or time.monotonic()-self.started<self.seconds.value():return
        self.running=False; self.transport.command(self.cfg.get("target_command_key","target_rpm"),0.0)
        sm=list(self.samples);m=response_metrics(sm);score=score_speed_metrics(m,self.cfg.get("score_weights"));p=dict(self.transport.param_cache)
        ov=float(m.get("overshoot_pct",0));steady=float(m.get("steady_error",0))
        suggestions=rule_based_suggestions(m)
        lines=["阶跃分析完成"]+([f"注意：{m['reason']}，超调/上升/整定未计算"] if m.get("reason") else [])+[f"Score: {score:.2f}",f"Rise: {m.get('rise_time_s')} s",f"Overshoot: {ov:.2f}%",f"Settling: {m.get('settling_time_s')} s",f"Steady error: {steady:.2f}",f"RMSE: {float(m.get('rmse',0)):.2f}","","本地调参建议："]+["• "+x for x in suggestions]
        self.out.setPlainText("\n".join(lines))
        self.last_metrics={**m,"score":score}
        self.store.add("speed_step","速度环阶跃",self.config.get("vehicle",{}).get("display_name",""),parameters=p,metrics=self.last_metrics,samples=sm)
        self._record_validation()

    # ---------- AI 调参助手（DeepSeek） ----------
    def _build_llm_box(self):
        box=QGroupBox("AI 调参助手（DeepSeek）")
        layout=QVBoxLayout(box)
        row=QHBoxLayout()
        row.addWidget(QLabel("API Key"))
        self.key_edit=QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("sk-…，只保存在本机 QSettings")
        row.addWidget(self.key_edit,1)
        self.key_label=QLabel("未保存")
        row.addWidget(self.key_label)
        save=QPushButton("保存 Key");save.clicked.connect(self._save_key)
        clear=QPushButton("清除");clear.clicked.connect(self._clear_key)
        row.addWidget(save);row.addWidget(clear)
        layout.addLayout(row)
        row=QHBoxLayout()
        self.sysid_btn=QPushButton("系统辨识");self.sysid_btn.clicked.connect(self._sysid)
        row.addWidget(self.sysid_btn)
        row.addWidget(QLabel("用最近一次阶跃采样拟合 FOPDT 并给出 IMC / ZN 建议"),1)
        layout.addLayout(row)
        row=QHBoxLayout()
        self.llm_btn=QPushButton("请求 AI 建议");self.llm_btn.setObjectName("primary");self.llm_btn.clicked.connect(self._request_llm)
        self.llm_status=QLabel("空闲")
        self.llm_apply=QPushButton("应用全部建议");self.llm_apply.setEnabled(False);self.llm_apply.clicked.connect(self._apply_llm)
        row.addWidget(self.llm_btn);row.addWidget(self.llm_status,1);row.addWidget(self.llm_apply)
        layout.addLayout(row)
        self.llm_table=QTableWidget(0,5)
        self.llm_table.setHorizontalHeaderLabels(["参数","当前值","建议值","理由","状态"])
        self.llm_table.setMaximumHeight(140)
        self.llm_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.llm_table)
        return box

    def _stored_key(self):
        return str(self.settings.value(SETTINGS_KEY_API,"") or "")

    def _api_key(self):
        return resolve_api_key(self._stored_key())

    def _refresh_key_label(self):
        key=self._stored_key()
        if key:
            self.key_label.setText(f"已保存 (末 4 位 {key[-4:]})")
        elif resolve_api_key(None):
            self.key_label.setText("使用环境变量 DEEPSEEK_API_KEY")
        else:
            self.key_label.setText("未保存")

    def _save_key(self):
        key=self.key_edit.text().strip()
        if not key:
            QMessageBox.warning(self,"DeepSeek Key","请先输入 Key。");return
        self.settings.setValue(SETTINGS_KEY_API,key)
        self.key_edit.clear()
        self._refresh_key_label()

    def _clear_key(self):
        self.settings.remove(SETTINGS_KEY_API)
        self.key_edit.clear()
        self._refresh_key_label()

    def _sysid(self):
        sm=list(self.samples)
        if len(sm)<MIN_SAMPLES:
            self.out.appendPlainText(f"系统辨识：样本不足（{len(sm)} < {MIN_SAMPLES}），请先做一次阶跃分析。");return
        res=identify_and_tune(sm,"imc")
        model=res["model"]
        if model.get("reason") is not None:
            self.out.appendPlainText(f"系统辨识失败：{model['reason']}");return
        self.last_model={k:model[k] for k in ("K","tau","delay","fit_r2")}
        imc=res["gains"];imc_note=res["tuning"]["note"].replace("λ","lambda")
        zn=to_user_gains(tune_from_fopdt(model,"zn"))
        lines=["","系统辨识（FOPDT）：",
               f"K={model['K']:.3f} rpm/%  tau={model['tau']:.3f}s  延迟={model['delay']:.3f}s  拟合度 R²={model['fit_r2']:.4f}  (n={model['n']}, dt={model['dt']:.3f}s)",
               f"IMC 建议（{imc_note}）：kp={imc['kp']:.4f}  ki={imc['ki']:.4f}  kd={imc['kd']:.4f}",
               f"ZN 建议：kp={zn['kp']:.4f}  ki={zn['ki']:.4f}  kd={zn['kd']:.4f}"]
        if self.transport.kind!="sim":
            lines.append("提示：增益换算按内置控制器约定（controller_scale=8, ki_scale=8），实车请把结果当量级参考。")
        self.out.appendPlainText("\n".join(lines))

    def _make_llm_client(self):
        return DeepSeekClient(self._api_key() or "")

    def _param_keys(self):
        return [str(k) for k in (self.cfg.get("params",{}) or {}).values()]

    def _build_context(self):
        keys=self._param_keys()
        cache=self.transport.param_cache
        params={k:float(cache.get(k,0.0) or 0.0) for k in keys}
        history=[]
        for row in self.store.list("speed_step",limit=8):
            full=self.store.get(row["id"]) or {}
            history.append({"parameters":full.get("parameters",{}),"metrics":full.get("metrics",{})})
        return TuningContext(loop_name="speed",params=params,metrics=dict(self.last_metrics or {}),history=history,
                             bounds=bounds_from_vehicle(self.config,keys,params),
                             vehicle=str(self.config.get("vehicle",{}).get("display_name","")),
                             model=self.last_model,target=float(self.target.value()))

    def _show_local_rules(self,prefix):
        lines=[prefix]+["• "+x for x in rule_based_suggestions(self.last_metrics or {},self.target.value())]
        self.out.appendPlainText("\n".join(lines))

    def _request_llm(self):
        if self._llm_worker is not None and self._llm_worker.isRunning():
            return
        if not self.last_metrics:
            self.out.appendPlainText("请先做一次阶跃分析，再请求 AI 建议。");return
        if not self._param_keys():
            self.out.appendPlainText("车型 YAML 的 speed_lab.params 未配置参数映射。");return
        missing=self._missing_params()
        if missing:
            # 缓存缺项会被当作 0 交给模型并放宽幅度约束：先回读，拒绝本次请求
            for k in missing:self.transport.get_param(k)
            self.out.appendPlainText("参数缓存缺少 "+", ".join(missing)+"，已发出读取请求；请在参数页「读取全部」或稍后再请求 AI 建议。")
            self.llm_status.setText("请先读取参数");return
        key=self._api_key()
        if not key:
            self.llm_status.setText("未配置 DeepSeek Key，使用本地规则")
            self._show_local_rules("未配置 DeepSeek Key，使用本地规则：")
            return
        ctx=self._build_context()
        self.llm_status.setText("请求中…");self.llm_btn.setEnabled(False);self.llm_apply.setEnabled(False)
        self._finish_llm_worker()
        # 不挂在页面 parent 下：页面 deleteLater 时线程若仍在跑，Qt 会直接终止进程
        self._llm_worker=_LlmWorker(self._make_llm_client(),ctx,key)
        self._llm_worker.done.connect(self._on_llm_done)
        self._llm_worker.failed.connect(self._on_llm_failed)
        self._llm_worker.start()

    def _missing_params(self):
        cache=self.transport.param_cache
        return [k for k in self._param_keys() if cache.get(k) is None]

    def _on_llm_done(self,result):
        self.llm_btn.setEnabled(True)
        self.llm_result=result
        self._fill_llm_table(result.get("suggestions",[]))
        n=len(result.get("suggestions",[]))
        self.llm_status.setText(f"已收到 {n} 条建议（置信度 {float(result.get('confidence',0)):.2f}）")
        lines=[f"AI 建议 {n} 条，风险：{result.get('risk') or '无说明'}"]+["• "+w for w in result.get("warnings",[])]
        self.out.appendPlainText("\n".join(lines))
        self.llm_apply.setEnabled(n>0)

    def _on_llm_failed(self,message):
        self.llm_btn.setEnabled(True)
        self.llm_result=None
        self.llm_table.setRowCount(0)
        self.llm_status.setText("请求失败："+message)
        self._show_local_rules(f"AI 请求失败（{message}），回退本地规则：")

    def _fill_llm_table(self,suggestions):
        self.llm_table.setRowCount(0)
        for s in suggestions:
            r=self.llm_table.rowCount();self.llm_table.insertRow(r)
            cells=[str(s["key"]),f"{float(s['current']):g}",f"{float(s['value']):g}",str(s.get("reason","")),
                   ("已裁剪到安全范围" if s.get("clamped") else "正常")]
            for c,text in enumerate(cells):self.llm_table.setItem(r,c,QTableWidgetItem(text))

    def _apply_llm(self):
        result=self.llm_result or {}
        suggestions=result.get("suggestions",[])
        if not suggestions:return
        if not self.transport.connected:
            self.out.appendPlainText("尚未连接车辆，建议未应用。");return
        # 请求后若切车型/重连/改过参数，建议里的 current 已过期，不得再下发
        cache=self.transport.param_cache
        stale=[str(s["key"]) for s in suggestions if cache.get(str(s["key"])) is None or abs(float(cache[str(s["key"])])-float(s["current"]))>1e-9]
        if stale:
            self.llm_apply.setEnabled(False)
            self.out.appendPlainText("参数已变化（"+", ".join(stale)+"），请重新请求 AI 建议。");return
        if self.transport.kind!="sim":
            if not self.unlock.isChecked():
                QMessageBox.warning(self,"安全确认","应用 AI 建议会改变实车控制参数。请先架空车辆并勾选安全确认。");return
            rows="\n".join(f"{s['key']}: {float(s['current']):g} → {float(s['value']):g}" for s in suggestions)
            if QMessageBox.question(self,"应用 AI 建议到实车",f"将向实车下发以下参数：\n\n{rows}\n\n确定继续吗？")!=QMessageBox.StandardButton.Yes:
                return
        applied={str(s["key"]):float(s["value"]) for s in suggestions}
        for k,v in applied.items():
            self.transport.set_param(k,v)
        key=self._api_key()
        notes=redact("; ".join(f"{s['key']}: {s.get('reason','')}" for s in suggestions),key)
        rec_id=self.store.add("llm_suggestion","AI 调参建议",self.config.get("vehicle",{}).get("display_name",""),notes=notes,
                              parameters=applied,
                              metrics={"before":dict(self.last_metrics or {}),"risk":redact(str(result.get("risk","")),key),
                                       "confidence":float(result.get("confidence",0))})
        self.pending_validation={"id":rec_id,"parameters":applied}
        self.llm_apply.setEnabled(False)
        self.out.appendPlainText(f"已应用 {len(applied)} 条建议（记录 #{rec_id}），下一次阶跃分析结果将作为验证记录。")

    def _record_validation(self):
        pv=self.pending_validation
        if not pv:return
        self.pending_validation=None
        vid=self.store.add("llm_validation","AI 建议验证",self.config.get("vehicle",{}).get("display_name",""),
                           notes=f"验证建议记录 #{pv['id']}",parameters=pv["parameters"],metrics=dict(self.last_metrics or {}))
        self.out.appendPlainText(f"本次指标已作为建议 #{pv['id']} 的验证记录保存（#{vid}）。")
