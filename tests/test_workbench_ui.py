"""Regression checks for the desktop interface with isolated settings and no hardware."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "CAR_LAB"))

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.bus import DataBus
from core.config import load_vehicle_config
from core.protocol import JsonLineProtocol
from core.transport import TransportManager
from ui.main_window import MainWindow
from ui.overview import OverviewPage
from ui.parameters import ParametersPage


class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = patch.dict(os.environ, DICAR_SMOKE_TEST="1", DICAR_TEST_DATA=tmp.name)
        settings.start()
        self.addCleanup(settings.stop)
        self.cfg = load_vehicle_config()
        self.bus = DataBus()
        self.link = TransportManager(self.bus, JsonLineProtocol(self.bus), self.cfg)
        self.addCleanup(self.link.shutdown)

    def widget(self, page):
        self.addCleanup(self.dispose, page)
        page.show()
        self.app.processEvents()
        return page

    def dispose(self, page):
        page.close()
        page.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_search_keyboard_jump_and_no_results_keep_active_page(self):
        win = self.widget(MainWindow(self.bus, self.link, self.cfg))
        win.nav.topLevelItem(3).setExpanded(False)
        QTest.keyClick(win, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(win.nav_search.hasFocus())
        win.nav_search.setText("  tX / Rx  ")
        self.assertEqual(0, win.stack.currentIndex())
        self.assertFalse(win._find_nav_page_item(19).isHidden())
        self.assertTrue(win._find_nav_page_item(0).isHidden())
        QTest.keyClick(win.nav_search, Qt.Key.Key_Return)
        self.assertEqual("协议监视器", win.page_title.text())
        self.assertEqual("", win.nav_search.text())
        self.assertTrue(win.nav.topLevelItem(3).isExpanded())
        win.nav_search.setText("xxxx无匹配")
        self.assertTrue(win.nav_empty.isVisible())
        QTest.keyClick(win.nav_search, Qt.Key.Key_Return)
        self.assertEqual(19, win.stack.currentIndex())
        QTest.keyClick(win.nav_search, Qt.Key.Key_Escape)
        self.assertFalse(win.nav_empty.isVisible())
        self.assertIs(win.nav.currentItem(), win._find_nav_page_item(19))
        win.nav_search.setText("速度")
        win._select_page(16)
        self.assertEqual("赛道工程", win.page_title.text())
        self.assertFalse(win._find_nav_page_item(16).isHidden())

    def test_small_window_header_remains_accessible_and_pages_scroll_independently(self):
        win = self.widget(MainWindow(self.bus, self.link, self.cfg))
        win.resize(1100, 640)
        win.mode.setCurrentText("CAN")
        win._on_event("transport_error", {"message": "连接失败" * 80})
        for index in (21, 16, 0):
            win._select_page(index)
            self.app.processEvents()
            self.assertEqual((1100, 640), win.size().toTuple())
            self.assertIn("连接失败", win.status.toolTip())
            for widget in (win.estop, win.connect_btn, win.can_rate, win.disconnect_btn):
                self.assertTrue(win.rect().contains(widget.mapTo(win, widget.rect().bottomRight())))
                self.assertGreaterEqual(widget.width(), widget.sizeHint().width() - 2)
            page = win.stack.currentWidget()
            self.assertGreaterEqual(page.height(), page.minimumSizeHint().height())
            self.assertGreaterEqual(page.width(), page.minimumSizeHint().width())
        self.assertEqual(0, win.page_scroll.verticalScrollBar().maximum())
        self.assertEqual(0, win.page_scroll.horizontalScrollBar().maximum())
        win.theme_combo.setCurrentText("黑色")
        self.assertEqual("黑色", win.theme_name)
        self.assertEqual(0, win.stack.currentIndex())

    def test_dashboard_receives_real_sampling_clock_firmware_and_clears_on_disconnect(self):
        page = self.widget(OverviewPage(self.bus, self.cfg, self.link))
        self.assertEqual("--", page.cards["speed"].val.text())
        self.link.connect_sim()
        self.link.sim_timer.stop()
        self.link.command("target_rpm", 300)
        for _ in range(8):
            self.link._sim_tick()
        page.refresh()
        self.assertIn("sim-", page.firmware.text())
        self.assertIn("50.0", page.rate.text())
        self.assertIn("MCU", page.clock_source.text())
        self.assertGreater(float(page.cards["speed"].val.text()), 0)
        self.assertEqual(8, len(page.history))
        self.assertAlmostEqual(0.14, page.history[-1][0] - page.history[0][0], places=4)
        page.channel.setCurrentIndex(2)
        page.period.setCurrentIndex(2)
        self.assertEqual(8, len(page.history))
        self.link.disconnect()
        self.assertEqual("--", page.cards["speed"].val.text())
        self.assertEqual("--", page.firmware.text())
        self.assertFalse(page.history)
        self.assertIn("未连接", page.stream.text())

    def test_partial_frames_stale_and_nonfinite_data_never_become_live_values(self):
        self.cfg["power_monitor"]["battery_key"] = "pack"
        page = self.widget(OverviewPage(self.bus, self.cfg, self.link))
        self.bus.connection.emit(True, "串口")
        with patch("ui.overview.monotonic", return_value=10):
            self.bus.publish_telemetry({"pack": 9.8, "speed": 1.2, "gyro_z": float("inf")}, 1)
            page.refresh()
        self.assertEqual("9.80", page.cards["pack"].val.text())
        self.assertEqual("--", page.cards["gyro_z"].val.text())
        self.assertNotIn("gyro_z", page.history[-1][1])
        with patch("ui.overview.monotonic", return_value=12):
            page.refresh()
            self.assertIn("中断", page.stream.text())
            self.assertEqual("--", page.cards["speed"].val.text())
            self.bus.publish_telemetry({"yaw": 8, "pack": float("nan")}, 3)
            page.refresh()
        self.assertEqual("--", page.cards["pack"].val.text())
        self.assertEqual("8.00", page.cards["yaw"].val.text())
        self.assertEqual("--", page.cards["speed"].val.text())
        self.assertNotIn("中断", page.stream.text())

    def test_compact_line_car_has_matching_metrics_and_a_bounded_buffer(self):
        cfg = load_vehicle_config(Path(__file__).resolve().parents[1] / "CAR_LAB/vehicles/stm32f103_line_car.yaml")
        page = self.widget(OverviewPage(self.bus, cfg, self.link))
        self.bus.connection.emit(True, "CAN")
        self.link.protocol.feed(b'{"type":"TEL","line1":[2,13,88,78,21,17,600,550]}\n')
        page.refresh()
        self.assertEqual("88.00", page.cards["left_cps"].val.text())
        self.assertIn("line_error", page.cards)
        self.assertNotIn("battery", page.cards)
        for n in range(6500):
            self.bus.publish_telemetry({"left_pwm": n, "unrelated": 999}, n / 50)
        self.assertLessEqual(len(page.history), 6000)
        self.assertNotIn("unrelated", page.history[-1][1])

    def test_param_search_preserves_drafts_and_cannot_send_a_hidden_row(self):
        page = self.widget(ParametersPage(self.bus, self.link, self.cfg))
        self.link.connect_sim()
        self.link.sim_timer.stop()
        page._read_all()
        page.table.setCurrentCell(0, 2)
        page.table.item(0, 2).setText("2.75")
        self.assertNotIn("speed_kp", page.confirmed)
        page.search.setText("航向")
        self.assertTrue(page.table.isRowHidden(0))
        self.assertFalse(page.send_btn.isEnabled())
        with patch.object(self.link, "set_param") as send:
            page._send_selected()
            send.assert_not_called()
        page.search.setText(" SPEED_KP ")
        self.assertFalse(page.table.isRowHidden(0))
        self.assertTrue(page.table.isRowHidden(1))
        self.assertEqual("2.75", page.table.item(0, 2).text())
        page.search.clear()
        page.pending_only.setChecked(True)
        self.assertTrue(page.table.isRowHidden(1))
        page.table.setCurrentCell(0, 2)
        page.send_btn.click()
        self.assertEqual(2.75, self.link.sim["params"]["speed_kp"])
        self.assertTrue(page.table.isRowHidden(0))
        self.assertFalse(page.send_btn.isEnabled())
        self.link.disconnect()
        self.assertFalse(page.table.isRowHidden(0))

    def test_delayed_ack_does_not_replace_unsent_edits(self):
        page = self.widget(ParametersPage(self.bus, self.link, self.cfg))
        self.link.connect_sim()
        self.link.sim_timer.stop()
        page._read_all()
        page.table.item(0, 2).setText("3.25")
        self.bus.parameter_sync.emit({"key": "speed_kp", "state": "acked", "value": .85})
        self.assertEqual("3.25", page.table.item(0, 2).text())
        self.assertNotIn("speed_kp", page.confirmed)
        page.table.setCurrentCell(0, 2)
        page.send_btn.click()
        self.assertIn("speed_kp", page.confirmed)

    def test_saved_vehicle_is_loaded_before_page_and_link_construction(self):
        from core.config import load_startup_vehicle
        from core.paths import app_settings
        settings = app_settings()
        settings.setValue("vehicle/last", "stm32f103_line_car.yaml")
        config = load_startup_vehicle(settings)
        self.assertEqual("stm32f103_line_car", config["vehicle"]["id"])
        self.link.config = config
        win = self.widget(MainWindow(self.bus, self.link, config))
        self.assertEqual(config["_path"], win.vehicle_combo.currentData())
        self.assertEqual("串口", win.mode.currentText())
        self.assertIn("line_bits", win.stack.widget(0).cards)
        win.vehicle_combo.setCurrentIndex(0)
        self.assertEqual("sim_vehicle_v1.yaml", win.settings.value("vehicle/last"))
        self.assertEqual(win.config["_path"], load_startup_vehicle(win.settings)["_path"])
        settings.setValue("vehicle/last", config["_path"])
        self.assertEqual(config["_path"], load_startup_vehicle(settings)["_path"])
        settings.setValue("vehicle/last", "not-an-installed-template.yaml")
        self.assertEqual(self.cfg["_path"], load_startup_vehicle(settings)["_path"])

    def test_connection_settings_stay_in_sync_with_live_transport(self):
        win = self.widget(MainWindow(self.bus, self.link, self.cfg))
        win.mode.setCurrentText("仿真")
        win.connect_btn.click()
        self.assertFalse(win.mode.isEnabled())
        self.assertTrue(win.estop.isEnabled())
        win.disconnect_btn.click()
        self.assertTrue(win.mode.isEnabled())

    def test_scope_retains_search_filter_when_new_channels_arrive(self):
        from ui.scope import ScopePage
        scope = self.widget(ScopePage(self.bus, self.cfg))
        scope.search.setText("actual_rpm")
        self.bus.publish_telemetry({"actual_rpm": 1, "new_field": 2}, 5)
        visible = [scope.list.item(i).data(Qt.ItemDataRole.UserRole)
                   for i in range(scope.list.count()) if not scope.list.item(i).isHidden()]
        self.assertEqual(["actual_rpm"], visible)
        self.assertIn("target_rpm", scope._selected())
        scope.search.clear()
        self.assertTrue(any(scope.list.item(i).text() == "new_field" for i in range(scope.list.count())))

    def test_scope_scales_all_visible_channels_and_updates_theme(self):
        from ui import theme
        from ui.scope import ScopePage
        scope = self.widget(ScopePage(self.bus, self.cfg))
        scope.window_s = 5
        for i in range(500):
            self.bus.publish_telemetry({"target_rpm": 1000 if i == 0 else 310,
                                        "actual_rpm": 280, "motor_pwm": 30}, scope.t0 + i / 50)
        scope._draw()
        self.assertLess(scope.view.viewRange()[1][1], 1000)
        self.assertGreater(scope.view.viewRange()[1][1], 310)
        scope.y_mode.setCurrentText("全范围")
        scope._draw()
        self.assertGreater(scope.view.viewRange()[1][1], 1000)
        old = theme.current_theme
        self.addCleanup(theme.set_current_theme, old)
        theme.apply_plot_theme(scope, "黑色" if old == "白色" else "白色")
        scope._draw()
        pen = scope._curves["actual_rpm"].opts["pen"]
        self.assertEqual(scope._color_for("actual_rpm"), pen.color().name())

    def test_hidden_word_wrapped_pages_do_not_force_vertical_scrolling(self):
        win = self.widget(MainWindow(self.bus, self.link, self.cfg))
        win.resize(1500, 870)
        for i in (21, 1, 2, 6, 18, 0):
            win._select_page(i)
            self.app.processEvents()
            if win.stack.currentWidget().minimumSizeHint().height() <= win.page_scroll.viewport().height():
                self.assertEqual(0, win.page_scroll.verticalScrollBar().maximum(), win.page_title.text())

    def test_compact_scope_fits_without_horizontal_scroll_and_rpm_stays_readable(self):
        win = self.widget(MainWindow(self.bus, self.link, self.cfg))
        win.resize(1024, 600)
        win.mode.setCurrentText("仿真")
        win.connect_btn.click()
        self.link.sim_timer.stop()
        page = win.stack.currentWidget()
        self.bus.publish_telemetry({"actual_rpm": -1257.81, "battery": 9.55}, 2)
        page.refresh()
        self.app.processEvents()
        reading = page.cards["actual_rpm"]
        self.assertEqual("-1257.81", reading.val.text())
        self.assertGreaterEqual(reading.val.width(), reading.val.sizeHint().width())
        self.assertLess(reading.unit.mapTo(reading, reading.unit.rect().topRight()).x(), reading.width())
        self.assertIn("低", page.cards["battery"].caption.text())
        win._select_page(1)
        self.app.processEvents()
        self.assertEqual(0, win.page_scroll.horizontalScrollBar().maximum())
        self.assertGreaterEqual(win.stack.currentWidget().search.width(), 100)
        win._select_page(16)
        self.app.processEvents()
        self.assertEqual(0, win.page_scroll.horizontalScrollBar().maximum())

    def test_reference_curve_never_fills_the_area_between_target_steps(self):
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QImage, QPainter
        from ui.telemetry_view import _line
        canvas = QImage(160, 100, QImage.Format.Format_ARGB32)
        canvas.fill(Qt.GlobalColor.white)
        with QPainter(canvas) as pen:
            _line(pen, [QPointF(0, 80), QPointF(150, 80)], "#0055cc", 99)
            _line(pen, [QPointF(0, 70), QPointF(20, 10), QPointF(145, 10),
                        QPointF(150, 70)], "#bd6000", 99, dashed=True)
        self.assertEqual("#ffffff", canvas.pixelColor(60, 42).name())

    def test_main_has_space_for_brand_and_scales_to_both_themes(self):
        from PySide6.QtWidgets import QLabel
        win = self.widget(MainWindow(self.bus, self.link, self.cfg))
        for theme, size in (("白色", (1440, 880)), ("黑色", (1024, 600))):
            win.theme_combo.setCurrentText(theme)
            win.resize(*size)
            win.mode.setCurrentText("仿真")
            self.app.processEvents()
            brand = win.findChild(QLabel, "brandDiCAR")
            self.assertGreaterEqual(brand.width(), brand.sizeHint().width())
            self.assertEqual(0, win.page_scroll.horizontalScrollBar().maximum())
            self.assertEqual(0, win.page_scroll.verticalScrollBar().maximum())
            self.assertTrue(win.estop.isVisible())
