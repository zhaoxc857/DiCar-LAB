from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QMainWindow, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QLineEdit, QSpinBox, QMessageBox, QFrame, QTreeWidget,
    QTreeWidgetItem, QScrollArea, QSizePolicy, QMenu, QToolButton, QDialog,
    QAbstractItemView,
)
from core.appearance import load_appearance, save_appearance, wallpaper_active
from core.config import list_vehicle_files, load_vehicle_config, validate_vehicle_config, vehicle_reference
from core.ports import list_serial_ports
from core.paths import app_settings
from core.slcan import BITRATES
from core.version import DISPLAY_VERSION, VERSION
from ui import theme as ui_theme
from ui.icons import icon
from ui.navigation import NavigationDelegate, PageSearch, PageStack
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
        self.settings = app_settings()
        self.appearance = load_appearance(self.settings)
        self.theme_name = str(self.settings.value("theme", "白色"))
        if self.theme_name not in ui_theme.TOKENS:
            self.theme_name = "白色"
        self.setWindowTitle(DISPLAY_VERSION)
        self.setMinimumSize(1024, 600)
        area = self.screen().availableGeometry()
        self.resize(min(1500, area.width() - 24), min(920, area.height() - 56))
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
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.accepted.connect(lambda: self.settings.setValue("onboarding/done", True))
        dialog.show()

    def _build(self):
        self.central_canvas = WallpaperCanvas(lambda: self.appearance)
        root = QHBoxLayout(self.central_canvas)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = self._build_sidebar()
        root.addWidget(self.sidebar)
        workspace = QVBoxLayout()
        workspace.setSpacing(0)
        root.addLayout(workspace, 1)
        title_row = self._build_title_row()
        workspace.addWidget(self._build_header())
        workspace.addLayout(title_row)
        self.page_scroll = QScrollArea()
        self.page_scroll.setObjectName("pageScroll")
        self.page_scroll.viewport().setObjectName("pageViewport")
        self.page_scroll.setWidgetResizable(True)
        self.page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.stack = PageStack()
        self.page_scroll.setWidget(self.stack)
        self.stack.setAutoFillBackground(False)
        workspace.addWidget(self.page_scroll, 1)
        self.setCentralWidget(self.central_canvas)
        self._search_key = QShortcut(QKeySequence("Ctrl+K"), self)
        self._search_key.activated.connect(self._focus_search)
        self._rebuild_pages()
        self._select_page(0)

    def _build_title_row(self):
        row = QHBoxLayout()
        row.setContentsMargins(20, 12, 16, 12)
        row.setSpacing(8)
        self.page_title = QLabel()
        self.page_title.setObjectName("pageTitle")
        self.page_desc = QLabel()
        self.page_desc.setObjectName("muted")
        self.page_desc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.page_title)
        row.addSpacing(4)
        row.addWidget(self.page_desc, 1)
        self.quick = QFrame()
        shortcuts = QHBoxLayout(self.quick)
        shortcuts.setContentsMargins(0, 0, 0, 0)
        shortcuts.setSpacing(2)
        for text, destination in [("速度", "Speed Lab"), ("航向", "Heading Lab"),
                                  ("示波器", "示波器"), ("弯道", "赛道工程")]:
            button = QPushButton(text)
            button.setObjectName("quiet")
            button.clicked.connect(lambda _=False, name=destination: self._open_page(name))
            shortcuts.addWidget(button)
        row.addWidget(self.quick)
        self.param_check = QLabel()
        row.addWidget(self.param_check)
        row.addSpacing(8)
        self.theme_combo = QComboBox()
        self.theme_combo.setAccessibleName("主题")
        self.theme_combo.addItems(["黑色", "白色"])
        self.theme_combo.setCurrentText(self.theme_name)
        self.theme_combo.currentTextChanged.connect(self._apply_theme)
        row.addWidget(self.theme_combo)
        self.guide_btn = QPushButton("引导")
        self.guide_btn.setToolTip("使用引导")
        self.guide_btn.clicked.connect(lambda: self.show_onboarding(force=True))
        self.appearance_btn = QPushButton("外观")
        self.appearance_btn.setToolTip("设置主题、背景图片与毛玻璃效果")
        self.appearance_btn.clicked.connect(self.show_appearance)
        for button in (self.guide_btn, self.appearance_btn):
            button.setObjectName("quiet")
            row.addWidget(button)
        return row

    def _build_header(self):
        top = QFrame()
        top.setObjectName("header")
        self.header_layout = QVBoxLayout(top)
        self.header_layout.setContentsMargins(18, 13, 18, 13)
        self.header_layout.setSpacing(8)
        row = self.connection_row = QHBoxLayout()
        self.header_layout.addLayout(row)
        row.setSpacing(8)
        self.vehicle_label = QLabel("车型")
        row.addWidget(self.vehicle_label)
        self.vehicle_combo = QComboBox()
        self.vehicle_combo.setAccessibleName("车型")
        self.vehicle_combo.setMinimumWidth(152)
        self.vehicle_combo.setMaximumWidth(290)
        self.vehicle_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.vehicle_files = list_vehicle_files()
        initial_path = str(self.config.get("_path", ""))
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
        row.addWidget(self.vehicle_combo, 2)
        self.vehicle_combo.view().setMinimumWidth(260)
        self.vehicle_combo.setToolTip(self.vehicle_combo.currentText())
        self.vehicle_combo.currentTextChanged.connect(self.vehicle_combo.setToolTip)

        self.mode_label = QLabel("连接方式")
        row.addWidget(self.mode_label)
        self.mode = QComboBox()
        self.mode.setAccessibleName("连接方式")
        self.mode.addItems(["仿真", "串口", "蓝牙串口", "BLE", "TCP", "CAN"])
        self.mode.setFixedWidth(100)
        row.addWidget(self.mode)
        self.fields = QFrame()
        inputs = QHBoxLayout(self.fields)
        inputs.setContentsMargins(0, 0, 0, 0)
        inputs.setSpacing(6)
        row.addWidget(self.fields)
        self.port = QLineEdit("COM3"); self.port.setPlaceholderText("COM3"); self.port.setFixedWidth(76); inputs.addWidget(self.port)
        self.port_menu_btn = QToolButton()
        self.port_menu_btn.setToolTip("扫描本机可用串口")
        self.port_menu_btn.setAccessibleName("扫描本机可用串口")
        port_menu = QMenu(self.port_menu_btn)
        port_menu.aboutToShow.connect(lambda: self._fill_port_menu(port_menu))
        self.port_menu_btn.setMenu(port_menu); self.port_menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        inputs.addWidget(self.port_menu_btn)
        self.baud = QComboBox(); self.baud.addItems(["9600", "115200", "230400", "460800", "921600"]); inputs.addWidget(self.baud)
        self.baud.setToolTip("串口波特率（CAN 模式下为 USB 适配器的串口速率）")
        self.can_rate = QComboBox()
        for bitrate in BITRATES:
            self.can_rate.addItem(f"{bitrate // 1000} kbit/s", bitrate)
        self.can_rate.setToolTip("实验性 SLCAN 总线速率 · 需要 DiCAR CAN 桥")
        inputs.addWidget(self.can_rate)
        self.host = QLineEdit("127.0.0.1"); self.host.setFixedWidth(148); inputs.addWidget(self.host)
        self.tcp_port = QSpinBox(); self.tcp_port.setRange(1,65535); self.tcp_port.setValue(9000); inputs.addWidget(self.tcp_port)
        self.fields.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.mode.currentTextChanged.connect(self._update_connection_fields)

        self.connect_btn = QPushButton("连接"); self.connect_btn.setObjectName("primary"); self.connect_btn.clicked.connect(self._connect); row.addWidget(self.connect_btn)
        self.disconnect_btn = QPushButton("断开"); self.disconnect_btn.clicked.connect(self._safe_disconnect); row.addWidget(self.disconnect_btn)
        self.connect_btn.setIcon(icon("连接", "#ffffff", 16))
        self.disconnect_btn.setEnabled(False)
        row.addStretch(1)
        self.status = QLabel("未连接")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setObjectName("statusIdle")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setMinimumWidth(76)
        self.status.setMaximumWidth(204)
        self.status.setFixedHeight(30)
        row.addWidget(self.status)
        self.estop = QPushButton(icon("急停", "#ffffff"), "急停")
        self.estop.setObjectName("danger")
        self.estop.clicked.connect(lambda: self.transport.command("emergency_stop", True))
        self.estop.setMinimumWidth(82)
        row.addWidget(self.estop)
        for widget in (self.connect_btn, self.disconnect_btn, self.estop, self.vehicle_combo,
                       self.mode, self.port, self.port_menu_btn, self.baud, self.can_rate,
                       self.host, self.tcp_port):
            widget.setFixedHeight(36)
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
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(208)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(12, 0, 10, 8)
        lay.setSpacing(6)
        brand = QHBoxLayout()
        brand.setContentsMargins(2, 13, 2, 10)
        brand.setSpacing(5)
        mark = QLabel()
        mark.setPixmap(icon("DiCAR", "", 32).pixmap(QSize(32, 32)))
        brand.addWidget(mark)
        title = self.brand_title = QLabel("DiCAR LAB")
        title.setObjectName("brandDiCAR")
        brand.addWidget(title)
        version = self.version_label = QLabel(f"v{VERSION}")
        version.setObjectName("version")
        brand.addWidget(version)
        brand.addStretch()
        lay.addLayout(brand)
        self.nav_search = PageSearch()
        self.nav_search.setAccessibleName("搜索功能")
        self.nav_search.setPlaceholderText("搜索功能    Ctrl+K")
        self.nav_search.setObjectName("navSearch")
        self.nav_search.addAction(icon("搜索", "#b0c2da"), QLineEdit.ActionPosition.LeadingPosition)
        self.nav_search.setClearButtonEnabled(True)
        lay.addWidget(self.nav_search)
        self.nav_empty = QLabel("没有匹配的功能")
        self.nav_empty.setObjectName("version")
        self.nav_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.nav_empty.hide()
        lay.addWidget(self.nav_empty)
        self.nav = QTreeWidget()
        self.nav.setObjectName("navigation")
        self.nav.setAccessibleName("功能导航")
        self.nav.setHeaderHidden(True)
        self.nav.setIndentation(0)
        self.nav.setRootIsDecorated(False)
        self.nav.setItemsExpandable(True)
        self.nav.setExpandsOnDoubleClick(False)
        self.nav.setMouseTracking(True)
        self.nav.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setCursor(Qt.CursorShape.PointingHandCursor)
        self._nav_groups = []
        self._nav_items = []
        self._expanded_before_search = []

        page_index = 0
        for group_name, pages in PAGE_DEFS:
            # 真正的分组节点：点击标题可展开/收起，页面作为其子节点。
            group = QTreeWidgetItem([group_name])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            group.setData(0, Qt.ItemDataRole.UserRole + 1, "group")
            self.nav.addTopLevelItem(group)
            self._nav_groups.append(group)

            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)

            for name, desc, cls in pages:
                item = QTreeWidgetItem([name])
                item.setData(0, Qt.ItemDataRole.UserRole, page_index)
                item.setData(0, Qt.ItemDataRole.UserRole + 1, "page")
                item.setToolTip(0, desc)
                group.addChild(item)
                self._nav_items.append(item)
                self.page_specs.append((name, desc, cls))
                page_index += 1

            group.setExpanded(True)

        self.nav.setItemDelegate(NavigationDelegate(self.nav, [spec[0] for spec in self.page_specs]))
        self.nav_search.textChanged.connect(self._filter_nav)
        self.nav_search.returnPressed.connect(self._jump_to_match)
        self.nav_search.cancelled.connect(self.nav.setFocus)
        self.nav.currentItemChanged.connect(self._nav_changed)
        self.nav.itemClicked.connect(self._nav_clicked)
        lay.addWidget(self.nav, 1)
        return side

    def _focus_search(self):
        self.nav_search.setFocus()
        self.nav_search.selectAll()

    def _filter_nav(self, text):
        query = text.strip().casefold()
        with QSignalBlocker(self.nav):
            if query and not self._expanded_before_search:
                self._expanded_before_search = [g.isExpanded() for g in self._nav_groups]
            for i, (name, desc, _) in enumerate(self.page_specs):
                self._nav_items[i].setHidden(query not in f"{name} {desc}".casefold())
            for i, group in enumerate(self._nav_groups):
                matches = any(item.parent() is group and not item.isHidden() for item in self._nav_items)
                group.setHidden(not matches)
                if query and matches:
                    group.setExpanded(True)
                elif not query and self._expanded_before_search:
                    group.setExpanded(self._expanded_before_search[i])
            self.nav_empty.setVisible(all(g.isHidden() for g in self._nav_groups))
            if not query:
                self._expanded_before_search.clear()
                self.nav.setCurrentItem(self._find_nav_page_item(self.stack.currentIndex()))

    def _jump_to_match(self):
        query = self.nav_search.text().strip().casefold()
        if not query:
            return
        candidates = [i for i, item in enumerate(self._nav_items) if not item.isHidden()]
        if candidates:
            idx = min(candidates, key=lambda i: query not in self.page_specs[i][0].casefold())
            self._select_page(idx)
            self.nav.setFocus()

    def _open_page(self, name):
        for i, spec in enumerate(self.page_specs):
            if spec[0] == name:
                self._select_page(i)
                return

    def _instantiate_page(self, cls):
        if cls is FirmwareFlashPage:
            from core.flash_backend import find_stm32flash

            return cls(
                self.config,
                transport=self.transport,
                flash_backend=find_stm32flash(),
            )
        if cls is OverviewPage:
            overview = cls(self.bus, self.config, transport=self.transport)
            overview.navigate.connect(self._open_page)
            return overview
        if cls in (ScopePage, PowerMonitor, TrackLab, MspAssistant):
            if cls is MspAssistant: return cls(self.config)
            return cls(self.bus, self.config)
        if cls is ProtocolMonitor:
            return cls(self.bus, self.transport)
        return cls(self.bus, self.transport, self.config)

    def _rebuild_pages(self):
        while self.stack.count():
            w = self.stack.widget(0)
            if w is None:
                break
            dispose = getattr(w, "dispose", None)
            if dispose: dispose()
            self.stack.removeWidget(w); w.deleteLater()
        for _, _, cls in self.page_specs:
            page = self._instantiate_page(cls)
            lay = page.layout()
            if lay is not None:
                lay.setContentsMargins(18, 0, 18, 16)
                lay.setSpacing(14 if cls is OverviewPage else ui_theme.MARGIN)
            self.stack.addWidget(page)

    def _nav_clicked(self, item, column):
        if item is None:
            return
        kind = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if kind == "group":
            item.setExpanded(not item.isExpanded())
        elif self.nav_search.text():
            self._select_page(item.data(0, Qt.ItemDataRole.UserRole))

    def _nav_changed(self, current, previous):
        if current is None:
            return
        idx = current.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(idx, int):
            self._select_page(idx)

    def _find_nav_page_item(self, idx):
        return self._nav_items[idx] if 0 <= idx < len(self._nav_items) else None

    def _select_page(self, idx):
        if idx < 0 or idx >= len(self.page_specs):
            return
        self.nav_search.clear()
        if self.stack.currentIndex() != idx:
            self.stack.setCurrentIndex(idx)
            self.page_scroll.verticalScrollBar().setValue(0)
            self.page_scroll.horizontalScrollBar().setValue(0)
        name, desc, _ = self.page_specs[idx]
        self.page_title.setText(name)
        self.page_desc.setText(desc)
        self.page_desc.setToolTip(desc)
        item = self._find_nav_page_item(idx)
        if item is not None:
            parent = item.parent()
            if parent is not None:
                parent.setExpanded(True)
            if self.nav.currentItem() is not item:
                with QSignalBlocker(self.nav):
                    self.nav.setCurrentItem(item)
            self.nav.scrollToItem(item)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "sidebar"):
            self.sidebar.setFixedWidth(184 if self.width() < 1230 else 208)
            self.quick.setVisible(self.width() >= 1270)
            self._adapt_header()

    def _adapt_header(self):
        mode = self.mode.currentText()
        has_fields = mode in ("串口", "蓝牙串口", "CAN", "TCP")
        compact = self.width() < 1230
        wrap = has_fields and self.width() < (1380 if mode == "CAN" else 1260)
        if getattr(self, "_brand_width", 0) != self.sidebar.width():
            self._brand_width = self.sidebar.width()
            available = self._brand_width - 63
            self.brand_title.setStyleSheet("")
            if self.brand_title.sizeHint().width() > available - 4:
                size = max(10, int(18 * (available - 4) / self.brand_title.sizeHint().width()))
                self.brand_title.setStyleSheet(f"font-size:{size}px")
            self.version_label.setVisible(
                not compact and self.brand_title.sizeHint().width() + self.version_label.sizeHint().width() + 6 <= available
            )
        self.status.setMaximumWidth(112 if compact or (has_fields and not wrap) else 204)
        self.fields.setVisible(has_fields)
        if wrap and self.connection_row.indexOf(self.fields) >= 0:
            self.connection_row.removeWidget(self.fields)
            self.header_layout.addWidget(self.fields, 0, Qt.AlignmentFlag.AlignLeft)
        elif not wrap and self.header_layout.indexOf(self.fields) >= 0:
            self.header_layout.removeWidget(self.fields)
            self.connection_row.insertWidget(4, self.fields)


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
        for overview in self.findChildren(OverviewPage):
            overview.recolor()
        palette = ui_theme.tokens(theme_name)
        for button in (self.appearance_btn, self.guide_btn):
            button.setIcon(icon(button.text(), palette["muted"], 16))
        self.port_menu_btn.setIcon(icon("搜索", palette["muted"], 15))
        for button in self.findChildren(QPushButton):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_parameter_check(self.config)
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
            self._restore_vehicle_selection()
            QMessageBox.warning(self, "车型配置读取失败", str(e))
            return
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
        self.settings.setValue("vehicle/last", vehicle_reference(path))
        if self.transport.kind is not None:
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

    def _apply_vehicle_defaults(self, cfg):
        t = cfg.get("transport", {})
        typ = str(t.get("type", "serial")).lower()
        mode_map = {"sim":"仿真", "serial":"串口", "bluetooth_serial":"蓝牙串口", "ble":"BLE", "tcp":"TCP", "can":"CAN"}
        self.can_rate.setCurrentIndex(self.can_rate.findData(t.get("bitrate", 500000)))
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
        self._adapt_header()
        serial = mode in ("串口", "蓝牙串口", "CAN")
        self.port_menu_btn.setVisible(serial)
        self.can_rate.setVisible(mode == "CAN")
        tcp = mode == "TCP"
        self.port.setVisible(serial); self.baud.setVisible(serial)
        self.host.setVisible(tcp); self.tcp_port.setVisible(tcp)

    def _connect(self):
        try:
            mode = self.mode.currentText()
            if mode == "仿真": self.transport.connect_sim()
            elif mode == "CAN":
                self.transport.connect_can(self.port.text().strip(), self.can_rate.currentData(), int(self.baud.currentText()))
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
        self._set_status(text, "statusGood" if ok else "statusIdle")
        self.connect_btn.setText("已连接" if ok else "连接")
        self.connect_btn.setIcon(icon("连接", "#ffffff" if not ok else ui_theme.tokens(self.theme_name)["accent_disabled_text"], 16))
        self.connect_btn.setEnabled(not ok)
        self.mode.setEnabled(not ok)
        self.fields.setEnabled(not ok)
        self.disconnect_btn.setEnabled(ok or self.transport.kind is not None)

    def _set_status(self, text, style):
        self.status.setObjectName(style)
        self.status.setToolTip(text)
        self.status.setAccessibleName(text)
        self.status.setText("通信错误" if style == "statusBad" else text)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _on_event(self, typ, data):
        if typ == "transport_error":
            self._set_status("通信错误 · " + str(data.get("message", "")), "statusBad")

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
