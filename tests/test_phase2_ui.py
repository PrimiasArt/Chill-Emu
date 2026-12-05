"""Automated offscreen Qt verification tests for Phase 2 Modern UI Shell."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from chill_emu import config as cfg_mod
from chill_emu.backend.sdk_manager import AndroidRuntimeState, SdkManager
from chill_emu.ui.icons import _SVG_PATHS, svg_icon
from chill_emu.ui.instance_dialog import InstanceManagerDialog
from chill_emu.ui.main_window import MainWindow
from chill_emu.ui.settings_dialog import SettingsDialog
from chill_emu.ui.widgets import LogViewerDialog


class TestPhase2UI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_all_svg_icons_render(self) -> None:
        for name in _SVG_PATHS:
            ic = svg_icon(name)
            pix = ic.pixmap(18, 18)
            self.assertFalse(pix.isNull(), f"Icon '{name}' rendered null pixmap")
            self.assertGreater(pix.width(), 0)

    def test_mainwindow_responsive_portrait_and_landscape(self) -> None:
        orig_file = cfg_mod.SETTINGS_FILE
        with tempfile.TemporaryDirectory() as tmp:
            cfg_mod.SETTINGS_FILE = Path(tmp) / "settings.json"
            try:
                settings = cfg_mod.AppSettings.load()
                sdk = SdkManager(Path(tmp))
                win = MainWindow(sdk=sdk, settings=settings)
                win.show()
                self.app.processEvents()

                # Landscape mode on desktop viewport -> full topbar
                win._apply_view_orientation("landscape", force=True)
                win.resize(1200, 700)
                self.app.processEvents()
                self.assertFalse(win._compact_topbar)
                self.assertTrue(win.cmb_orient.isVisible())
                self.assertTrue(win.cmb_profile.isVisible())

                # Portrait mode -> compact topbar and sleek 9:16 width (< 580px, no forced 620px bloat!)
                win._apply_view_orientation("portrait", force=True)
                self.app.processEvents()
                self.assertTrue(win._compact_topbar)
                self.assertFalse(win.cmb_orient.isVisible())
                self.assertFalse(win.cmb_profile.isVisible())
                self.assertTrue(win.btn_quick_menu.isVisible())
                self.assertLess(win.width(), 580)

                # Launchpad boot stepper transitions
                for st in (1, 2, 3, 4, 0):
                    win.stage.launchpad.set_boot_stage(st)
                    self.app.processEvents()
                self.assertEqual(win.stage.launchpad.progress_bar.value(), 0)

                # In-app toast when stopped vs non-overlapping StatusPill toast when running
                win.show_toast("Test Toast", "success", 1200)
                self.app.processEvents()
                self.assertTrue(win.stage.toast.isVisible())

                # Simulate active embedded emulator: toast must NOT overlap embed_host, and GMS/empty focus must NOT flicker!
                from unittest.mock import MagicMock
                win.running_emu = MagicMock()
                win.embedded_hwnd = 12345
                win.current_view_mode = "portrait"
                win.foreground_package = "com.google.android.apps.nexuslauncher"
                win.is_system_screen = True

                win.show_toast("Boot Ready", "success", 1200)
                self.assertFalse(win.stage.toast.isVisible())
                self.assertIn("Boot Ready", win.lbl_status.text())

                # Transient empty focus frame MUST keep is_system_screen=True (no overlay blink!)
                win._on_runtime_state_updated(AndroidRuntimeState(foreground_package="", last_orientation=-1))
                self.assertTrue(win.is_system_screen)
                self.assertEqual(win.current_view_mode, "portrait")

                # GMS dialog overlay MUST NOT force-flip portrait launcher into landscape!
                win._on_runtime_state_updated(
                    AndroidRuntimeState(foreground_package="com.google.android.gms", last_orientation=0)
                )
                self.assertEqual(win.current_view_mode, "portrait")

                win.running_emu = None
                win.embedded_hwnd = 0

                # Log viewer dialog builds cleanly
                log_dlg = LogViewerDialog("Logs", ["line 1", "line 2"], parent=win)
                self.assertIn("line 2", log_dlg.editor.toPlainText())
                log_dlg.close()

                # Verify overlay has WindowTransparentForInput in play mode (never blocks Android clicks!)
                self.assertTrue(bool(win.overlay.windowFlags() & win.overlay.windowFlags().WindowTransparentForInput))
                win.overlay.set_edit_mode(True)
                self.assertFalse(bool(win.overlay.windowFlags() & win.overlay.windowFlags().WindowTransparentForInput))
                win.overlay.set_edit_mode(False)
                self.assertTrue(bool(win.overlay.windowFlags() & win.overlay.windowFlags().WindowTransparentForInput))

                win._force_quit = True
                win.close()
            finally:
                cfg_mod.SETTINGS_FILE = orig_file

    def test_settings_dialog_and_instance_dialog(self) -> None:
        orig_file = cfg_mod.SETTINGS_FILE
        with tempfile.TemporaryDirectory() as tmp:
            cfg_mod.SETTINGS_FILE = Path(tmp) / "settings.json"
            try:
                settings = cfg_mod.AppSettings.load()
                dlg = SettingsDialog(settings)
                dlg.chk_perf_hud.setChecked(True)
                dlg.chk_close_tray.setChecked(True)
                dlg.sld_opacity.setValue(75)
                dlg.cmb_hk_boss.setCurrentText("F9")
                dlg._save()

                self.assertTrue(settings.show_perf_hud)
                self.assertTrue(settings.close_to_tray)
                self.assertAlmostEqual(settings.hint_opacity, 0.75)
                self.assertEqual(settings.boss_key, "F9")

                # InstanceManagerDialog renders cards cleanly matching SDK AVDs
                sdk = SdkManager(Path(tmp))
                inst_dlg = InstanceManagerDialog(sdk=sdk, settings=settings)
                self.app.processEvents()
                self.assertEqual(inst_dlg.list_widget.count(), len(sdk.list_avds()))
                inst_dlg.close()
            finally:
                cfg_mod.SETTINGS_FILE = orig_file


if __name__ == "__main__":
    unittest.main(verbosity=2)
