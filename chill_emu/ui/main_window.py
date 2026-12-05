"""Main Modern Frameless Gaming Shell Window for Chill Emu (Responsive 9:16/16:9 + SVG Sidebar)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import logging
from pathlib import Path
import threading
import time
import traceback
from typing import Optional, Set

_log = logging.getLogger("chill_emu")

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QMouseEvent,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chill_emu.backend.credential_vault import CredentialVault, VaultAccount, generate_totp
from chill_emu.backend.emulator_proc import EmulatorLauncher, RunningEmulator, find_running_avd_pids
from chill_emu.backend.grpc_client import EmulatorGrpcClient
from chill_emu.backend.multi_sync import MultiInstanceSyncBus
from chill_emu.backend.sdk_manager import AndroidRuntimeState, AvdInfo, SdkManager
from chill_emu.backend.win32_embed import (
    ProcessMetricsSampler,
    detach_embedded_window,
    dismiss_emulator_popups,
    embed_window_as_child,
    ensure_embedded_geometry,
    find_emulator_windows,
    find_stock_toolbars_for_pids,
    get_client_screen_rect,
    hide_stock_toolbars,
    is_our_window_foreground,
    is_window_valid,
    resize_embedded_window,
    set_docked_window_visible,
    set_process_tree_priority,
)
from chill_emu.config import AppSettings
from chill_emu.input.keymapper import KeymapProfile, KeymapperEngine
from chill_emu.ui.icons import svg_icon
from chill_emu.ui.instance_dialog import InstanceManagerDialog
from chill_emu.ui.overlay_widget import KeymapOverlayWindow
from chill_emu.ui.settings_dialog import SettingsDialog
from chill_emu.ui.theme import DARK_GAMING_QSS
from chill_emu.ui.vault_dialog import CredentialVaultDialog
from chill_emu.ui.widgets import LaunchpadWidget, LogViewerDialog, PerfHudWidget, ToastBanner


def _make_app_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#0284c7"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    p.setBrush(QColor("#38bdf8"))
    p.drawPolygon([QPoint(24, 18), QPoint(46, 32), QPoint(24, 46)])
    p.end()
    return QIcon(pix)


class _BridgeSignals(QObject):
    bootCompleted = Signal()
    textFocusChanged = Signal(bool)
    globalHotkey = Signal(str)
    toggleStateChanged = Signal(object)
    activeKeysChanged = Signal(object)
    freeLookChanged = Signal(bool)
    apkInstallFinished = Signal(bool, str)
    runtimeStateUpdated = Signal(object)


class AspectRatioStage(QWidget):
    """Dark gaming stage centering the embedded Android HWND, Launchpad, Toast, and Perf HUD."""

    geometryUpdated = Signal()
    apkDropped = Signal(Path)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setStyleSheet("background-color: #05080f;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.target_aspect: float = 16.0 / 9.0

        # Native Win32 host container for QEMU child window
        self.embed_host = QWidget(self)
        self.embed_host.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.embed_host.setStyleSheet("background-color: #000000;")
        self.embed_host.hide()

        # Modern Launchpad & Boot Stepper
        self.launchpad = LaunchpadWidget(self)
        # Keep backward-compatible alias for any callers referencing .splash / .btn_big_start
        self.splash = self.launchpad
        self.btn_big_start = self.launchpad.btn_big_start

        # Floating In-App Toast & Performance Telemetry HUD
        self.perf_hud = PerfHudWidget(self)
        self.toast = ToastBanner(self)

    def set_aspect(self, width: int, height: int) -> None:
        if width > 0 and height > 0:
            new_aspect = width / height
            if abs(new_aspect - self.target_aspect) > 0.001:
                self.target_aspect = new_aspect
            self._relayout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        W = max(1, self.width())
        H = max(1, self.height())
        self.launchpad.setGeometry(0, 0, W, H)

        if W / H > self.target_aspect:
            vh = H
            vw = int(round(vh * self.target_aspect))
        else:
            vw = W
            vh = int(round(vw / self.target_aspect))

        vx = (W - vw) // 2
        vy = (H - vh) // 2
        self.embed_host.setGeometry(vx, vy, max(64, vw), max(64, vh))
        self.toast.reposition()
        if self.perf_hud.isVisible():
            self.perf_hud.move(12, 12)
            self.perf_hud.raise_()
        self.geometryUpdated.emit()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in (
                    ".apk",
                    ".xapk",
                    ".apks",
                    ".apkm",
                ):
                    event.acceptProposedAction()
                    return

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.suffix.lower() in (".apk", ".xapk", ".apks", ".apkm"):
                    self.apkDropped.emit(p)
                    break


class MainWindow(QMainWindow):
    """Chill Emu modern frameless gaming shell window."""

    _RESIZE_BORDER = 6

    def __init__(
        self,
        sdk: SdkManager,
        settings: AppSettings,
        initial_avd: Optional[str] = None,
        autostart: bool = False,
        force_read_only: bool = False,
    ) -> None:
        super().__init__()
        self.sdk = sdk
        self.settings = settings
        self.force_read_only = force_read_only
        self.launcher = EmulatorLauncher(sdk.sdk_path)
        self.vault = CredentialVault()

        self.running_emu: Optional[RunningEmulator] = None
        self.embedded_hwnd: int = 0
        self.qemu_pids: Set[int] = set()
        self.grpc: Optional[EmulatorGrpcClient] = None
        self.keymapper: Optional[KeymapperEngine] = None
        self.overlay: Optional[KeymapOverlayWindow] = None
        self.sync_bus: Optional[MultiInstanceSyncBus] = None
        self._sync_mode: str = "off"  # "off" | "master" | "slave"

        self.current_view_mode: str = "landscape"     # "portrait" | "landscape"
        self.foreground_package: str = ""
        self.is_system_screen: bool = False
        self.ime_visible: bool = False
        self._watcher_active: bool = False
        self._last_synced_clip: str = ""
        self._pre_fullscreen_sidebar: bool = True
        self._monitor_tick_count: int = 0
        self._last_pkg_change_ts: float = 0.0
        self._priority_throttled: bool = False
        self._window_focused: bool = False
        self._force_quit: bool = False
        self._compact_topbar: bool = False
        self._topbar_layout_state: Optional[tuple[bool, bool]] = None
        self._last_pill_state: str = ""
        self._toast_active: bool = False
        self._unfocused_ticks: int = 0
        self._pending_orient: str = ""
        self._pending_orient_hits: int = 0
        self._last_orient_switch_ts: float = 0.0
        self._boot_started_ts: float = 0.0
        self._auto_cold_retried: bool = False
        self._perf_summary: str = ""
        self._metrics_sampler = ProcessMetricsSampler()

        self._toast_revert_timer = QTimer(self)
        self._toast_revert_timer.setSingleShot(True)
        self._toast_revert_timer.timeout.connect(self._on_status_toast_expired)

        self._signals = _BridgeSignals()
        self._signals.bootCompleted.connect(self._on_boot_completed)
        self._signals.textFocusChanged.connect(self._on_text_focus_changed)
        self._signals.globalHotkey.connect(self._on_global_hotkey)
        self._signals.toggleStateChanged.connect(self._on_toggle_state_changed)
        self._signals.activeKeysChanged.connect(self._on_active_keys_changed)
        self._signals.freeLookChanged.connect(self._on_free_look_changed)
        self._signals.apkInstallFinished.connect(self._on_apk_install_finished)
        self._signals.runtimeStateUpdated.connect(self._on_runtime_state_updated)

        # Standard native OS window frame (100% DWM + Vulkan/OpenGL swapchain compatible, zero flicker!)
        self.app_icon = _make_app_icon()
        self.setWindowIcon(self.app_icon)
        self.setWindowTitle("Chill Emu — Android Gaming PC")
        self.setMinimumSize(360, 480)
        self.resize(1340, 795)
        self.setStyleSheet(DARK_GAMING_QSS)

        # Ensure default rotatable gaming AVD & both orientation keymaps exist
        KeymapProfile.list_profiles()
        default_avd = self.sdk.ensure_default_gaming_avd()
        if initial_avd:
            self.settings.last_avd = initial_avd
        elif not self.settings.last_avd and default_avd:
            self.settings.last_avd = default_avd.name

        self._build_ui()
        self._setup_tray()
        self._populate_avds(select_name=self.settings.last_avd)
        self._populate_profiles()
        self._apply_settings_live(show_toast=False)

        init_prof = KeymapProfile.load(self._current_profile_name())
        self.overlay = KeymapOverlayWindow(
            profile=init_prof,
            parent=None,
            on_save_requested=self._on_overlay_saved_profile,
        )
        self.overlay.show_hints = self.settings.show_keymap_hints
        self.overlay.hint_opacity = self.settings.hint_opacity
        self.overlay.editFinished.connect(self._on_overlay_edit_finished)
        self.overlay.opacityChanged.connect(self._on_overlay_opacity_changed)

        # Event-driven host clipboard sync
        clip = QApplication.clipboard()
        if clip is not None:
            clip.dataChanged.connect(self._on_host_clipboard_changed)

        # Lightweight periodic monitor timer
        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(120)
        self._monitor_timer.timeout.connect(self._on_monitor_tick)
        self._monitor_timer.start()

        # Performance HUD telemetry timer (1.5s, only active when HUD is visible + VM running)
        self._perf_timer = QTimer(self)
        self._perf_timer.setInterval(1500)
        self._perf_timer.timeout.connect(self._on_perf_tick)
        self._perf_timer.start()

        if autostart:
            QTimer.singleShot(350, self.start_emulator)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setStyleSheet("background-color: #090d16;")
        self.setCentralWidget(central)
        root_vbox = QVBoxLayout(central)
        root_vbox.setContentsMargins(0, 0, 0, 0)
        root_vbox.setSpacing(0)

        # 1. Responsive Top Control Bar (paired with native Windows OS titlebar)
        self.top_bar = QWidget(self)
        self.top_bar.setObjectName("TopBar")
        self.top_bar.setFixedHeight(40)
        top_lay = QHBoxLayout(self.top_bar)
        top_lay.setContentsMargins(10, 4, 10, 4)
        top_lay.setSpacing(6)

        self.lbl_brand_icon = QLabel()
        self.lbl_brand_icon.setPixmap(svg_icon("bolt", "#38bdf8", "#38bdf8", size=17, stroke_width=2.3).pixmap(17, 17))
        self.lbl_brand_icon.setStyleSheet("background: transparent; border: none;")
        top_lay.addWidget(self.lbl_brand_icon)

        self.lbl_brand = QLabel("CHILL EMU")
        self.lbl_brand.setObjectName("BrandLabel")
        top_lay.addWidget(self.lbl_brand)

        self.cmb_avd = QComboBox()
        self.cmb_avd.setMinimumWidth(88)
        self.cmb_avd.setMaximumWidth(210)
        self.cmb_avd.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_avd.currentIndexChanged.connect(self._on_avd_combo_changed)
        top_lay.addWidget(self.cmb_avd)

        self.btn_power = QPushButton(" Khởi động")
        self.btn_power.setIcon(svg_icon("play", "#ffffff", "#ffffff", size=13))
        self.btn_power.setObjectName("PrimaryBtn")
        self.btn_power.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_power.clicked.connect(self.toggle_emulator_power)
        top_lay.addWidget(self.btn_power)

        self.lbl_status = QLabel("● Đang tắt")
        self.lbl_status.setObjectName("StatusPill")
        top_lay.addWidget(self.lbl_status)

        top_lay.addStretch(1)

        # Inline gaming controls (auto-collapsed into Quick Menu in compact 9:16 Portrait mode!)
        self.cmb_orient = QComboBox()
        self.cmb_orient.setMinimumWidth(92)
        self.cmb_orient.setToolTip("Chế độ xoay màn hình: Tự động theo Game dọc/ngang hoặc khóa cố định")
        self.cmb_orient.addItem("Tự xoay", "auto")
        self.cmb_orient.addItem("Ngang 16:9", "landscape")
        self.cmb_orient.addItem("Dọc 9:16", "portrait")
        self.cmb_orient.currentIndexChanged.connect(self._on_orient_combo_changed)
        top_lay.addWidget(self.cmb_orient)

        self.cmb_profile = QComboBox()
        self.cmb_profile.setMinimumWidth(92)
        self.cmb_profile.setMaximumWidth(155)
        self.cmb_profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_profile.setToolTip("Cấu hình gán phím hiện tại (tự động nhớ theo từng game)")
        self.cmb_profile.currentIndexChanged.connect(self._on_profile_combo_changed)
        top_lay.addWidget(self.cmb_profile)

        self.btn_new_prof = QToolButton()
        self.btn_new_prof.setProperty("class", "TopIconBtn")
        self.btn_new_prof.setIcon(svg_icon("plus", "#cbd5e1", "#38bdf8", size=14))
        self.btn_new_prof.setFixedSize(28, 28)
        self.btn_new_prof.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_prof.setToolTip("Tạo cấu hình phím mới cho game đang chơi")
        self.btn_new_prof.clicked.connect(self._create_new_keymap_profile)
        top_lay.addWidget(self.btn_new_prof)

        self.btn_km_toggle = QPushButton(" Phím: BẬT")
        self.btn_km_toggle.setIcon(svg_icon("keyboard", "#ecfdf5", "#ecfdf5", size=14))
        self.btn_km_toggle.setCheckable(True)
        self.btn_km_toggle.setChecked(self.settings.keymap_enabled)
        self.btn_km_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_km_toggle.clicked.connect(self._toggle_keymapper_enabled)
        self._refresh_km_toggle_style()
        top_lay.addWidget(self.btn_km_toggle)

        # Compact Quick Menu button (shown in Portrait 9:16 or narrow window so 9:16 has ZERO black bars)
        self.btn_quick_menu = QToolButton()
        self.btn_quick_menu.setProperty("class", "TopIconBtn")
        self.btn_quick_menu.setIcon(svg_icon("menu", "#cbd5e1", "#38bdf8", size=15))
        self.btn_quick_menu.setFixedSize(28, 28)
        self.btn_quick_menu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quick_menu.setToolTip("Menu điều khiển nhanh (Xoay màn hình, Profile phím, Log, Cài đặt)")
        self.btn_quick_menu.clicked.connect(self._show_quick_menu)
        top_lay.addWidget(self.btn_quick_menu)

        # Toggle Sidebar button
        self.btn_toggle_sidebar = QToolButton()
        self.btn_toggle_sidebar.setProperty("class", "TopIconBtn")
        self.btn_toggle_sidebar.setIcon(svg_icon("panel_right", "#94a3b8", "#38bdf8", size=15))
        self.btn_toggle_sidebar.setFixedSize(28, 28)
        self.btn_toggle_sidebar.setCheckable(True)
        self.btn_toggle_sidebar.setChecked(self.settings.sidebar_visible)
        self.btn_toggle_sidebar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_sidebar.setToolTip("Ẩn / Hiện thanh công cụ bên phải")
        self.btn_toggle_sidebar.clicked.connect(self._toggle_sidebar_visible)
        top_lay.addWidget(self.btn_toggle_sidebar)

        root_vbox.addWidget(self.top_bar)

        # 2. Body: Center Viewport + Right Vector SVG Sidebar
        body_hbox = QHBoxLayout()
        body_hbox.setContentsMargins(0, 0, 0, 0)
        body_hbox.setSpacing(0)
        root_vbox.addLayout(body_hbox, 1)

        self.stage = AspectRatioStage(self)
        self.stage.launchpad.startRequested.connect(lambda: self.start_emulator(cold_boot=False))
        self.stage.launchpad.coldBootRequested.connect(lambda: self.start_emulator(cold_boot=True))
        self.stage.launchpad.openInstancesRequested.connect(self._open_instance_manager)
        self.stage.launchpad.openSettingsRequested.connect(self._open_settings_dialog)
        self.stage.launchpad.openLogsRequested.connect(self._open_log_viewer)
        self.stage.geometryUpdated.connect(self._sync_embedded_and_overlay)
        self.stage.apkDropped.connect(self._install_apk_file)
        body_hbox.addWidget(self.stage, 1)

        # Right Sidebar (Vector SVG icons grouped cleanly)
        self.sidebar = QWidget()
        self.sidebar.setObjectName("RightSidebar")
        self.sidebar.setFixedWidth(46)
        side_lay = QVBoxLayout(self.sidebar)
        side_lay.setContentsMargins(5, 8, 5, 8)
        side_lay.setSpacing(3)

        def _add_side_btn(icon_name: str, tip: str, slot, checkable: bool = False) -> QToolButton:
            b = QToolButton()
            b.setProperty("class", "SidebarBtn")
            b.setIcon(svg_icon(icon_name, "#94a3b8", "#38bdf8", size=17))
            b.setIconSize(QSize(17, 17))
            b.setToolTip(tip)
            b.setFixedSize(34, 32)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setCheckable(checkable)
            b.clicked.connect(slot)
            side_lay.addWidget(b, 0, Qt.AlignmentFlag.AlignHCenter)
            return b

        def _add_divider() -> None:
            div = QFrame()
            div.setObjectName("SidebarDivider")
            side_lay.addWidget(div)

        # Group 1: Display & Telemetry
        self.btn_fullscreen = _add_side_btn("fullscreen", "Toàn màn hình (F11)", self.toggle_fullscreen)
        _add_side_btn("rotate", "Lật nhanh Màn Dọc / Màn Ngang", self._quick_flip_orientation)
        self.btn_perf_hud = _add_side_btn(
            "activity", "Bật / Tắt Mini Performance HUD (FPS • CPU • RAM)", self._toggle_perf_hud, checkable=True
        )
        self.btn_perf_hud.setChecked(self.settings.show_perf_hud)

        _add_divider()

        # Group 2: Gaming Controls
        self.btn_edit_km = _add_side_btn(
            "target", "Mở bộ chỉnh phím trực quan (Keymapping Editor)", self.toggle_keymap_editor, checkable=True
        )
        self.btn_hints = _add_side_btn(
            "eye", "Ẩn / Hiện gợi ý phím trên màn hình (F12)", self.toggle_keymap_hints, checkable=True
        )
        self.btn_hints.setChecked(self.settings.show_keymap_hints)

        _add_divider()

        # Group 3: Utilities, Quick-Fill Vault & Apps
        _add_side_btn("store", "Mở Google Play Store", self._open_play_store)
        self.btn_vault = _add_side_btn(
            "key", "Hộp khóa Điền nhanh Tài khoản & Mã 2FA 6 số (Windows DPAPI)", self._show_vault_menu
        )
        _add_side_btn("clipboard", "Dán nhanh chữ từ Clipboard vào Android", self._paste_host_clipboard)
        _add_side_btn("package", "Cài đặt .APK / .XAPK (hoặc kéo thả vào màn hình)", self._prompt_install_apk)
        _add_side_btn("camera", "Chụp ảnh màn hình sắc nét (PNG)", self._take_screenshot)
        _add_side_btn("shake", "Lắc thiết bị (Shake)", self._shake_device)
        _add_side_btn("vol_up", "Tăng âm lượng", lambda: self._send_hw_key("AudioVolumeUp"))
        _add_side_btn("vol_down", "Giảm âm lượng", lambda: self._send_hw_key("AudioVolumeDown"))

        _add_divider()

        # Group 4: Instances, Sync, Settings & Boss Key
        _add_side_btn("layers", "Quản lý Máy ảo, Nhân bản (Clone) & Multi-Instance", self._open_instance_manager)
        self.btn_sync = _add_side_btn(
            "sync", "Đồng bộ Multi-Instance (Master phát / Slave nhận thao tác)", self._show_sync_menu, checkable=True
        )
        _add_side_btn("settings", "Cài đặt Chung, Phím tắt & HUD", self._open_settings_dialog)
        self.btn_boss_key = _add_side_btn("boss", "Boss Key: Ẩn nhanh xuống khay hệ thống (F10)", self._boss_hide_to_tray)

        side_lay.addStretch(1)
        _add_divider()

        # Bottom Android Navigation Bar Trio
        _add_side_btn("back", "Quay lại (Back)", lambda: self._send_hw_key("GoBack"))
        _add_side_btn("home", "Màn hình chính (Home)", lambda: self._send_hw_key("GoHome"))
        _add_side_btn("recents", "Đa nhiệm (Recent Apps)", lambda: self._send_hw_key("AppSwitch"))

        body_hbox.addWidget(self.sidebar)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.app_icon, self)
        self.tray.setToolTip("Chill Emu — Nhấn đúp để mở lại")
        menu = QMenu()
        act_show = QAction("Mở lại Chill Emu", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_quit = QAction("Thoát hoàn toàn", self)
        act_quit.triggered.connect(self._quit_completely)
        menu.addAction(act_show)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self._restore_from_tray()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick
            else None
        )
        self.tray.show()

    def _quit_completely(self) -> None:
        self._force_quit = True
        self.close()

    def _update_topbar_compactness(self, force: bool = False) -> None:
        """Collapse inline controls into Quick Menu when in 9:16 Portrait or narrow window (dirty-checked)."""
        compact = self.current_view_mode == "portrait" or self.width() < 760
        state_key = (compact, bool(self.running_emu))
        if not force and state_key == self._topbar_layout_state:
            return
        self._topbar_layout_state = state_key
        self._compact_topbar = compact
        self.lbl_brand.setVisible(not compact)
        self.cmb_orient.setVisible(not compact)
        self.cmb_profile.setVisible(not compact)
        self.btn_new_prof.setVisible(not compact)
        self.btn_km_toggle.setVisible(not compact)
        self.btn_quick_menu.setVisible(True)
        if compact:
            self.btn_power.setText("" if self.running_emu else " Bật")
            self.cmb_avd.setMaximumWidth(125)
        else:
            self.btn_power.setText(" Tắt máy" if self.running_emu else " Khởi động")
            self.cmb_avd.setMaximumWidth(210)

    def _show_quick_menu(self) -> None:
        """Compact popover menu for Orientation, Profile, Keymap, HUD, Cold Boot, Logs & Settings."""
        menu = QMenu(self)

        # Orientation submenu
        orient_menu = menu.addMenu("Xoay màn hình")
        cur_lock = str(self.cmb_orient.currentData() or "auto")
        for label, val in (("Tự xoay theo Game", "auto"), ("Khóa Ngang (16:9)", "landscape"), ("Khóa Dọc (9:16)", "portrait")):
            act = orient_menu.addAction(f"{'✓ ' if cur_lock == val else '   '}{label}")
            act.triggered.connect(lambda _checked=False, v=val: self._select_orient_from_menu(v))

        # Keymap profile submenu
        prof_menu = menu.addMenu(f"Profile phím ({self._current_profile_name()})")
        for name in KeymapProfile.list_profiles():
            act = prof_menu.addAction(f"{'✓ ' if name == self._current_profile_name() else '   '}{name}")
            act.triggered.connect(lambda _checked=False, n=name: self._select_profile_from_menu(n))
        prof_menu.addSeparator()
        act_new_p = prof_menu.addAction("＋ Tạo cấu hình phím mới...")
        act_new_p.triggered.connect(self._create_new_keymap_profile)

        act_km = menu.addAction(
            f"{'✓ ' if self.settings.keymap_enabled else '   '}Bật gán phím chơi game"
        )
        act_km.triggered.connect(self._toggle_keymapper_from_menu)

        menu.addSeparator()
        if not self.running_emu:
            act_potato = menu.addAction("⚡ Bật Chế độ Máy Yếu (1.5GB RAM • 540p)")
            act_potato.triggered.connect(self._apply_low_ram_profile_quick)
            act_cold = menu.addAction("Khởi động sạch (Cold Boot)")
            act_cold.triggered.connect(lambda: self.start_emulator(cold_boot=True))
        act_hud = menu.addAction(
            f"{'✓ ' if self.settings.show_perf_hud else '   '}Mini Performance HUD (FPS/CPU/RAM)"
        )
        act_hud.triggered.connect(self._toggle_perf_hud_from_menu)

        act_logs = menu.addAction("Xem Log Emulator...")
        act_logs.triggered.connect(self._open_log_viewer)

        act_vault = menu.addAction("Hộp khóa Tài khoản & 2FA (DPAPI)...")
        act_vault.triggered.connect(self._open_vault_dialog)

        sync_menu = menu.addMenu("Đồng bộ Multi-Instance")
        for s_lbl, s_val in (("Tắt đồng bộ", "off"), ("Phát thao tác (Master)", "master"), ("Nhận thao tác (Slave)", "slave")):
            act_s = sync_menu.addAction(f"{'✓ ' if self._sync_mode == s_val else '   '}{s_lbl}")
            act_s.triggered.connect(lambda _c=False, m=s_val: self._set_sync_mode(m))

        act_set = menu.addAction("Cài đặt Chung...")
        act_set.triggered.connect(self._open_settings_dialog)

        pos = self.btn_quick_menu.mapToGlobal(QPoint(0, self.btn_quick_menu.height() + 4))
        menu.exec(pos)

    def _select_orient_from_menu(self, mode: str) -> None:
        self._sync_orient_combo(mode)
        self._on_orient_combo_changed()

    def _select_profile_from_menu(self, name: str) -> None:
        self._populate_profiles(select_name=name)
        self._on_profile_combo_changed()

    def _toggle_keymapper_from_menu(self) -> None:
        self.btn_km_toggle.setChecked(not self.btn_km_toggle.isChecked())
        self._toggle_keymapper_enabled()

    def _toggle_perf_hud_from_menu(self) -> None:
        self.btn_perf_hud.setChecked(not self.btn_perf_hud.isChecked())
        self._toggle_perf_hud()

    def _apply_low_ram_profile_quick(self, avd_override: Optional[AvdInfo] = None) -> None:
        """Configure current AVD into ultra-light 1.5GB Low-RAM 540p mode for 4-8GB RAM PCs."""
        avd = avd_override or self._current_avd()
        if not avd:
            return
        try:
            self.sdk.update_avd_hardware(
                avd_name=avd.name,
                cpu_cores=2,
                ram_mb=1536,
                width=960,
                height=540,
                dpi=213,
            )
            self.sdk.clear_avd_snapshots(avd.name)
            ov = self.settings.get_overrides(avd.name)
            ov.vsync_fps = 30
            ov.gpu_mode = "angle_indirect"
            ov.low_ram_mode = True
            ov.no_snapshot_save = True
            self.settings.set_overrides(avd.name, ov)
            self._populate_avds(select_name=avd.name)
            self.show_toast(f"Đã chuyển '{avd.name}' sang Chế độ Máy Yếu (1.5GB RAM • 540p)", "success", 3000)
        except Exception as exc:
            QMessageBox.warning(self, "Lỗi áp dụng Chế độ Máy Yếu", str(exc))

    def show_toast(self, message: str, level: str = "info", duration_ms: int = 2600) -> None:
        """Display non-flickering feedback: in TopBar StatusPill while VM runs, or ToastBanner when off."""
        if self.running_emu and self.embedded_hwnd:
            self.stage.toast.hide()
            pill_state = {"success": "ready", "warning": "typing", "error": "typing"}.get(level, "booting")
            self._toast_active = True
            self._set_status_pill(message, pill_state)
            self._toast_revert_timer.start(duration_ms)
        else:
            self.stage.toast.show_toast(message, level=level, duration_ms=duration_ms)

    def _on_status_toast_expired(self) -> None:
        self._toast_active = False
        self._refresh_status_badge()

    # ------------------------------------------------------------------
    # AVD, Orientation & Keymap Profile Combos
    # ------------------------------------------------------------------

    def _populate_avds(self, select_name: str = "") -> None:
        self.cmb_avd.blockSignals(True)
        self.cmb_avd.clear()
        avds = self.sdk.list_avds()
        sel_idx = 0
        for idx, avd in enumerate(avds):
            ov = self.settings.get_overrides(avd.name)
            short_s, long_s = min(avd.width, avd.height), max(avd.width, avd.height)
            self.cmb_avd.addItem(f"{avd.name} ({long_s}x{short_s} • {ov.vsync_fps}Hz)", avd)
            if avd.name == select_name:
                sel_idx = idx
        if avds:
            self.cmb_avd.setCurrentIndex(sel_idx)
            cur: AvdInfo = avds[sel_idx]
            ov = self.settings.get_overrides(cur.name)
            self._sync_orient_combo(ov.orientation_lock)
            self.stage.launchpad.set_avd_summary(cur, ov)
        else:
            self.stage.launchpad.set_avd_summary(None, None)
        self.cmb_avd.blockSignals(False)

    def _sync_orient_combo(self, lock_mode: str) -> None:
        self.cmb_orient.blockSignals(True)
        for i in range(self.cmb_orient.count()):
            if self.cmb_orient.itemData(i) == lock_mode:
                self.cmb_orient.setCurrentIndex(i)
                break
        self.cmb_orient.blockSignals(False)

    def _populate_profiles(self, select_name: str = "") -> None:
        self.cmb_profile.blockSignals(True)
        self.cmb_profile.clear()
        names = KeymapProfile.list_profiles()
        target = select_name or self._current_avd_profile_pref()
        sel_idx = 0
        for idx, name in enumerate(names):
            self.cmb_profile.addItem(name, name)
            if name == target:
                sel_idx = idx
        if names:
            self.cmb_profile.setCurrentIndex(sel_idx)
        self.cmb_profile.blockSignals(False)

    def _current_avd(self) -> Optional[AvdInfo]:
        return self.cmb_avd.currentData()

    def _current_avd_profile_pref(self) -> str:
        avd = self._current_avd()
        if not avd:
            return "default_landscape"
        return self.settings.get_overrides(avd.name).keymap_profile or "default_landscape"

    def _current_profile_name(self) -> str:
        return self.cmb_profile.currentData() or "default_landscape"

    def _on_avd_combo_changed(self) -> None:
        avd = self._current_avd()
        if not avd:
            return
        self.settings.last_avd = avd.name
        self.settings.save()
        ov = self.settings.get_overrides(avd.name)
        self._sync_orient_combo(ov.orientation_lock)
        self.stage.launchpad.set_avd_summary(avd, ov)
        if not self.running_emu:
            self._populate_profiles(ov.keymap_profile)
            self._apply_selected_profile()

    def _on_orient_combo_changed(self) -> None:
        mode = str(self.cmb_orient.currentData() or "auto")
        avd = self._current_avd()
        if avd:
            ov = self.settings.get_overrides(avd.name)
            ov.orientation_lock = mode
            self.settings.set_overrides(avd.name, ov)
        if mode in ("landscape", "portrait"):
            self._apply_view_orientation(mode, force=True)

    def _quick_flip_orientation(self) -> None:
        next_mode = "portrait" if self.current_view_mode == "landscape" else "landscape"
        self._sync_orient_combo(next_mode)
        self._on_orient_combo_changed()

    def _on_profile_combo_changed(self) -> None:
        prof_name = self._current_profile_name()
        avd = self._current_avd()
        if avd:
            ov = self.settings.get_overrides(avd.name)
            ov.keymap_profile = prof_name
            self.settings.set_overrides(avd.name, ov)
        if self.foreground_package and not self.is_system_screen:
            self.settings.package_profiles[self.foreground_package] = prof_name
            self.settings.save()
        self._apply_selected_profile()
        self.show_toast(f"Đã chuyển bộ phím: {prof_name}", "info", 1800)

    def _apply_selected_profile(self) -> None:
        prof = KeymapProfile.load(self._current_profile_name())
        if self.overlay:
            self.overlay.set_profile(prof)
        if self.keymapper:
            self.keymapper.set_profile(prof)

    def _create_new_keymap_profile(self) -> None:
        raw, ok = QInputDialog.getText(
            self, "Tạo Cấu hình Phím Mới", "Nhập tên cấu hình (ví dụ: genshin, clash_royale, afk_farm):"
        )
        if not ok or not raw.strip():
            return
        safe = "".join(c if (c.isalnum() or c in "_-") else "_" for c in raw.strip().lower())
        prof = KeymapProfile.create_default(orientation=self.current_view_mode)
        prof.name = safe
        prof.display_name = raw.strip()
        prof.save()
        if self.foreground_package and not self.is_system_screen:
            self.settings.package_profiles[self.foreground_package] = safe
            self.settings.save()
        self._populate_profiles(select_name=safe)
        self._on_profile_combo_changed()

    # ------------------------------------------------------------------
    # Dynamic Portrait <-> Landscape Switching & True 9:16 Window Morphing
    # ------------------------------------------------------------------

    def _apply_view_orientation(self, mode: str, force: bool = False) -> None:
        if mode not in ("portrait", "landscape"):
            return
        if mode == self.current_view_mode and not force:
            return

        self.current_view_mode = mode
        self._last_orient_switch_ts = time.monotonic()
        self._pending_orient = ""
        self._pending_orient_hits = 0
        avd = self.running_emu.avd if self.running_emu else self._current_avd()
        short_s = min(avd.width, avd.height) if avd else 900
        long_s = max(avd.width, avd.height) if avd else 1600

        if self.grpc and self.grpc.is_connected:
            self.grpc.set_physical_orientation(mode, short_s, long_s)

        if mode == "portrait":
            self.stage.set_aspect(short_s, long_s)
        else:
            self.stage.set_aspect(long_s, short_s)

        self._update_topbar_compactness()
        self._morph_window_for_orientation(mode, short_s, long_s)
        self._auto_select_profile_for_context()
        self._refresh_status_badge()
        QTimer.singleShot(80, self._sync_embedded_and_overlay)

    def _morph_window_for_orientation(self, mode: str, short_s: int, long_s: int) -> None:
        """Fit outer frameless window tightly to 9:16 portrait (zero black bars!) or 16:9 landscape."""
        if self.isFullScreen() or self.isMaximized() or not self.settings.auto_resize_window:
            return
        screen = self.screen() or QApplication.primaryScreen()
        if not screen:
            return
        avail = screen.availableGeometry()
        cur_geo = self.geometry()
        cx = cur_geo.center().x()
        cy = cur_geo.center().y()

        top_h = self.top_bar.height() if self.top_bar.isVisible() else 0
        side_w = self.sidebar.width() if self.sidebar.isVisible() else 0

        if mode == "portrait":
            target_h = min(900, int(avail.height() * 0.90))
            stage_h = max(460, target_h - top_h)
            stage_w = int(round(stage_h * (short_s / max(1, long_s))))
            # Compact frameless top bar fits comfortably down to ~360px -> true 9:16 edge-to-edge!
            target_w = max(360, stage_w + side_w)
        else:
            target_w = min(1340, int(avail.width() * 0.86))
            stage_w = max(640, target_w - side_w)
            stage_h = int(round(stage_w * (short_s / max(1, long_s))))
            target_h = min(int(avail.height() * 0.90), stage_h + top_h)

        self.layout().activate()
        target_w = max(target_w, self.minimumWidth())
        target_h = max(target_h, self.minimumHeight())

        nx = max(avail.left() + 8, min(cx - target_w // 2, avail.right() - target_w - 8))
        ny = max(avail.top() + 8, min(cy - target_h // 2, avail.bottom() - target_h - 8))
        self.setGeometry(nx, ny, target_w, target_h)

    def _auto_select_profile_for_context(self) -> None:
        if self.overlay and self.overlay.edit_mode:
            return
        pkg = self.foreground_package
        desired_prof: Optional[str] = None
        if pkg and not self.is_system_screen and pkg in self.settings.package_profiles:
            desired_prof = self.settings.package_profiles[pkg]
        else:
            cur_prof = self._current_profile_name()
            if cur_prof in ("default_landscape", "default_portrait", "default_gaming"):
                desired_prof = "default_portrait" if self.current_view_mode == "portrait" else "default_landscape"

        if desired_prof and desired_prof != self._current_profile_name():
            self._populate_profiles(select_name=desired_prof)
            self._apply_selected_profile()

    # ------------------------------------------------------------------
    # Emulator Lifecycle & Runtime Watcher
    # ------------------------------------------------------------------

    def toggle_emulator_power(self) -> None:
        if self.running_emu and self.running_emu.is_alive():
            self.stop_emulator()
        else:
            self._auto_cold_retried = False
            self.start_emulator(cold_boot=False)

    def start_emulator(self, cold_boot: bool = False) -> None:
        if self.running_emu and self.running_emu.is_alive():
            return
        avd = self._current_avd()
        if not avd:
            QMessageBox.warning(
                self,
                "Chưa có máy ảo",
                "Chưa tìm thấy máy ảo nào. Hãy mở Quản lý Máy ảo để tạo mới.",
            )
            return

        avd = self.sdk.ensure_rotatable_phone_panel(avd)
        self._populate_avds(select_name=avd.name)

        # Same AVD already running in another Chill Emu window -> QEMU would FATAL-exit immediately.
        launch_read_only = self.force_read_only
        busy_pids = [] if launch_read_only else find_running_avd_pids(avd.name)
        if busy_pids:
            _log.info("AVD %s already running (qemu pids=%s)", avd.name, busy_pids)
            ans = QMessageBox.question(
                self,
                "Máy ảo đang chạy ở cửa sổ khác",
                f"Máy ảo '{avd.name}' đang được mở ở một cửa sổ Chill Emu khác.\n\n"
                "Bạn có muốn mở thêm một 'Tab phụ chỉ đọc' (read-only, dùng chung tài khoản, "
                "không lưu thay đổi) không?\n\nChọn 'No' để hủy và dùng cửa sổ đang chạy.",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            launch_read_only = True

        ov = self.settings.get_overrides(avd.name)
        short_s, long_s = min(avd.width, avd.height), max(avd.width, avd.height)

        init_mode = ov.orientation_lock if ov.orientation_lock in ("portrait", "landscape") else "portrait"
        self.current_view_mode = init_mode
        if init_mode == "portrait":
            self.stage.set_aspect(short_s, long_s)
        else:
            self.stage.set_aspect(long_s, short_s)
        self._update_topbar_compactness()
        self._morph_window_for_orientation(init_mode, short_s, long_s)

        try:
            self.running_emu = self.launcher.start(
                avd,
                ov,
                cold_boot=cold_boot,
                force_read_only=launch_read_only,
                avd_home=self.sdk.avd_home,
            )
            _log.info(
                "Emulator started: avd=%s pid=%s cold_boot=%s ram=%sMB",
                avd.name,
                self.running_emu.process.pid,
                cold_boot,
                self.running_emu.effective_ram_mb,
            )
        except Exception as exc:
            _log.exception("Emulator start failed")
            QMessageBox.critical(self, "Không thể khởi động máy ảo", str(exc))
            return

        self.embedded_hwnd = 0
        self.qemu_pids = {self.running_emu.process.pid}
        self._boot_started_ts = time.monotonic()
        self._metrics_sampler.reset()
        self.foreground_package = ""
        self.is_system_screen = True

        self.cmb_avd.setEnabled(False)
        self.btn_power.setIcon(svg_icon("stop", "#fee2e2", "#ffffff", size=13))
        self.btn_power.setObjectName("DangerBtn")
        self.btn_power.style().unpolish(self.btn_power)
        self.btn_power.style().polish(self.btn_power)
        self._update_topbar_compactness()

        self.stage.launchpad.set_boot_stage(1)
        ro_tag = " [Tab Phụ 0GB]" if launch_read_only else ""
        boot_label = "Cold Boot" if cold_boot else "Đang khởi động"
        self._set_status_pill(f"◌ {boot_label} {avd.name}{ro_tag}...", "booting")
        self.setWindowTitle(f"Chill Emu — {avd.name}{ro_tag}")

        self.grpc = EmulatorGrpcClient(
            port=self.running_emu.grpc_port,
            on_text_focus_changed=lambda f: self._signals.textFocusChanged.emit(f),
            on_boot_completed=lambda: self._signals.bootCompleted.emit(),
        )
        self.grpc.display_width = short_s if init_mode == "portrait" else long_s
        self.grpc.display_height = long_s if init_mode == "portrait" else short_s
        self.grpc.connect()

        self.sync_bus = MultiInstanceSyncBus(
            avd_name=avd.name,
            console_port=self.running_emu.console_port,
            on_remote_touches=lambda pts: self.grpc.send_touches(pts) if self.grpc and self.grpc.is_connected else None,
            on_remote_key=lambda k: self.grpc.send_android_key(k) if self.grpc and self.grpc.is_connected else None,
        )
        self.sync_bus.start()
        self.sync_bus.set_mode(self._sync_mode)

        self.keymapper = KeymapperEngine(
            grpc_client=self.grpc,
            on_global_hotkey=lambda k: self._signals.globalHotkey.emit(k),
            on_toggle_state_changed=lambda s: self._signals.toggleStateChanged.emit(s),
            on_active_keys_changed=lambda s: self._signals.activeKeysChanged.emit(s),
            on_free_look_changed=lambda a: self._signals.freeLookChanged.emit(a),
            on_touches_sent=lambda pts: self.sync_bus.broadcast_touches(pts) if self.sync_bus else None,
            viewport_rect_provider=self._get_viewport_screen_rect,
            global_hotkeys=(
                self.settings.boss_key,
                self.settings.hotkey_fullscreen,
                self.settings.hotkey_hints,
            ),
        )
        self.keymapper.enabled = self.settings.keymap_enabled
        self.keymapper.system_bypass = True
        self.keymapper.set_profile(KeymapProfile.load(self._current_profile_name()))
        self.keymapper.start()

        self._monitor_tick_count = 0
        self._priority_throttled = False
        self._last_pkg_change_ts = time.monotonic()
        self._watcher_active = True
        threading.Thread(
            target=self._android_runtime_watcher_loop,
            args=(self.running_emu.adb_serial,),
            name="ChillEmu-StateWatcher",
            daemon=True,
        ).start()

    def _android_runtime_watcher_loop(self, adb_serial: str) -> None:
        rotation_unlocked = False
        try:
            while self._watcher_active and self.running_emu:
                if not (self.grpc and self.grpc.is_booted):
                    time.sleep(0.5)
                    continue
                if not rotation_unlocked:
                    self.sdk.configure_guest_auto_rotation(adb_serial)
                    rotation_unlocked = True
                state = self.sdk.poll_runtime_state(adb_serial)
                if state is not None and self._watcher_active:
                    self._signals.runtimeStateUpdated.emit(state)

                if not self.isVisible() or self.isMinimized():
                    sleep_s = 3.0
                elif (
                    self.is_system_screen
                    or self.ime_visible
                    or (time.monotonic() - self._last_pkg_change_ts) < 5.0
                ):
                    sleep_s = 0.85
                else:
                    sleep_s = 1.8
                time.sleep(sleep_s)
        finally:
            self.sdk.close_adb(adb_serial)

    def stop_emulator(self, wait_sync: bool = False) -> None:
        _log.info(
            "stop_emulator(wait_sync=%s, running=%s)\n%s",
            wait_sync,
            bool(self.running_emu),
            "".join(traceback.format_stack(limit=6)[:-1]),
        )
        self._watcher_active = False
        if self.overlay and self.overlay.edit_mode:
            self.overlay.set_edit_mode(False)
            self.btn_edit_km.setChecked(False)
        if self.overlay:
            self.overlay.set_owner_hwnd(0)
            self.overlay.set_perf_text("")
            self.overlay.hide()
        self._perf_summary = ""
        self.stage.perf_hud.hide()
        self.stage.toast.hide()
        self._toast_active = False

        if self.keymapper:
            self.keymapper.stop()
            self.keymapper = None

        if self.sync_bus:
            self.sync_bus.stop()
            self.sync_bus = None

        emu = self.running_emu
        self.running_emu = None

        if emu:
            self.sdk.close_adb(emu.adb_serial)

        graceful = False
        if self.grpc:
            short_s = min(emu.avd.width, emu.avd.height) if emu else 900
            long_s = max(emu.avd.width, emu.avd.height) if emu else 1600
            self.grpc.set_physical_orientation("portrait", short_s, long_s)

        if self.embedded_hwnd:
            # Post WM_CLOSE to EmulatorQtWindow so QEMU saves a clean RUNNING Quickboot snapshot
            graceful = detach_embedded_window(self.embedded_hwnd, send_close=True)
            self.embedded_hwnd = 0

        if self.grpc:
            if not graceful:
                graceful = self.grpc.request_graceful_shutdown()
            self.grpc.close()
            self.grpc = None

        if emu and emu.is_alive():
            # Saving a multi-GB Quickboot snapshot can take 10-20s on HDD/low RAM: never kill QEMU early,
            # otherwise 'default_boot' is truncated and every next launch falls back to a slow cold boot.
            if wait_sync:
                self.hide()
                QApplication.processEvents()
                emu.wait_and_reap(graceful=graceful, timeout=15.0)
            else:
                threading.Thread(
                    target=emu.wait_and_reap,
                    args=(graceful, 25.0),
                    daemon=True,
                ).start()

        self.qemu_pids.clear()
        self._priority_throttled = False
        self._reset_stopped_ui()

    def _reset_stopped_ui(self) -> None:
        self.stage.embed_host.hide()
        self.stage.launchpad.set_boot_stage(0)
        self.stage.launchpad.show()

        self.cmb_avd.setEnabled(True)
        self.btn_power.setIcon(svg_icon("play", "#ffffff", "#ffffff", size=13))
        self.btn_power.setObjectName("PrimaryBtn")
        self.btn_power.style().unpolish(self.btn_power)
        self.btn_power.style().polish(self.btn_power)
        self._update_topbar_compactness()

        self._set_status_pill("● Đang tắt", "off")
        self.setWindowTitle("Chill Emu — Android Gaming PC")
        if self.overlay:
            self.overlay.hide()

    def _on_runtime_state_updated(self, state: AndroidRuntimeState) -> None:
        if not self.running_emu:
            return

        pkg_changed = bool(state.foreground_package and (state.foreground_package != self.foreground_package))
        if state.foreground_package:
            if pkg_changed:
                self._last_pkg_change_ts = time.monotonic()
            self.foreground_package = state.foreground_package

        # Evaluate system/store state against persistent foreground_package so transient empty focus never flickers HUD!
        effective_sys = AndroidRuntimeState(foreground_package=self.foreground_package).is_system_or_store
        self.is_system_screen = effective_sys if self.foreground_package else True
        self.ime_visible = state.ime_visible

        if self.keymapper:
            should_bypass = self.is_system_screen or self.ime_visible
            if should_bypass and not self.keymapper.system_bypass:
                self.keymapper.release_held_keys_only()
            self.keymapper.system_bypass = should_bypass

        lock_mode = str(self.cmb_orient.currentData() or "auto")
        if lock_mode in ("portrait", "landscape"):
            if lock_mode != self.current_view_mode:
                self._apply_view_orientation(lock_mode)
        else:
            # Ignore transient dialog/overlay packages so they never flip the underlying game/launcher!
            transient_overlays = (
                "com.google.android.gms",
                "com.google.android.gsf",
                "com.android.permissioncontroller",
                "com.google.android.permissioncontroller",
                "com.google.android.inputmethod",
                "com.google.android.packageinstaller",
            )
            is_transient_pkg = self.foreground_package.lower().startswith(transient_overlays)
            req = state.desired_orientation
            if not is_transient_pkg and req in ("portrait", "landscape") and req != self.current_view_mode:
                if req == self._pending_orient:
                    self._pending_orient_hits += 1
                else:
                    self._pending_orient = req
                    self._pending_orient_hits = 1
                # Require 2 consecutive matching polls + 2.5s cooldown to prevent orientation ping-pong!
                if (
                    self._pending_orient_hits >= 2
                    and (time.monotonic() - self._last_orient_switch_ts) >= 2.5
                ):
                    self._apply_view_orientation(req)
                elif pkg_changed:
                    self._auto_select_profile_for_context()
            else:
                self._pending_orient = ""
                self._pending_orient_hits = 0
                if pkg_changed:
                    self._auto_select_profile_for_context()

        if self.grpc and state.cur_width > 0 and state.cur_height > 0:
            if (self.current_view_mode == "landscape" and state.cur_width >= state.cur_height) or (
                self.current_view_mode == "portrait" and state.cur_height >= state.cur_width
            ):
                self.grpc.display_width = state.cur_width
                self.grpc.display_height = state.cur_height

        if not self._toast_active:
            self._refresh_status_badge()

    def _on_host_clipboard_changed(self) -> None:
        if not (self.grpc and self.grpc.is_connected):
            return
        if not (self.is_system_screen or self.ime_visible or self._window_focused):
            return
        clip = QApplication.clipboard()
        if clip is None:
            return
        clip_txt = clip.text()
        if clip_txt and len(clip_txt) < 2048 and clip_txt != self._last_synced_clip:
            self._last_synced_clip = clip_txt
            self.grpc.set_clipboard(clip_txt)

    def _apply_eco_priority(self, hidden: bool) -> None:
        if not self.running_emu or not self.qemu_pids:
            return
        ov = self.settings.get_overrides(self.running_emu.avd.name)
        want_low = hidden and ov.throttle_when_hidden
        if want_low != self._priority_throttled:
            self._priority_throttled = want_low
            set_process_tree_priority(self.qemu_pids, low=want_low)

    def _on_perf_tick(self) -> None:
        self.stage.perf_hud.hide()
        if not self.overlay:
            return
        if not self.settings.show_perf_hud or not self.running_emu or not self.embedded_hwnd or not self.isVisible():
            if self._perf_summary:
                self._perf_summary = ""
                if not self._toast_active:
                    self._refresh_status_badge()
            self.overlay.set_perf_text("")
            return
        ov = self.settings.get_overrides(self.running_emu.avd.name)
        cpu_pct, ram_mb = self._metrics_sampler.sample(self.qemu_pids)
        ram_str = f"{ram_mb / 1024.0:.2f}GB" if ram_mb >= 1024 else f"{ram_mb:.0f}MB"
        parts = [f"{ov.vsync_fps}Hz", f"CPU {cpu_pct:.1f}%", f"RAM {ram_str}"]
        if self.overlay.active_toggle_ids:
            parts.append(f"AFK×{len(self.overlay.active_toggle_ids)}")
        if self._sync_mode != "off":
            parts.append("MASTER" if self._sync_mode == "master" else "SLAVE")
        self._perf_summary = " • ".join(parts)

        # Only draw perf text on translucent overlay when gameplay HUD is already active;
        # otherwise show telemetry cleanly in the TopBar StatusPill (zero Vulkan overlay churn!).
        overlay_hud_needed = not self.is_system_screen and (
            self.overlay.edit_mode
            or self.settings.show_keymap_hints
            or self.overlay.free_look_active
            or bool(self.overlay.active_toggle_ids)
        )
        self.overlay.set_perf_text(self._perf_summary if overlay_hud_needed else "")
        if not self._toast_active:
            self._refresh_status_badge()
        self._sync_overlay_only(app_focused=self._window_focused)

    def _on_monitor_tick(self) -> None:
        if not self.running_emu:
            return
        if not self.running_emu.is_alive():
            dead_emu = self.running_emu
            was_booted = bool(self.grpc and self.grpc.is_booted)
            alive_duration = time.monotonic() - self._boot_started_ts
            rc = dead_emu.exit_code()
            _log.warning(
                "Emulator process exited by itself: rc=%s alive=%.1fs booted=%s\nLast QEMU log:\n%s",
                rc,
                alive_duration,
                was_booted,
                "\n".join(dead_emu.get_recent_logs(25)),
            )
            self.stop_emulator()

            # Self-heal poisoned Quickboot snapshots (when VM exits within <18s of launch after loading snapshot)
            reason, fallback_gpu = dead_emu.diagnose_failure()
            if (
                fallback_gpu == "CORRUPT_SNAPSHOT_FALLBACK" or (was_booted and alive_duration < 18.0)
            ) and not self._auto_cold_retried:
                self._auto_cold_retried = True
                self.sdk.clear_avd_snapshots(dead_emu.avd.name)
                self.show_toast(
                    f"Đã tự dọn Snapshot lỗi của {dead_emu.avd.name} — đang khởi động sạch...",
                    "warning",
                    3500,
                )
                QTimer.singleShot(300, lambda: self.start_emulator(cold_boot=True))
                return

            if not was_booted or (rc is not None and rc != 0):
                if fallback_gpu == "AVD_ALREADY_RUNNING":
                    QMessageBox.information(self, "Máy ảo đang chạy ở cửa sổ khác", reason)
                elif fallback_gpu == "LOW_RAM_FALLBACK":
                    ans = QMessageBox.question(
                        self,
                        "Thiếu RAM trống — Tự động bật Chế độ Máy Yếu?",
                        f"{reason}\n\nBạn có muốn tự động hạ máy ảo '{dead_emu.avd.name}' xuống 1.5GB RAM (540p • Low-RAM) và khởi động lại ngay không?",
                    )
                    if ans == QMessageBox.StandardButton.Yes:
                        self._apply_low_ram_profile_quick(dead_emu.avd)
                        QTimer.singleShot(250, lambda: self.start_emulator(cold_boot=True))
                elif fallback_gpu:
                    ans = QMessageBox.question(
                        self,
                        "Lỗi khởi động GPU — Tự động chuyển chế độ?",
                        f"{reason}\n\nBạn có muốn chuyển chế độ đồ họa sang '{fallback_gpu}' và khởi động lại ngay không?",
                    )
                    if ans == QMessageBox.StandardButton.Yes:
                        ov = self.settings.get_overrides(dead_emu.avd.name)
                        ov.gpu_mode = fallback_gpu
                        self.settings.set_overrides(dead_emu.avd.name, ov)
                        QTimer.singleShot(200, lambda: self.start_emulator(cold_boot=False))
                else:
                    QMessageBox.warning(self, "Emulator đã dừng đột ngột", reason)
            return

        self._monitor_tick_count += 1

        if not self.embedded_hwnd or not is_window_valid(self.embedded_hwnd):
            self.embedded_hwnd = 0
            found = find_emulator_windows(
                self.running_emu.process.pid, self.running_emu.console_port
            )
            if found:
                self.qemu_pids = found.qemu_pids
                hide_stock_toolbars(found.tool_hwnds)
                if found.main_hwnd:
                    self.embedded_hwnd = found.main_hwnd
                    self.stage.toast.hide()
                    self.stage.perf_hud.hide()
                    self.stage.launchpad.hide()
                    self.stage.embed_host.show()
                    embed_window_as_child(
                        self.embedded_hwnd,
                        int(self.stage.embed_host.winId()),
                        self.stage.embed_host.width(),
                        self.stage.embed_host.height(),
                        owner_hwnd=int(self.winId()),
                    )
                    if self.overlay:
                        self.overlay.set_owner_hwnd(self.embedded_hwnd)
                    self._sync_embedded_and_overlay()
                    if not (self.grpc and self.grpc.is_booted):
                        self._set_status_pill("◌ Đang khởi động Android...", "booting")
                else:
                    self.stage.launchpad.set_boot_stage(2)
        else:
            if not self.isVisible() or self.isMinimized():
                set_docked_window_visible(self.embedded_hwnd, False)
            else:
                set_docked_window_visible(self.embedded_hwnd, True)
                if self._monitor_tick_count % 20 == 0:
                    stray_tools = find_stock_toolbars_for_pids(self.qemu_pids, exclude_hwnd=self.embedded_hwnd)
                    if stray_tools:
                        hide_stock_toolbars(stray_tools)
                top_modal = QApplication.activePopupWidget() or QApplication.activeModalWidget()
                behind_hwnd = int(top_modal.winId()) if top_modal is not None else 0
                if behind_hwnd or self._monitor_tick_count % 3 == 0:
                    ensure_embedded_geometry(
                        self.embedded_hwnd,
                        int(self.stage.embed_host.winId()),
                        self.stage.embed_host.width(),
                        self.stage.embed_host.height(),
                        owner_hwnd=int(self.winId()),
                        behind_hwnd=behind_hwnd,
                    )

        # Auto-close stock 'Compatibility Warnings' popup (16GB RAM hint) so it never blocks or jumps around
        if self.qemu_pids and (
            (time.monotonic() - self._boot_started_ts) < 90.0 or self._monitor_tick_count % 20 == 0
        ):
            if dismiss_emulator_popups(self.qemu_pids, main_hwnd=self.embedded_hwnd):
                _log.info("Auto-closed stock emulator popup")

        if self.keymapper and self.overlay:
            allowed_hwnds = {
                int(self.winId()),
                int(self.stage.embed_host.winId()),
                int(self.overlay.winId()),
            }
            if self.embedded_hwnd:
                allowed_hwnds.add(self.embedded_hwnd)
            focused = (
                self.isVisible()
                and not self.isMinimized()
                and is_our_window_foreground(allowed_hwnds, self.qemu_pids)
            )
            if focused:
                self._unfocused_ticks = 0
                if not self._window_focused:
                    self._window_focused = True
                    self._on_host_clipboard_changed()
            else:
                self._unfocused_ticks += 1
                if self._unfocused_ticks >= 3:
                    self._window_focused = False

            self.keymapper.set_focus_state(focused)
            self._sync_overlay_only(app_focused=(focused or self._unfocused_ticks < 3))

    def _sync_embedded_and_overlay(self) -> None:
        if self.embedded_hwnd and self.isVisible() and not self.isMinimized():
            top_modal = QApplication.activePopupWidget() or QApplication.activeModalWidget()
            behind_hwnd = int(top_modal.winId()) if top_modal is not None else 0
            resize_embedded_window(
                self.embedded_hwnd,
                self.stage.embed_host.width(),
                self.stage.embed_host.height(),
                container_hwnd=int(self.stage.embed_host.winId()),
                behind_hwnd=behind_hwnd,
            )
        self._sync_overlay_only(app_focused=True)

    def _sync_overlay_only(self, app_focused: bool = True) -> None:
        if not self.overlay:
            return
        if not self.running_emu or not self.embedded_hwnd or not self.isVisible() or self.isMinimized():
            self.overlay.hide()
            return
        if self.is_system_screen and not self.overlay.edit_mode and not self.overlay.perf_text:
            if self.overlay.isVisible():
                self.overlay.hide()
            return
        if not app_focused and not self.overlay.edit_mode:
            if self.overlay.isVisible():
                self.overlay.hide()
            return
        top_left = self.stage.embed_host.mapToGlobal(QPoint(0, 0))
        self.overlay.sync_to_viewport(
            top_left,
            self.stage.embed_host.width(),
            self.stage.embed_host.height(),
            visible=True,
        )

    # ------------------------------------------------------------------
    # Event Handlers, Settings & Sidebar Tools
    # ------------------------------------------------------------------

    def _set_status_pill(self, text: str, state: str) -> None:
        if self.lbl_status.text() != text:
            self.lbl_status.setText(text)
        if state != self._last_pill_state:
            self._last_pill_state = state
            self.lbl_status.setProperty("state", state)
            self.lbl_status.style().unpolish(self.lbl_status)
            self.lbl_status.style().polish(self.lbl_status)

    def _refresh_status_badge(self) -> None:
        if not self.running_emu or not (self.grpc and self.grpc.is_booted):
            return
        if self._sync_mode == "master":
            peers = self.sync_bus.active_peer_count() if self.sync_bus else 0
            self._set_status_pill(f"⇄ Sync Master ({peers} máy)", "sync")
            return
        if self._sync_mode == "slave":
            self._set_status_pill("⇄ Sync Slave (Đang nhận)", "sync")
            return
        if self.overlay and self.overlay.active_toggle_ids:
            n = len(self.overlay.active_toggle_ids)
            self._set_status_pill(f"⚡ AFK Auto ({n})", "ready")
            return
        if (self.grpc and self.grpc.text_input_focused) or self.ime_visible:
            self._set_status_pill("⌨ Gõ phím tự nhiên", "typing")
            return
        if self.foreground_package.startswith(("com.android.vending", "com.google.android.gms")):
            self._set_status_pill("Play Store", "typing")
            return
        ov = self.settings.get_overrides(self.running_emu.avd.name)
        if self.settings.show_perf_hud and self._perf_summary:
            self._set_status_pill(f"● {self._perf_summary}", "ready")
            return
        orient_lbl = "9:16" if self.current_view_mode == "portrait" else "16:9"
        ro_lbl = " • 0GB" if (self.force_read_only or ov.read_only) else ""
        self._set_status_pill(f"● {orient_lbl} • {ov.vsync_fps}Hz{ro_lbl}", "ready")

    def _on_boot_completed(self) -> None:
        _log.info("Android boot completed (%.1fs)", time.monotonic() - self._boot_started_ts)
        if not self.running_emu:
            return
        if self.grpc and self.grpc.is_connected:
            avd = self.running_emu.avd
            short_s, long_s = min(avd.width, avd.height), max(avd.width, avd.height)
            self.grpc.set_physical_orientation(self.current_view_mode, short_s, long_s)
        self._refresh_status_badge()
        self.show_toast(f"✓ {self.running_emu.avd.name} đã sẵn sàng!", "success", 2200)

    def _on_text_focus_changed(self, focused: bool) -> None:
        if focused and self.keymapper:
            self.keymapper.release_held_keys_only()
        self._refresh_status_badge()

    def _on_toggle_state_changed(self, active_ids: Set[str]) -> None:
        if self.overlay:
            self.overlay.set_active_toggles(active_ids)
        self._refresh_status_badge()

    def _on_active_keys_changed(self, active_keys: Set[str]) -> None:
        if self.overlay and hasattr(self.overlay, "set_pressed_keys"):
            self.overlay.set_pressed_keys(active_keys)

    def _on_free_look_changed(self, active: bool) -> None:
        if self.overlay:
            self.overlay.set_free_look_active(active)
            self._sync_overlay_only(app_focused=True)
        if active:
            tk = self.keymapper.profile.free_look.toggle_key if self.keymapper else "ALT"
            self.show_toast(f"FPS Mouse Look ĐÃ BẬT — nhấn {tk} để thả chuột", "info", 2200)
        else:
            self.show_toast("Đã thả chuột (FPS Mouse Look TẮT)", "info", 1500)

    def _on_overlay_opacity_changed(self, opacity: float) -> None:
        self.settings.hint_opacity = opacity

    def _get_viewport_screen_rect(self) -> Optional[tuple[int, int, int, int]]:
        if not self.stage.embed_host.isVisible():
            return None
        return get_client_screen_rect(int(self.stage.embed_host.winId()))

    def _show_sync_menu(self) -> None:
        menu = QMenu(self)
        act_off = menu.addAction(f"{'✓ ' if self._sync_mode == 'off' else '   '}Tắt đồng bộ Multi-Instance")
        act_master = menu.addAction(f"{'✓ ' if self._sync_mode == 'master' else '   '}Chế độ Master (Phát thao tác tới các cửa sổ Slave)")
        act_slave = menu.addAction(f"{'✓ ' if self._sync_mode == 'slave' else '   '}Chế độ Slave (Nhận thao tác từ cửa sổ Master)")
        chosen = menu.exec(self.btn_sync.mapToGlobal(QPoint(-220, 0)))
        if chosen == act_off:
            self._set_sync_mode("off")
        elif chosen == act_master:
            self._set_sync_mode("master")
        elif chosen == act_slave:
            self._set_sync_mode("slave")
        else:
            self.btn_sync.setChecked(self._sync_mode != "off")

    def _set_sync_mode(self, mode: str) -> None:
        self._sync_mode = mode
        self.btn_sync.setChecked(mode != "off")
        if self.sync_bus:
            self.sync_bus.set_mode(mode)
        self._refresh_status_badge()
        if mode == "master":
            peers = self.sync_bus.active_peer_count() if self.sync_bus else 0
            self.show_toast(f"Đã bật Sync Master (đang tìm thấy {peers} cửa sổ Slave)", "success", 2400)
        elif mode == "slave":
            self.show_toast("Đã bật Sync Slave — sẵn sàng nhận thao tác từ Master", "info", 2400)
        else:
            self.show_toast("Đã tắt đồng bộ Multi-Instance", "info", 1600)

    def _on_global_hotkey(self, key_name: str) -> None:
        _log.info("Global hotkey: %s", key_name)
        if key_name == self.settings.hotkey_fullscreen:
            self.toggle_fullscreen()
        elif key_name == self.settings.hotkey_hints:
            self.toggle_keymap_hints()
        elif key_name == self.settings.boss_key:
            self._boss_hide_to_tray()

    def _toggle_keymapper_enabled(self) -> None:
        enabled = self.btn_km_toggle.isChecked()
        self.settings.keymap_enabled = enabled
        self.settings.save()
        if self.keymapper:
            self.keymapper.enabled = enabled
            if not enabled:
                self.keymapper.release_all_touches()
        self._refresh_km_toggle_style()
        self.show_toast("Đã BẬT gán phím chơi game" if enabled else "Đã TẮT gán phím", "info", 1600)

    def _refresh_km_toggle_style(self) -> None:
        on = self.btn_km_toggle.isChecked()
        self.btn_km_toggle.setText(" Phím: BẬT" if on else " Phím: TẮT")
        self.btn_km_toggle.setStyleSheet(
            "background-color: #065f46; border-color: #10b981; color: #ecfdf5;"
            if on
            else "background-color: #162033; border-color: #334155; color: #94a3b8;"
        )

    def _toggle_sidebar_visible(self) -> None:
        vis = self.btn_toggle_sidebar.isChecked()
        self.settings.sidebar_visible = vis
        self.settings.save()
        self.sidebar.setVisible(vis)
        QTimer.singleShot(30, self._sync_embedded_and_overlay)

    def _toggle_perf_hud(self) -> None:
        on = self.btn_perf_hud.isChecked()
        self.settings.show_perf_hud = on
        self.settings.save()
        if on:
            self._on_perf_tick()
            self.show_toast("Đã bật Mini Performance HUD", "info", 1600)
        else:
            self.stage.perf_hud.hide()
            if self.overlay:
                self.overlay.set_perf_text("")
                self._sync_overlay_only(app_focused=self._window_focused)

    def _open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self.settings, parent=self)
        dlg.settingsSaved.connect(lambda: self._apply_settings_live(show_toast=True))
        dlg.exec()

    def _apply_settings_live(self, show_toast: bool = True) -> None:
        new_avd_home = self.sdk.set_avd_home(self.settings.avd_home_path)
        if not self.running_emu:
            self._populate_avds(select_name=self.settings.last_avd)

        self.sidebar.setVisible(self.settings.sidebar_visible)
        self.btn_toggle_sidebar.setChecked(self.settings.sidebar_visible)
        self.btn_perf_hud.setChecked(self.settings.show_perf_hud)
        if not self.settings.show_perf_hud:
            self.stage.perf_hud.hide()
            if self.overlay:
                self.overlay.set_perf_text("")

        self.btn_fullscreen.setToolTip(f"Toàn màn hình ({self.settings.hotkey_fullscreen})")
        self.btn_hints.setToolTip(f"Ẩn / Hiện gợi ý phím ({self.settings.hotkey_hints})")
        self.btn_boss_key.setToolTip(f"Boss Key: Ẩn xuống khay hệ thống ({self.settings.boss_key})")

        if self.overlay:
            self.overlay.hint_opacity = self.settings.hint_opacity
            self.overlay.update()
        if self.keymapper:
            self.keymapper.set_global_hotkeys(
                (self.settings.boss_key, self.settings.hotkey_fullscreen, self.settings.hotkey_hints)
            )
        if show_toast:
            self.show_toast("Đã lưu và áp dụng cài đặt mới", "success", 2000)

    def _open_log_viewer(self) -> None:
        if self.running_emu:
            lines = self.running_emu.get_recent_logs(200)
            title = f"Log Emulator — {self.running_emu.avd.name} (:{self.running_emu.console_port})"
            log_path = self.running_emu.log_path
        else:
            lines = []
            title = "Log Emulator"
            log_path = None
        LogViewerDialog(title, lines, log_path=log_path, parent=self).exec()

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.top_bar.show()
            if self._pre_fullscreen_sidebar:
                self.sidebar.show()
            self.showNormal()
        else:
            self._pre_fullscreen_sidebar = self.sidebar.isVisible()
            self.top_bar.hide()
            self.sidebar.hide()
            self.showFullScreen()
            self.show_toast(f"Nhấn {self.settings.hotkey_fullscreen} để thoát Toàn màn hình", "info", 2000)
        QTimer.singleShot(50, self._sync_embedded_and_overlay)

    def toggle_keymap_editor(self) -> None:
        if not self.running_emu or not self.embedded_hwnd or not self.overlay:
            self.btn_edit_km.setChecked(False)
            self.show_toast("Hãy khởi động máy ảo trước để chỉnh phím trực tiếp!", "warning", 2600)
            return
        entering = not self.overlay.edit_mode
        if self.keymapper:
            self.keymapper.edit_mode = entering
            self.keymapper.release_all_touches()
        self.btn_edit_km.setChecked(entering)
        self._sync_overlay_only(app_focused=True)
        self.overlay.set_edit_mode(entering)

    def _on_overlay_saved_profile(self, prof: KeymapProfile) -> None:
        prof.orientation = self.current_view_mode
        prof.save()
        if self.foreground_package and not self.is_system_screen:
            self.settings.package_profiles[self.foreground_package] = prof.name
            self.settings.save()
        if self.keymapper:
            self.keymapper.set_profile(prof)
        if self.overlay:
            self.settings.hint_opacity = self.overlay.hint_opacity
            self.settings.save()
        self.show_toast(f"Đã lưu bộ phím '{prof.name}'", "success", 2000)

    def _on_overlay_edit_finished(self) -> None:
        self.btn_edit_km.setChecked(False)
        if self.keymapper:
            self.keymapper.edit_mode = False
        self._sync_overlay_only(app_focused=True)

    def toggle_keymap_hints(self) -> None:
        if not self.overlay:
            return
        self.settings.show_keymap_hints = not self.overlay.show_hints
        self.settings.save()
        self.overlay.show_hints = self.settings.show_keymap_hints
        self.btn_hints.setChecked(self.settings.show_keymap_hints)
        self.btn_hints.setIcon(
            svg_icon("eye" if self.settings.show_keymap_hints else "eye_off", "#94a3b8", "#38bdf8", size=17)
        )
        self._sync_overlay_only(app_focused=True)

    def _paste_host_clipboard(self) -> None:
        if not self.grpc or not self.grpc.is_connected:
            self.show_toast("Máy ảo chưa kết nối để dán chữ", "warning", 1800)
            return
        txt = QApplication.clipboard().text()
        if not txt:
            self.show_toast("Clipboard Windows đang trống", "warning", 1800)
            return
        self.grpc.set_clipboard(txt)
        self.grpc.send_text(txt)
        self.show_toast("Đã dán chữ từ Clipboard vào Android", "success", 1800)

    def _open_vault_dialog(self) -> None:
        CredentialVaultDialog(self.vault, parent=self).exec()

    def _show_vault_menu(self) -> None:
        """Popup 1-click Quick-Fill menu for DPAPI accounts (Email, Password, live 6-digit TOTP)."""
        self.vault.load()
        menu = QMenu(self)
        if not self.vault.accounts:
            act_empty = menu.addAction("Chưa có tài khoản lưu sẵn")
            act_empty.setEnabled(False)
        else:
            for acc in self.vault.accounts:
                sub = menu.addMenu(f"🔑 {acc.label}")
                if acc.username:
                    act_u = sub.addAction(f"Điền Tài khoản ({acc.username})")
                    act_u.triggered.connect(
                        lambda _c=False, a=acc: self._quick_fill_text(a.username, f"Tài khoản ({a.label})", send_enter=True)
                    )
                if acc.password:
                    act_p = sub.addAction("Điền Mật khẩu (+ Enter)")
                    act_p.triggered.connect(
                        lambda _c=False, a=acc: self._quick_fill_text(a.password, f"Mật khẩu ({a.label})", send_enter=True)
                    )
                if acc.has_totp:
                    try:
                        code, rem = generate_totp(acc.totp_secret)
                        act_t = sub.addAction(f"Điền Mã 2FA: {code} (còn {rem}s)")
                        act_t.triggered.connect(
                            lambda _c=False, a=acc: self._quick_fill_totp(a)
                        )
                    except Exception:
                        pass

        menu.addSeparator()
        act_mgr = menu.addAction("⚙ Quản lý Hộp khóa Tài khoản & 2FA...")
        act_mgr.triggered.connect(self._open_vault_dialog)
        menu.exec(self.btn_vault.mapToGlobal(QPoint(-230, 0)))

    def _quick_fill_text(self, text: str, label: str, send_enter: bool = False) -> None:
        if not text:
            return
        QApplication.clipboard().setText(text)
        if not self.grpc or not self.grpc.is_connected:
            self.show_toast(f"Đã chép {label} vào Clipboard (máy ảo chưa bật)", "info", 2000)
            return
        self.grpc.set_clipboard(text)
        self.grpc.send_text(text)
        if send_enter:
            QTimer.singleShot(90, lambda: self.grpc.send_android_key("Enter") if self.grpc else None)
        self.show_toast(f"Đã điền nhanh {label}", "success", 1800)

    def _quick_fill_totp(self, acc: VaultAccount) -> None:
        try:
            code, rem = generate_totp(acc.totp_secret)
        except Exception:
            self.show_toast("Khóa 2FA không hợp lệ", "error", 2000)
            return
        self._quick_fill_text(code, f"Mã 2FA {code} (còn {rem}s)", send_enter=True)

    def _prompt_install_apk(self) -> None:
        if not self.running_emu:
            self.show_toast("Hãy khởi động máy ảo trước khi cài APK", "warning", 2200)
            return
        file_str, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn file APK / XAPK để cài vào máy ảo",
            str(Path.home() / "Downloads"),
            "Android Packages (*.apk *.xapk *.apks *.apkm)",
        )
        if file_str:
            self._install_apk_file(Path(file_str))

    def _install_apk_file(self, path: Path) -> None:
        if not self.running_emu:
            self.show_toast("Hãy khởi động máy ảo trước khi cài APK", "warning", 2200)
            return
        serial = self.running_emu.adb_serial
        self._set_status_pill(f"Đang cài {path.name}...", "booting")
        self.show_toast(f"Đang cài đặt {path.name}...", "info", 3000)

        def _worker() -> None:
            ok, msg = self.sdk.install_package(serial, path)
            self._signals.apkInstallFinished.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_apk_install_finished(self, ok: bool, msg: str) -> None:
        self._refresh_status_badge()
        if ok:
            self.show_toast(msg, "success", 3500)
        else:
            self.show_toast("Cài đặt APK/XAPK thất bại", "error", 3500)
            QMessageBox.warning(self, "Lỗi cài đặt APK/XAPK", msg)

    def _open_play_store(self) -> None:
        if self.running_emu:
            threading.Thread(
                target=self.sdk.open_play_store,
                args=(self.running_emu.adb_serial,),
                daemon=True,
            ).start()
            self.show_toast("Đang mở Google Play Store...", "info", 1800)

    def _take_screenshot(self) -> None:
        if not self.grpc or not self.grpc.is_connected:
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = self.settings.resolved_screenshots_dir() / f"ChillEmu_{stamp}.png"
        if self.grpc.take_screenshot(out):
            self.show_toast(f"Đã lưu ảnh chụp: {out.name}", "success", 2800)

    def _shake_device(self) -> None:
        if self.grpc:
            self.grpc.trigger_shake()
            self.show_toast("Đã lắc thiết bị", "info", 1400)

    def _send_hw_key(self, key_name: str) -> None:
        if self.grpc:
            self.grpc.send_android_key(key_name)
        if self.sync_bus:
            self.sync_bus.broadcast_hw_key(key_name)

    def _open_instance_manager(self) -> None:
        cur = self._current_avd()
        dlg = InstanceManagerDialog(
            sdk=self.sdk,
            settings=self.settings,
            active_avd_name=cur.name if cur else None,
            is_running=bool(self.running_emu and self.running_emu.is_alive()),
            parent=self,
        )
        dlg.instancesChanged.connect(lambda preferred: self._populate_avds(preferred or self.settings.last_avd))
        dlg.exec()

    def _boss_hide_to_tray(self) -> None:
        if self.keymapper:
            self.keymapper.release_held_keys_only()
        if self.overlay:
            self.overlay.hide()
        if self.embedded_hwnd:
            set_docked_window_visible(self.embedded_hwnd, False)
        self.hide()
        self._apply_eco_priority(hidden=True)
        self.tray.showMessage(
            "Chill Emu đang chạy ẩn",
            "Nhấn đúp biểu tượng ở khay hệ thống (System Tray) để mở lại.",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def _restore_from_tray(self) -> None:
        self._apply_eco_priority(hidden=False)
        self.showNormal()
        if self.embedded_hwnd:
            set_docked_window_visible(self.embedded_hwnd, True)
        self.activateWindow()
        self.raise_()
        QTimer.singleShot(80, self._sync_embedded_and_overlay)

    # ------------------------------------------------------------------
    # Window Events
    # ------------------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_topbar_compactness()
        self._sync_embedded_and_overlay()

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._sync_embedded_and_overlay()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized():
                self._apply_eco_priority(hidden=True)
                if self.overlay:
                    self.overlay.hide()
                if self.embedded_hwnd:
                    set_docked_window_visible(self.embedded_hwnd, False)
            else:
                self._apply_eco_priority(hidden=False)
                if self.embedded_hwnd:
                    set_docked_window_visible(self.embedded_hwnd, True)
                QTimer.singleShot(60, self._sync_embedded_and_overlay)

    def closeEvent(self, event: QCloseEvent) -> None:
        _log.info(
            "MainWindow.closeEvent(spontaneous=%s, close_to_tray=%s, force_quit=%s)",
            event.spontaneous(),
            self.settings.close_to_tray,
            self._force_quit,
        )
        if self.settings.close_to_tray and not self._force_quit:
            event.ignore()
            self._boss_hide_to_tray()
            return
        self._monitor_timer.stop()
        self._perf_timer.stop()
        self._toast_revert_timer.stop()
        self.stop_emulator(wait_sync=True)
        if self.overlay:
            self.overlay.close()
            self.overlay = None
        self.tray.hide()
        super().closeEvent(event)
