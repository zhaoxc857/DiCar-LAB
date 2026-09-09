from PySide6.QtCore import Qt, QSettings, QTimer
from PySide6.QtWidgets import (
    QMainWindow, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QLineEdit, QSpinBox, QMessageBox, QFrame, QTreeWidget,
    QTreeWidgetItem, QStackedWidget, QSplitter, QMenu, QToolButton, QDialog
)
from core.appearance import load_appearance, save_appearance, wallpaper_active
from core.config import list_vehicle_files, load_vehicle_config, validate_vehicle_config
from core.ports import list_serial_ports
from core.version import DISPLAY_VERSION, VERSION
from ui import theme as ui_theme
from ui.appearance_dialog import AppearanceDialog
from ui.overview import OverviewPage
from ui.scope import ScopePage
from ui.speed_lab import SpeedLab
from ui.heading_lab import HeadingLab
from ui.custom_loop import CustomLoopLab
from ui.ble_dialog import BleConnectDialog
from ui.power_monitor import PowerMonitor
from ui.motor_lab import MotorLab
from ui.parameters import ParametersPage
from ui.track_lab import TrackLab
from ui.profile_manager import ProfileManager
from ui.protocol_monitor import ProtocolMonitor
from ui.msp_assistant import MspAssistant
from ui.ai_tuner import AITunerPage
from ui.chassis_debug import ChassisDebugPage
from ui.chassis_motion import ChassisMotionPage
from ui.experiment_history import ExperimentHistoryPage
from ui.diagnostics import DiagnosticsPage
from ui.firmware_flash import FirmwareFlashPage
from ui.replay import ReplayPage
from ui.share import SharePage
from ui.missions import MissionsPage
from ui.qc_checklist import QcChecklistPage
from ui.onboarding import OnboardingDialog
from ui.wallpaper import WallpaperCanvas
from ui.theme import apply_plot_theme, make_ikun_icon



PAGE_DEFS = [
    ("实时调试", [
        ("总览", "车辆关键状态", OverviewPage),
        ("示波器", "多通道实时曲线与 A/B 游标", ScopePage),
        ("Speed Lab", "速度环在线调参", SpeedLab),
        ("Heading Lab", "航向外环 + 角速度内环", HeadingLab),
        ("自定义环", "任意 PID 环字段映射", CustomLoopLab),
        ("复盘回放", "录制遥测会话并整机回放复盘", ReplayPage),
        ("仿真闯关", "在仿真车上完成调参练习关卡", MissionsPage),
        ("赛道分享", "手机浏览器实时查看遥测（只读）", SharePage),
    ]),
    ("车辆实验", [
        ("AI 调参", "本地规则分析、阶跃测试与自动扫参", AITunerPage),
        ("电源监控", "ADC、电池电压与电流", PowerMonitor),
        ("单电机实验", "单轮 PWM / RPM / 编码器", MotorLab),
        ("底盘调试", "多电机与 IMU 检查", ChassisDebugPage),
        ("麦轮运动", "全向底盘 Vx/Vy/Wz 目标 vs 实际 + PID", ChassisMotionPage),
        ("下线检查", "整车交付检查单与 HTML 报告", QcChecklistPage),
    ]),
    ("参数与赛道", [
        ("全部参数", "统一读写 MCU 参数", ParametersPage),
        ("参数方案", "保存与恢复整车参数", ProfileManager),
        ("赛道工程", "圈速、入弯/出弯、轨迹重建与弯道事件分析", TrackLab),
        ("实验档案", "历史实验与曲线比较", ExperimentHistoryPage),
    ]),
    ("工具", [
        ("系统诊断", "通信和车辆状态诊断", DiagnosticsPage),
        ("协议监视器", "查看 TX / RX 原始报文", ProtocolMonitor),
        ("MSP 适配", "MSPM0 / MSP430 接入帮助", MspAssistant),
        ("固件烧录", "安全校验、烧录、版本库与写后验证", FirmwareFlashPage),
    ]),
]


class MainWindow(QMainWindow):
    def __init__(self, bus, transport, config):
        super().__init__()
        self.bus = bus; self.transport = transport; self.config = config
        self.page_specs = []
        self.settings = QSettings("DiCAR", "DiCAR LAB")
        self.appearance = load_appearance(self.settings)
        self.theme_name = self.settings.value("theme", "白色")
        if self.theme_name not in ui_theme.TOKENS:
            self.theme_name = "白色"
        self.setWindowTitle(DISPLAY_VERSION)
        self.setMinimumSize(1180, 760)
        self.resize(1500, 900)
        self.setStyleSheet(self._current_qss())
        self.setWindowIcon(make_ikun_icon(self.theme_name))
        self._build()
        self._apply_theme(self.theme_name, persist=False)
        self.bus.connection.connect(self._on_connection)
        self.bus.event.connect(self._on_event)
        if not self.settings.value("onboarding/done", False) in (True, "true"):
            QTimer.singleShot(300, lambda: self.show_onboarding(force=False))

    def show_onboarding(self, force=False):
        """首次运行自动弹一次（非阻塞 show）；此后可随时从顶栏「引导」重开。"""
        import os

        if os.environ.get("DICAR_SMOKE_TEST") == "1" and not force:
            return
        dialog = OnboardingDialog(goto_page=self._select_page, parent=self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.accepted.connect(lambda: self.settings.setValue("onboarding/done", True))
        dialog.show()

    def _build(self):
        central = WallpaperCanvas(lambda: self.appearance); self.central_canvas = central; root = QVBoxLayout(central)
        root.setContentsMargins(10, 10, 10, 10); root.setSpacing(8)
        root.addWidget(self._build_header())

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_sidebar())
        self.content_wrap = QFrame(); self.content_wrap.setObjectName("panel")
        cl = QVBoxLayout(self.content_wrap); cl.setContentsMargins(10, 8, 10, 10); cl.setSpacing(7)
        title_row = QHBoxLayout()
        self.page_title = QLabel("总览"); self.page_title.setObjectName("pageTitle")
        self.page_desc = QLabel("车辆关键状态"); self.page_desc.setObjectName("muted")
        title_row.addWidget(self.page_title); title_row.addSpacing(8); title_row.addWidget(self.page_desc); title_row.addStretch(1)
        cl.addLayout(title_row)
        self.stack = QStackedWidget(); cl.addWidget(self.stack, 1)
        split.addWidget(self.content_wrap); split.setSizes([220, 1250]); split.setStretchFactor(1, 1)
        root.addWidget(split, 1)
        self.setCentralWidget(central)
        self._rebuild_pages()
        self._select_page(0)

    def _build_header(self):
        top = QFrame(); top.setObjectName("header")
        outer = QVBoxLayout(top); outer.setContentsMargins(13, 10, 13, 10); outer.setSpacing(8)
        row1 = QHBoxLayout()
        brand = QVBoxLayout(); brand.setSpacing(0)
        title = QLabel("DiCAR"); title.setObjectName("brandDiCAR")
        sub = QLabel(f"CAR LAB · v{VERSION} · Unified Vehicle Tuning Workbench"); sub.setObjectName("subtitle")
        brand.addWidget(title); brand.addWidget(sub)
        row1.addLayout(brand); row1.addStretch(1)
        row1.addWidget(QLabel("主题"))
        self.theme_combo = QComboBox(); self.theme_combo.addItems(["黑色", "白色"]); self.theme_combo.setFixedWidth(82)
        self.theme_combo.blockSignals(True); self.theme_combo.setCurrentText(self.theme_name); self.theme_combo.blockSignals(False)
        self.theme_combo.currentTextChanged.connect(self._apply_theme)
        row1.addWidget(self.theme_combo)
        self.status = QLabel("未连接"); self.status.setObjectName("statusBad"); row1.addWidget(self.status)
        quick = QLabel("调车工作区")
        quick.setObjectName("muted")
        row1.addWidget(quick)
        for text, idx in [("速度", 2), ("航向", 3), ("示波器", 1), ("弯道", 16)]:
            b=QPushButton(text); b.setFixedHeight(28)
            b.clicked.connect(lambda _=False,i=idx:self._select_page(i))
            row1.addWidget(b)
        self.param_check = QLabel("参数检查：OK"); self.param_check.setObjectName("muted"); row1.addWidget(self.param_check)
        guide_btn = QPushButton("引导"); guide_btn.setFixedHeight(28); guide_btn.setToolTip("使用引导：新手指路四步")
        guide_btn.clicked.connect(lambda: self.show_onboarding(force=True))
        row1.addWidget(guide_btn)
        appearance_btn = QPushButton("🎨 外观"); appearance_btn.setFixedHeight(28); appearance_btn.setToolTip("主题、背景图片与毛玻璃效果")
        appearance_btn.clicked.connect(self.show_appearance)
        row1.addWidget(appearance_btn)
        outer.addLayout(row1)

        row = QHBoxLayout(); row.setSpacing(7)
        row.addWidget(QLabel("车型"))
        self.vehicle_combo = QComboBox(); self.vehicle_combo.setMinimumWidth(250)
        self.vehicle_files = list_vehicle_files()
        initial_path = str(self.config.get("_path", ""))
        last_vehicle = str(self.settings.value("vehicle/last", "") or "")
        if last_vehicle in [str(p) for p in self.vehicle_files]:
            initial_path = last_vehicle
        initial_index = 0
        for i, p in enumerate(self.vehicle_files):
            try:
                c = load_vehicle_config(p); name = c.get("vehicle", {}).get("display_name", p.stem)
            except Exception:
                name = p.stem
            self.vehicle_combo.addItem(name, str(p))
            if str(p) == initial_path: initial_index = i
        self.vehicle_combo.setCurrentIndex(initial_index)
        self.vehicle_combo.currentIndexChanged.connect(self._vehicle_changed)
        row.addWidget(self.vehicle_combo)

        row.addSpacing(8); row.addWidget(QLabel("连接方式"))
        self.mode = QComboBox(); self.mode.addItems(["仿真", "串口", "蓝牙串口", "BLE", "TCP"]); self.mode.setFixedWidth(115)
        row.addWidget(self.mode)
        self.port = QLineEdit("COM3"); self.port.setPlaceholderText("COM3"); self.port.setFixedWidth(78); row.addWidget(self.port)
        self.port_menu_btn = QToolButton(); self.port_menu_btn.setText("▾"); self.port_menu_btn.setToolTip("扫描本机可用串口")
        port_menu = QMenu(self.port_menu_btn)
        port_menu.aboutToShow.connect(lambda: self._fill_port_menu(port_menu))
        self.port_menu_btn.setMenu(port_menu); self.port_menu_btn.setPopupMode(QToolButton.InstantPopup)
        row.addWidget(self.port_menu_btn)
        self.baud = QComboBox(); self.baud.addItems(["9600", "115200", "230400", "460800", "921600"]); self.baud.setFixedWidth(100); row.addWidget(self.baud)
        self.host = QLineEdit("127.0.0.1"); self.host.setFixedWidth(105); row.addWidget(self.host)
        self.tcp_port = QSpinBox(); self.tcp_port.setRange(1,65535); self.tcp_port.setValue(9000); self.tcp_port.setFixedWidth(78); row.addWidget(self.tcp_port)
        self.mode.currentTextChanged.connect(self._update_connection_fields)

        self.connect_btn = QPushButton("连接"); self.connect_btn.setObjectName("primary"); self.connect_btn.clicked.connect(self._connect); row.addWidget(self.connect_btn)
        self.disconnect_btn = QPushButton("断开"); self.disconnect_btn.clicked.connect(self._safe_disconnect); row.addWidget(self.disconnect_btn)
        self.estop = QPushButton("急停"); self.estop.setObjectName("danger"); self.estop.clicked.connect(lambda:self.transport.command("emergency_stop", True)); row.addWidget(self.estop)
        row.addStretch(1)
        self.vehicle_hint = QLabel(""); self.vehicle_hint.setObjectName("muted"); row.addWidget(self.vehicle_hint)
        outer.addLayout(row)
        self._apply_vehicle_defaults(self.config)
        self._update_parameter_check(self.config)
        self._update_connection_fields(self.mode.currentText())
        return top

    def _fill_port_menu(self, menu):
        menu.clear()
        ports = list_serial_ports()
        if not ports:
            action = menu.addAction("未发现串口设备"); action.setEnabled(False); return
        for device in ports:
            menu.addAction(device, lambda d=device: self.port.setText(d))

    def _build_sidebar(self):
        side = QFrame(); side.setObjectName("sidebar"); side.setMinimumWidth(205); side.setMaximumWidth(270)
        lay = QVBoxLayout(side); lay.setContentsMargins(6, 8, 6, 8)
        self.nav = QTreeWidget()
        self.nav.setHeaderHidden(True)
        self.nav.setIndentation(16)
        self.nav.setRootIsDecorated(True)
        self.nav.setItemsExpandable(True)
        self.nav.setExpandsOnDoubleClick(False)

        page_index = 0
        for group_name, pages in PAGE_DEFS:
            # 真正的分组节点：点击标题可展开/收起，页面作为其子节点。
            group = QTreeWidgetItem([group_name])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            group.setData(0, Qt.ItemDataRole.UserRole + 1, "group")
            self.nav.addTopLevelItem(group)

            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)

            for name, desc, cls in pages:
                item = QTreeWidgetItem([name])
                item.setData(0, Qt.ItemDataRole.UserRole, page_index)
                item.setData(0, Qt.ItemDataRole.UserRole + 1, "page")
                item.setToolTip(0, desc)
                group.addChild(item)
                self.page_specs.append((name, desc, cls))
                page_index += 1

            group.setExpanded(True)

        self.nav.currentItemChanged.connect(self._nav_changed)
        self.nav.itemClicked.connect(self._nav_clicked)
        lay.addWidget(self.nav, 1)
        foot = QLabel("点击分类可展开/收起；点击具体功能进入页面。车型切换会重新加载字段映射。")
        foot.setObjectName("muted"); foot.setWordWrap(True); lay.addWidget(foot)
        return side

    def _instantiate_page(self, cls):
        if cls is FirmwareFlashPage:
            from core.flash_backend import find_stm32flash

            return cls(
                self.config,
                transport=self.transport,
                flash_backend=find_stm32flash(),
            )
        if cls is OverviewPage:
            return cls(self.bus, self.config, transport=self.transport)
        if cls in (ScopePage, PowerMonitor, TrackLab, MspAssistant):
            if cls is MspAssistant: return cls(self.config)
            return cls(self.bus, self.config)
        if cls is ProtocolMonitor:
            return cls(self.bus, self.transport)
        return cls(self.bus, self.transport, self.config)

    def _rebuild_pages(self):
        while self.stack.count():
            w = self.stack.widget(0); dispose = getattr(w, "dispose", None)
            if dispose: dispose()
            self.stack.removeWidget(w); w.deleteLater()
        for _, _, cls in self.page_specs:
            page = self._instantiate_page(cls)
            lay = page.layout()
            if lay is not None:
                # 统一全部页面的根边距/间距节奏（10px），页面内部布局不受影响
                lay.setContentsMargins(*(ui_theme.MARGIN,) * 4)
                lay.setSpacing(ui_theme.MARGIN)
            self.stack.addWidget(page)

    def _nav_clicked(self, item, column):
        if item is None:
            return
        kind = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if kind == "group":
            item.setExpanded(not item.isExpanded())

    def _nav_changed(self, current, previous):
        if current is None:
            return
        idx = current.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(idx, int):
            self._select_page(idx)

    def _find_nav_page_item(self, idx):
        for i in range(self.nav.topLevelItemCount()):
            group = self.nav.topLevelItem(i)
            for j in range(group.childCount()):
                item = group.child(j)
                if item.data(0, Qt.ItemDataRole.UserRole) == idx:
                    return item
        return None

    def _select_page(self, idx):
        if idx < 0 or idx >= len(self.page_specs):
            return
        self.stack.setCurrentIndex(idx)
        name, desc, _ = self.page_specs[idx]
        self.page_title.setText(name)
        self.page_desc.setText(desc)
        item = self._find_nav_page_item(idx)
        if item is not None:
            parent = item.parent()
            if parent is not None:
                parent.setExpanded(True)
            if self.nav.currentItem() is not item:
                self.nav.setCurrentItem(item)


    def _current_qss(self):
        """按主题 + 外观（壁纸/面板不透明度）生成整窗样式表。"""
        return ui_theme.build_qss(
            self.theme_name,
            wallpaper=wallpaper_active(self.appearance),
            panel_opacity=self.appearance.get("panel_opacity", 78),
        )

    def _apply_theme(self, theme_name, persist=True):
        if theme_name not in ui_theme.TOKENS:
            theme_name = "白色"
        self.theme_name = theme_name
        self.setStyleSheet(self._current_qss())
        self.setWindowIcon(make_ikun_icon(theme_name))
        apply_plot_theme(self, theme_name)
        if hasattr(self, "theme_combo") and self.theme_combo.currentText() != theme_name:
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentText(theme_name)
            self.theme_combo.blockSignals(False)
        if persist:
            self.settings.setValue("theme", theme_name)

    def _on_dialog_theme(self, name):
        self._apply_theme(name, persist=False)

    def _on_dialog_appearance(self, appearance, persist):
        self.appearance = dict(appearance)
        if persist:
            save_appearance(self.settings, self.appearance)
        # 重新生成 QSS（壁纸模式/透明度变化）并刷新画布与图表底色
        self._apply_theme(self.theme_name, persist=False)

    def show_appearance(self):
        dialog = AppearanceDialog(
            self.theme_name, self.appearance,
            self._on_dialog_theme, self._on_dialog_appearance, self,
        )
        dialog.exec()
        if dialog.result() == QDialog.DialogCode.Accepted:
            self._apply_theme(self.theme_name, persist=True)

    def _vehicle_changed(self, index):
        path = self.vehicle_combo.currentData()
        if not path: return
        try:
            cfg = load_vehicle_config(path)
        except Exception as e:
            QMessageBox.warning(self, "车型配置读取失败", str(e)); return
        config_errors = [x for x in validate_vehicle_config(cfg)
                         if x.get("severity") == "error"]
        if config_errors:
            # P2-4 fail-closed：错误配置上运行真实运动/烧录有物理风险，
            # 阻止切换并要求先修配置（header 红字会同步显示详情）。
            QMessageBox.warning(
                self, "车型配置错误",
                "该车型配置存在错误，已阻止切换（避免在损坏配置上运行）：\n\n"
                + "\n".join(x["message"] for x in config_errors[:8]))
            self._restore_vehicle_selection()
            return
        if not self._prepare_to_stop("切换车型"):
            # 用户取消：还原车型选择，不销毁当前页面
            self._restore_vehicle_selection()
            return
        self.settings.setValue("vehicle/last", str(path))
        if self.transport.connected:
            self.transport.disconnect()
        # 切换车型：旧车型的参数缓存与待发队列不得带入新车型
        self.transport.reset_param_state()
        self.config = cfg; self.transport.config = cfg
        self._apply_vehicle_defaults(cfg)
        self._update_parameter_check(cfg)
        current = self.stack.currentIndex() if hasattr(self, "stack") else 0
        if hasattr(self, "stack"):
            self._rebuild_pages(); self._select_page(max(0,current))
            self._apply_theme(self.theme_name, persist=False)
        self.vehicle_hint.setText(cfg.get("vehicle",{}).get("type", ""))

    def _apply_vehicle_defaults(self, cfg):
        t = cfg.get("transport", {})
        typ = str(t.get("type", "serial")).lower()
        mode_map = {"sim":"仿真", "serial":"串口", "bluetooth_serial":"蓝牙串口", "ble":"BLE", "tcp":"TCP"}
        if hasattr(self, "mode"): self.mode.setCurrentText(mode_map.get(typ, "串口"))
        if hasattr(self, "port"): self.port.setText(str(t.get("port", "COM3")))
        if hasattr(self, "baud"):
            baud = str(t.get("baudrate", 115200))
            if self.baud.findText(baud) < 0: self.baud.addItem(baud)
            self.baud.setCurrentText(baud)
        if hasattr(self, "host"): self.host.setText(str(t.get("host", "127.0.0.1")))
        if hasattr(self, "tcp_port"): self.tcp_port.setValue(int(t.get("tcp_port", t.get("port_number", 9000))))

    def _update_parameter_check(self, cfg):
        issues=validate_vehicle_config(cfg)
        errors=[x for x in issues if x.get("severity")=="error"]
        if errors:
            self.param_check.setText(f"参数检查：{len(errors)} 个错误")
            self.param_check.setToolTip("\n".join(x["message"] for x in errors))
            self.param_check.setStyleSheet(f"color:{ui_theme.state_color('bad')};font-weight:700;")
        elif issues:
            self.param_check.setText(f"参数检查：{len(issues)} 条提示")
            self.param_check.setToolTip("\n".join(x["message"] for x in issues))
            self.param_check.setStyleSheet(f"color:{ui_theme.state_color('warn')};font-weight:700;")
        else:
            self.param_check.setText("参数检查：OK")
            self.param_check.setToolTip("未发现明显 key 冲突。")
            self.param_check.setStyleSheet(f"color:{ui_theme.state_color('ok')};font-weight:700;")

    def _update_connection_fields(self, mode):
        serial = mode in ("串口", "蓝牙串口")
        tcp = mode == "TCP"
        self.port.setVisible(serial); self.baud.setVisible(serial)
        self.host.setVisible(tcp); self.tcp_port.setVisible(tcp)

    def _connect(self):
        try:
            mode = self.mode.currentText()
            if mode == "仿真": self.transport.connect_sim()
            elif mode == "串口": self.transport.connect_serial(self.port.text().strip(), int(self.baud.currentText()), label="串口")
            elif mode == "蓝牙串口": self.transport.connect_serial(self.port.text().strip(), int(self.baud.currentText()), label="蓝牙串口")
            elif mode == "BLE":
                defaults = dict(self.config.get("ble", {}))
                for key in ("address", "write_uuid", "notify_uuid"):
                    saved = str(self.settings.value(f"ble/last_{key}", "") or "")
                    if saved:
                        defaults[key] = saved
                dlg = BleConnectDialog(self.transport, defaults, self)
                if not dlg.exec(): return
                v = dlg.values()
                for key in ("address", "write_uuid", "notify_uuid"):
                    if v.get(key):
                        self.settings.setValue(f"ble/last_{key}", str(v[key]))
                self.transport.connect_ble(v["address"], v["write_uuid"], v["notify_uuid"], v["auto_reconnect"])
            else: self.transport.connect_tcp(self.host.text().strip(), self.tcp_port.value())
        except Exception as e:
            QMessageBox.critical(self, "连接失败", str(e))

    def _on_connection(self, ok, text):
        self.status.setText(text); self.status.setObjectName("statusGood" if ok else "statusBad")
        self.status.style().unpolish(self.status); self.status.style().polish(self.status)
        self.connect_btn.setText("已连接" if ok else "连接")

    def _on_event(self, typ, data):
        if typ == "transport_error":
            self.status.setText("通信错误: " + str(data.get("message", ""))); self.status.setObjectName("statusBad")
            self.status.style().unpolish(self.status); self.status.style().polish(self.status)

    def _restore_vehicle_selection(self):
        """把车型下拉还原到当前生效配置（切换被取消/拒绝时）。"""
        old = str(self.config.get("_path", ""))
        self.vehicle_combo.blockSignals(True)
        for i in range(self.vehicle_combo.count()):
            if str(self.vehicle_combo.itemData(i)) == old:
                self.vehicle_combo.setCurrentIndex(i)
                break
        self.vehicle_combo.blockSignals(False)

    # -- P0-2 安全收口：切车型 / 断开 / 关窗前统一急停 -------------------

    def _busy_pages(self):
        """当前处于「运动任务进行中」的页面（实现了 is_busy()）。"""
        busy = []
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            is_busy = getattr(w, "is_busy", None)
            if callable(is_busy) and is_busy():
                busy.append(w)
        return busy

    def _prepare_to_stop(self, action_label):
        """运动任务进行中要执行切车型/断开/关窗：先确认并安全停止。

        仿真车无物理风险，直接 dispose 不打扰；实车有进行中运动时弹确认，
        同意后先对忙碌页面逐一 dispose()（各自发急停）再放行。
        """
        if self.transport.kind == "sim":
            for w in self._busy_pages():
                dispose = getattr(w, "dispose", None)
                if callable(dispose):
                    dispose()
            return True
        busy = self._busy_pages()
        if not busy:
            return True
        answer = QMessageBox.question(
            self,
            "安全确认",
            f"有运动任务正在进行（{action_label}）。\n\n"
            f"继续将先发送急停再执行操作。确定继续吗？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        for w in busy:
            dispose = getattr(w, "dispose", None)
            if callable(dispose):
                dispose()
        return True

    def _safe_disconnect(self):
        """断开连接前先安全停止进行中的运动任务。"""
        if not self._prepare_to_stop("断开连接"):
            return
        self.transport.disconnect()

    def closeEvent(self, event):
        if not self._prepare_to_stop("关闭窗口"):
            event.ignore()
            return
        super().closeEvent(event)
