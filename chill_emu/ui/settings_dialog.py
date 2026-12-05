"""Centralized Settings Dialog for Chill Emu preferences, hotkeys, HUD, and paths."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from chill_emu.config import AppSettings, SCREENSHOTS_DIR


_HOTKEY_CHOICES = [f"F{i}" for i in range(1, 13)] + ["`", "TAB", "ESC"]


class SettingsDialog(QDialog):
    """Unified global settings modal for Display, Paths, HUD opacity, and Hotkeys."""

    settingsSaved = Signal()

    def __init__(self, settings: AppSettings, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("Chill Emu — Cài đặt Chung")
        self.resize(540, 400)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        tabs = QTabWidget()
        root.addWidget(tabs, 1)

        # --- Tab 1: General & Display ---
        tab_gen = QWidget()
        form_gen = QFormLayout(tab_gen)
        form_gen.setContentsMargins(14, 14, 14, 14)
        form_gen.setSpacing(10)

        # SDK path picker
        sdk_row = QHBoxLayout()
        self.inp_sdk = QLineEdit(settings.sdk_path)
        btn_sdk = QPushButton("Chọn...")
        btn_sdk.clicked.connect(self._browse_sdk)
        sdk_row.addWidget(self.inp_sdk, 1)
        sdk_row.addWidget(btn_sdk)
        form_gen.addRow("Thư mục Android SDK:", sdk_row)

        # Portable AVD Vault picker
        avd_row = QHBoxLayout()
        self.inp_avd_home = QLineEdit(settings.avd_home_path)
        self.inp_avd_home.setPlaceholderText("Mặc định (~/.android/avd) — Chọn ổ D:/E:/F: để giữ login khi cài lại Win")
        btn_avd = QPushButton("Chọn...")
        btn_avd.clicked.connect(self._browse_avd_home)
        btn_avd_def = QPushButton("Mặc định")
        btn_avd_def.clicked.connect(lambda: self.inp_avd_home.clear())
        avd_row.addWidget(self.inp_avd_home, 1)
        avd_row.addWidget(btn_avd)
        avd_row.addWidget(btn_avd_def)
        form_gen.addRow("Portable AVD Vault:", avd_row)

        # Screenshots dir picker
        shot_row = QHBoxLayout()
        self.inp_shots = QLineEdit(settings.screenshots_dir or str(SCREENSHOTS_DIR))
        btn_shots = QPushButton("Chọn...")
        btn_shots.clicked.connect(self._browse_shots)
        shot_row.addWidget(self.inp_shots, 1)
        shot_row.addWidget(btn_shots)
        form_gen.addRow("Thư mục Ảnh chụp:", shot_row)

        self.chk_auto_resize = QCheckBox("Tự động co giãn cửa sổ theo tỷ lệ game (9:16 ↔ 16:9)")
        self.chk_auto_resize.setChecked(settings.auto_resize_window)
        form_gen.addRow("", self.chk_auto_resize)

        self.chk_sidebar = QCheckBox("Hiển thị thanh công cụ bên phải (Sidebar)")
        self.chk_sidebar.setChecked(settings.sidebar_visible)
        form_gen.addRow("", self.chk_sidebar)

        self.chk_perf_hud = QCheckBox("Hiển thị Mini Performance HUD (FPS • CPU • RAM)")
        self.chk_perf_hud.setChecked(settings.show_perf_hud)
        form_gen.addRow("", self.chk_perf_hud)

        self.chk_close_tray = QCheckBox("Thu gọn xuống Khay hệ thống khi bấm nút Đóng (X)")
        self.chk_close_tray.setChecked(settings.close_to_tray)
        form_gen.addRow("", self.chk_close_tray)

        tabs.addTab(tab_gen, "Hiển thị & Đường dẫn")

        # --- Tab 2: HUD & Hotkeys ---
        tab_keys = QWidget()
        form_keys = QFormLayout(tab_keys)
        form_keys.setContentsMargins(14, 14, 14, 14)
        form_keys.setSpacing(12)

        op_row = QHBoxLayout()
        self.sld_opacity = QSlider(Qt.Orientation.Horizontal)
        self.sld_opacity.setRange(10, 100)
        self.sld_opacity.setValue(int(round(settings.hint_opacity * 100)))
        self.lbl_opacity = QLabel(f"{self.sld_opacity.value()}%")
        self.lbl_opacity.setMinimumWidth(42)
        self.sld_opacity.valueChanged.connect(lambda v: self.lbl_opacity.setText(f"{v}%"))
        op_row.addWidget(self.sld_opacity, 1)
        op_row.addWidget(self.lbl_opacity)
        form_keys.addRow("Độ mờ gợi ý phím HUD:", op_row)

        self.cmb_hk_fs = self._make_hotkey_combo(settings.hotkey_fullscreen)
        form_keys.addRow("Phím Toàn màn hình:", self.cmb_hk_fs)

        self.cmb_hk_hints = self._make_hotkey_combo(settings.hotkey_hints)
        form_keys.addRow("Phím Ẩn/Hiện gợi ý phím:", self.cmb_hk_hints)

        self.cmb_hk_boss = self._make_hotkey_combo(settings.boss_key)
        form_keys.addRow("Phím Boss Key (Ẩn khẩn cấp):", self.cmb_hk_boss)

        note = QLabel("Mẹo: Độ mờ HUD cũng có thể chỉnh trực tiếp ngay trong bộ Chỉnh phím (Keymap Editor).")
        note.setWordWrap(True)
        note.setStyleSheet("color: #64748b; font-size: 11px;")
        form_keys.addRow("", note)

        tabs.addTab(tab_keys, "HUD & Phím tắt")

        # Footer buttons
        btn_row = QHBoxLayout()
        btn_reset = QPushButton("Đặt lại mặc định")
        btn_reset.clicked.connect(self._reset_defaults)
        btn_row.addWidget(btn_reset)
        btn_row.addStretch(1)

        btn_cancel = QPushButton("Hủy")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("Lưu cài đặt")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self._save)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        root.addLayout(btn_row)

    @staticmethod
    def _make_hotkey_combo(current: str) -> QComboBox:
        cmb = QComboBox()
        for k in _HOTKEY_CHOICES:
            cmb.addItem(k, k)
        idx = cmb.findData(current.upper())
        cmb.setCurrentIndex(idx if idx >= 0 else 0)
        return cmb

    def _browse_sdk(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Chọn thư mục Android SDK", self.inp_sdk.text())
        if chosen:
            self.inp_sdk.setText(chosen)

    def _browse_avd_home(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục Portable AVD Vault (lưu máy ảo & phiên Google)", self.inp_avd_home.text()
        )
        if chosen:
            self.inp_avd_home.setText(chosen)

    def _browse_shots(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu ảnh chụp", self.inp_shots.text())
        if chosen:
            self.inp_shots.setText(chosen)

    def _reset_defaults(self) -> None:
        self.chk_auto_resize.setChecked(True)
        self.chk_sidebar.setChecked(True)
        self.chk_perf_hud.setChecked(False)
        self.chk_close_tray.setChecked(False)
        self.sld_opacity.setValue(45)
        self.cmb_hk_fs.setCurrentText("F11")
        self.cmb_hk_hints.setCurrentText("F12")
        self.cmb_hk_boss.setCurrentText("F10")

    def _save(self) -> None:
        sdk_val = self.inp_sdk.text().strip()
        if sdk_val and Path(sdk_val).exists():
            self.settings.sdk_path = sdk_val
        self.settings.avd_home_path = self.inp_avd_home.text().strip()
        shots_val = self.inp_shots.text().strip()
        self.settings.screenshots_dir = "" if shots_val == str(SCREENSHOTS_DIR) else shots_val
        self.settings.auto_resize_window = self.chk_auto_resize.isChecked()
        self.settings.sidebar_visible = self.chk_sidebar.isChecked()
        self.settings.show_perf_hud = self.chk_perf_hud.isChecked()
        self.settings.close_to_tray = self.chk_close_tray.isChecked()
        self.settings.hint_opacity = round(self.sld_opacity.value() / 100.0, 2)
        self.settings.hotkey_fullscreen = str(self.cmb_hk_fs.currentData() or "F11")
        self.settings.hotkey_hints = str(self.cmb_hk_hints.currentData() or "F12")
        self.settings.boss_key = str(self.cmb_hk_boss.currentData() or "F10")
        self.settings.save()
        self.settingsSaved.emit()
        self.accept()
