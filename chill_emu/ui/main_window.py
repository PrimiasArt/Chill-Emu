"""Main BlueStacks-style Gaming Shell Window for Chill Emu (Dynamic Portrait/Landscape + Play Store)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Optional, Set

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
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

from chill_emu.backend.emulator_proc import EmulatorLauncher, RunningEmulator
from chill_emu.backend.grpc_client import EmulatorGrpcClient
from chill_emu.backend.sdk_manager import AndroidRuntimeState, AvdInfo, SdkManager
from chill_emu.backend.win32_embed import (
    detach_embedded_window,
    embed_window_as_child,
    ensure_embedded_geometry,
    find_emulator_windows,
    hide_stock_toolbars,
    is_our_window_foreground,
    resize_embedded_window,
)
from chill_emu.config import AppSettings, SCREENSHOTS_DIR
from chill_emu.input.keymapper import KeymapProfile, KeymapperEngine
from chill_emu.ui.instance_dialog import InstanceManagerDialog
from chill_emu.ui.overlay_widget import KeymapOverlayWindow
from chill_emu.ui.theme import DARK_GAMING_QSS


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
    apkInstallFinished = Signal(bool, str)
    runtimeStateUpdated = Signal(object)


class AspectRatioStage(QWidget):
    """Dark gaming stage that centers the embedded Android HWND at exact 16:9 or 9:16 aspect ratio."""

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

        # Placeholder splash shown when VM is off or booting
        self.splash = QWidget(self)
        splash_lay = QVBoxLayout(self.splash)
        splash_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        splash_lay.setSpacing(12)

        self.lbl_title = QLabel("⚡ CHILL EMU")
        self.lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_title.setStyleSheet("font-size: 32px; font-weight: 900; color: #38bdf8; letter-spacing: 2px;")
        splash_lay.addWidget(self.lbl_title)

        self.lbl_sub = QLabel(
            "Giả lập Android cá nhân siêu nhẹ • Tự động xoay Màn Dọc (9:16) & Màn Ngang (16:9) theo Game\n"
            "Đăng nhập Google Play mượt mà • Tăng tốc WHPX & RTX GPU • Keymap đa điểm gRPC (< 2ms)"
        )
        self.lbl_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sub.setStyleSheet("font-size: 13px; color: #94a3b8; line-height: 1.5;")
        splash_lay.addWidget(self.lbl_sub)

        self.btn_big_start = QPushButton("▶  KHỞI ĐỘNG MÁY ẢO CHƠI GAME")
        self.btn_big_start.setObjectName("PrimaryBtn")
        self.btn_big_start.setFixedSize(290, 44)
        self.btn_big_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_big_start.setStyleSheet("font-size: 14px; font-weight: 800; border-radius: 8px;")
        splash_lay.addWidget(self.btn_big_start, 0, Qt.AlignmentFlag.AlignCenter)

        self.lbl_hint = QLabel(
            "Mẹo: Vào Play Store đăng nhập Google gõ phím tự nhiên (hoặc bấm 📋 để dán nhanh mật khẩu) • Kéo thả .APK/.XAPK để cài"
        )
        self.lbl_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_hint.setStyleSheet("font-size: 11px; color: #64748b; margin-top: 8px;")
        splash_lay.addWidget(self.lbl_hint)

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
        self.splash.setGeometry(0, 0, W, H)

        if W / H > self.target_aspect:
            vh = H
            vw = int(round(vh * self.target_aspect))
        else:
            vw = W
            vh = int(round(vw / self.target_aspect))

        vx = (W - vw) // 2
        vy = (H - vh) // 2
        self.embed_host.setGeometry(vx, vy, max(64, vw), max(64, vh))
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
    """Chill Emu main application window."""

    def __init__(
        self,
        sdk: SdkManager,
        settings: AppSettings,
        initial_avd: Optional[str] = None,
        autostart: bool = False,
    ) -> None:
        super().__init__()
        self.sdk = sdk
        self.settings = settings
        self.launcher = EmulatorLauncher(sdk.sdk_path)

        self.running_emu: Optional[RunningEmulator] = None
        self.embedded_hwnd: int = 0
        self.qemu_pids: Set[int] = set()
        self.grpc: Optional[EmulatorGrpcClient] = None
        self.keymapper: Optional[KeymapperEngine] = None
        self.overlay: Optional[KeymapOverlayWindow] = None

        self.current_view_mode: str = "landscape"     # "portrait" | "landscape"
        self.foreground_package: str = ""
        self.is_system_screen: bool = False
        self.ime_visible: bool = False
        self._watcher_active: bool = False
        self._last_synced_clip: str = ""
        self._pre_fullscreen_sidebar = True

        self._signals = _BridgeSignals()
        self._signals.bootCompleted.connect(self._on_boot_completed)
        self._signals.textFocusChanged.connect(self._on_text_focus_changed)
        self._signals.globalHotkey.connect(self._on_global_hotkey)
        self._signals.toggleStateChanged.connect(self._on_toggle_state_changed)
        self._signals.apkInstallFinished.connect(self._on_apk_install_finished)
        self._signals.runtimeStateUpdated.connect(self._on_runtime_state_updated)

        self.app_icon = _make_app_icon()
        self.setWindowIcon(self.app_icon)
        self.setWindowTitle("Chill Emu — Android Gaming PC")
        self.resize(1360, 810)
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

        init_prof = KeymapProfile.load(self._current_profile_name())
        self.overlay = KeymapOverlayWindow(
            profile=init_prof,
            parent=None,
            on_save_requested=self._on_overlay_saved_profile,
        )
        self.overlay.show_hints = self.settings.show_keymap_hints
        self.overlay.hint_opacity = self.settings.hint_opacity
        self.overlay.editFinished.connect(self._on_overlay_edit_finished)

        # Periodic monitor timer (window embedding, geometry lock, foreground focus, clipboard sync)
        self._monitor_timer = QTimer(self)
        self._monitor_timer.setInterval(120)
        self._monitor_timer.timeout.connect(self._on_monitor_tick)
        self._monitor_timer.start()

        if autostart:
            QTimer.singleShot(350, self.start_emulator)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_vbox = QVBoxLayout(central)
        root_vbox.setContentsMargins(0, 0, 0, 0)
        root_vbox.setSpacing(0)

        # 1. Top Header Bar
        self.top_bar = QWidget()
        self.top_bar.setObjectName("TopBar")
        self.top_bar.setFixedHeight(42)
        top_lay = QHBoxLayout(self.top_bar)
        top_lay.setContentsMargins(10, 4, 10, 4)
        top_lay.setSpacing(7)

        self.lbl_brand = QLabel("⚡ CHILL EMU")
        self.lbl_brand.setObjectName("BrandLabel")
        top_lay.addWidget(self.lbl_brand)

        self.cmb_avd = QComboBox()
        self.cmb_avd.setMinimumWidth(110)
        self.cmb_avd.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_avd.currentIndexChanged.connect(self._on_avd_combo_changed)
        top_lay.addWidget(self.cmb_avd)

        self.btn_power = QPushButton("▶ Khởi động")
        self.btn_power.setObjectName("PrimaryBtn")
        self.btn_power.setCursor(Qt.CursorShape.PointingHandCursor)
        top_lay.addWidget(self.btn_power)
        self.btn_power.clicked.connect(self.toggle_emulator_power)

        self.lbl_status = QLabel("● Đang tắt")
        self.lbl_status.setObjectName("StatusPill")
        self.lbl_status.setMinimumWidth(90)
        top_lay.addWidget(self.lbl_status)

        top_lay.addStretch(1)

        # Orientation mode selector (Auto by game / Lock Landscape / Lock Portrait)
        self.cmb_orient = QComboBox()
        self.cmb_orient.setMinimumWidth(95)
        self.cmb_orient.setToolTip("Chế độ xoay màn hình: Tự động theo Game dọc/ngang hoặc khóa cố định")
        self.cmb_orient.addItem("🔄 Tự xoay", "auto")
        self.cmb_orient.addItem("↔ Ngang 16:9", "landscape")
        self.cmb_orient.addItem("↕ Dọc 9:16", "portrait")
        self.cmb_orient.currentIndexChanged.connect(self._on_orient_combo_changed)
        top_lay.addWidget(self.cmb_orient)

        self.cmb_profile = QComboBox()
        self.cmb_profile.setMinimumWidth(95)
        self.cmb_profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_profile.setToolTip("Cấu hình gán phím hiện tại (tự động nhớ theo từng game)")
        self.cmb_profile.currentIndexChanged.connect(self._on_profile_combo_changed)
        top_lay.addWidget(self.cmb_profile)

        btn_new_prof = QPushButton("＋")
        btn_new_prof.setFixedSize(28, 28)
        btn_new_prof.setStyleSheet("padding: 0px; font-size: 14px; font-weight: bold;")
        btn_new_prof.setToolTip("Tạo cấu hình phím mới cho game đang chơi")
        btn_new_prof.clicked.connect(self._create_new_keymap_profile)
        top_lay.addWidget(btn_new_prof)

        self.btn_km_toggle = QPushButton("🎮 Phím: BẬT")
        self.btn_km_toggle.setCheckable(True)
        self.btn_km_toggle.setChecked(self.settings.keymap_enabled)
        self.btn_km_toggle.clicked.connect(self._toggle_keymapper_enabled)
        self._refresh_km_toggle_style()
        top_lay.addWidget(self.btn_km_toggle)

        root_vbox.addWidget(self.top_bar)

        # 2. Body: Center Viewport + Right BlueStacks Sidebar
        body_hbox = QHBoxLayout()
        body_hbox.setContentsMargins(0, 0, 0, 0)
        body_hbox.setSpacing(0)
        root_vbox.addLayout(body_hbox, 1)

        self.stage = AspectRatioStage(self)
        self.stage.btn_big_start.clicked.connect(self.start_emulator)
        self.stage.geometryUpdated.connect(self._sync_embedded_and_overlay)
        self.stage.apkDropped.connect(self._install_apk_file)
        body_hbox.addWidget(self.stage, 1)

        # Right Sidebar (BlueStacks style)
        self.sidebar = QWidget()
        self.sidebar.setObjectName("RightSidebar")
        self.sidebar.setFixedWidth(48)
        side_lay = QVBoxLayout(self.sidebar)
        side_lay.setContentsMargins(5, 8, 5, 8)
        side_lay.setSpacing(4)

        def _add_side_btn(text: str, tip: str, slot, checkable: bool = False) -> QToolButton:
            b = QToolButton()
            b.setProperty("class", "SidebarBtn")
            b.setText(text)
            b.setToolTip(tip)
            b.setFixedSize(36, 33)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setCheckable(checkable)
            b.clicked.connect(slot)
            side_lay.addWidget(b, 0, Qt.AlignmentFlag.AlignHCenter)
            return b

        _add_side_btn("⛶", "Toàn màn hình (F11)", self.toggle_fullscreen)
        _add_side_btn("🔄", "Lật nhanh Màn Dọc / Màn Ngang", self._quick_flip_orientation)
        self.btn_edit_km = _add_side_btn("🎯", "Mở bộ chỉnh phím trực quan (Keymapping Editor)", self.toggle_keymap_editor, checkable=True)
        self.btn_hints = _add_side_btn("👁", "Ẩn / Hiện gợi ý phím trên màn hình (F12)", self.toggle_keymap_hints, checkable=True)
        self.btn_hints.setChecked(self.settings.show_keymap_hints)

        _add_side_btn("▶", "Mở Google Play Store (tải game & đăng nhập Google)", self._open_play_store)
        _add_side_btn("📋", "Dán nhanh chữ từ Clipboard vào ô nhập (tiện điền Email / Mật khẩu Google)", self._paste_host_clipboard)
        _add_side_btn("📦", "Cài đặt game .APK / .XAPK ngoài (hoặc kéo thả vào màn hình)", self._prompt_install_apk)
        _add_side_btn("📸", "Chụp ảnh màn hình sắc nét (PNG)", self._take_screenshot)
        _add_side_btn("📳", "Lắc thiết bị (Shake)", self._shake_device)
        _add_side_btn("🔊", "Tăng âm lượng", lambda: self._send_hw_key("AudioVolumeUp"))
        _add_side_btn("🔉", "Giảm âm lượng", lambda: self._send_hw_key("AudioVolumeDown"))
        _add_side_btn("🗂", "Quản lý Máy ảo, Cấu hình & Multi-Instance (Treo nhiều acc)", self._open_instance_manager)
        _add_side_btn("🙈", "Boss Key: Ẩn nhanh xuống khay hệ thống (F10)", self._boss_hide_to_tray)

        side_lay.addStretch(1)

        # Android Navigation Bar Trio at bottom of sidebar
        _add_side_btn("◀", "Quay lại (Back)", lambda: self._send_hw_key("GoBack"))
        _add_side_btn("●", "Màn hình chính (Home)", lambda: self._send_hw_key("GoHome"))
        _add_side_btn("■", "Đa nhiệm (Recent Apps)", lambda: self._send_hw_key("AppSwitch"))

        body_hbox.addWidget(self.sidebar)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.app_icon, self)
        self.tray.setToolTip("Chill Emu — Nhấn đúp để mở lại")
        menu = QMenu()
        act_show = QAction("Mở lại Chill Emu", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_quit = QAction("Thoát hoàn toàn", self)
        act_quit.triggered.connect(self.close)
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
        """Manually flip between Portrait (9:16) and Landscape (16:9) on click."""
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
    # Dynamic Portrait <-> Landscape Switching & Window Morphing
    # ------------------------------------------------------------------

    def _apply_view_orientation(self, mode: str, force: bool = False) -> None:
        """Switch physical emulator sensor, viewport aspect ratio, window geometry, and default keymap."""
        if mode not in ("portrait", "landscape"):
            return
        if mode == self.current_view_mode and not force:
            return

        self.current_view_mode = mode
        avd = self.running_emu.avd if self.running_emu else self._current_avd()
        short_s = min(avd.width, avd.height) if avd else 900
        long_s = max(avd.width, avd.height) if avd else 1600

        if self.grpc and self.grpc.is_connected:
            self.grpc.set_physical_orientation(mode, short_s, long_s)

        if mode == "portrait":
            self.stage.set_aspect(short_s, long_s)
        else:
            self.stage.set_aspect(long_s, short_s)

        self._morph_window_for_orientation(mode, short_s, long_s)
        self._auto_select_profile_for_context()
        self._refresh_status_badge()
        QTimer.singleShot(80, self._sync_embedded_and_overlay)

    def _morph_window_for_orientation(self, mode: str, short_s: int, long_s: int) -> None:
        """Smoothly adapt outer window between sleek vertical 9:16 phone and wide 16:9 gaming frame."""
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
            self.lbl_brand.setText("⚡")
            target_h = min(920, int(avail.height() * 0.90))
            stage_h = max(400, target_h - top_h)
            stage_w = int(round(stage_h * (short_s / max(1, long_s))))
            target_w = max(620, stage_w + side_w + 12)
        else:
            self.lbl_brand.setText("⚡ CHILL EMU")
            target_w = min(1360, int(avail.width() * 0.86))
            stage_w = max(640, target_w - side_w)
            stage_h = int(round(stage_w * (short_s / max(1, long_s))))
            target_h = min(int(avail.height() * 0.90), stage_h + top_h + 6)

        self.layout().activate()
        target_w = max(target_w, self.minimumSizeHint().width())
        target_h = max(target_h, self.minimumSizeHint().height())

        nx = max(avail.left() + 8, min(cx - target_w // 2, avail.right() - target_w - 8))
        ny = max(avail.top() + 8, min(cy - target_h // 2, avail.bottom() - target_h - 8))
        self.setGeometry(nx, ny, target_w, target_h)

    def _auto_select_profile_for_context(self) -> None:
        """Load per-game saved profile if mapped, else auto-switch default_portrait / default_landscape."""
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
            self.start_emulator()

    def start_emulator(self) -> None:
        if self.running_emu and self.running_emu.is_alive():
            return
        avd = self._current_avd()
        if not avd:
            QMessageBox.warning(
                self,
                "Chưa có máy ảo",
                "Chưa tìm thấy máy ảo nào. Hãy mở Quản lý Máy ảo (🗂) để tạo mới.",
            )
            return

        # Upgrade AVD config to rotatable phone panel if needed
        avd = self.sdk.ensure_rotatable_phone_panel(avd)
        self._populate_avds(select_name=avd.name)

        ov = self.settings.get_overrides(avd.name)
        short_s, long_s = min(avd.width, avd.height), max(avd.width, avd.height)

        # Boot initially in portrait (nativeROTATION_0) or locked mode, then auto-watcher switches live
        init_mode = ov.orientation_lock if ov.orientation_lock in ("portrait", "landscape") else "portrait"
        self.current_view_mode = init_mode
        if init_mode == "portrait":
            self.stage.set_aspect(short_s, long_s)
        else:
            self.stage.set_aspect(long_s, short_s)
        self._morph_window_for_orientation(init_mode, short_s, long_s)

        try:
            self.running_emu = self.launcher.start(avd, ov)
        except Exception as exc:
            QMessageBox.critical(self, "Không thể khởi động máy ảo", str(exc))
            return

        self.embedded_hwnd = 0
        self.qemu_pids = {self.running_emu.process.pid}
        self.foreground_package = ""
        self.is_system_screen = True

        self.cmb_avd.setEnabled(False)
        self.btn_power.setText("⏹ Tắt máy")
        self.btn_power.setObjectName("DangerBtn")
        self.btn_power.style().unpolish(self.btn_power)
        self.btn_power.style().polish(self.btn_power)

        self.stage.btn_big_start.setEnabled(False)
        self.stage.btn_big_start.setText("⏳ Đang nạp nhân WHPX & GPU Host...")
        self._set_status_pill(f"◌ Đang khởi động {avd.name}...", "booting")
        self.setWindowTitle(f"Chill Emu — {avd.name}")

        self.grpc = EmulatorGrpcClient(
            port=self.running_emu.grpc_port,
            on_text_focus_changed=lambda f: self._signals.textFocusChanged.emit(f),
            on_boot_completed=lambda: self._signals.bootCompleted.emit(),
        )
        self.grpc.display_width = short_s if init_mode == "portrait" else long_s
        self.grpc.display_height = long_s if init_mode == "portrait" else short_s
        self.grpc.connect()

        self.keymapper = KeymapperEngine(
            grpc_client=self.grpc,
            on_global_hotkey=lambda k: self._signals.globalHotkey.emit(k),
            on_toggle_state_changed=lambda s: self._signals.toggleStateChanged.emit(s),
        )
        self.keymapper.enabled = self.settings.keymap_enabled
        self.keymapper.system_bypass = True  # Safe until a game enters foreground
        self.keymapper.set_profile(KeymapProfile.load(self._current_profile_name()))
        self.keymapper.start()

        # Start background Android App & Orientation watcher thread
        self._watcher_active = True
        threading.Thread(
            target=self._android_runtime_watcher_loop,
            args=(self.running_emu.adb_serial,),
            name="ChillEmu-StateWatcher",
            daemon=True,
        ).start()

    def _android_runtime_watcher_loop(self, adb_serial: str) -> None:
        rotation_unlocked = False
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
            time.sleep(0.75)

    def stop_emulator(self) -> None:
        self._watcher_active = False
        if self.overlay and self.overlay.edit_mode:
            self.overlay.set_edit_mode(False)
            self.btn_edit_km.setChecked(False)
        if self.overlay:
            self.overlay.hide()

        if self.keymapper:
            self.keymapper.stop()
            self.keymapper = None

        emu = self.running_emu
        self.running_emu = None

        if self.embedded_hwnd:
            detach_embedded_window(self.embedded_hwnd)
            self.embedded_hwnd = 0

        graceful = False
        if self.grpc:
            # Reset physical rotation to 0 before saving snapshot so next boot matches native skin!
            short_s = min(emu.avd.width, emu.avd.height) if emu else 900
            long_s = max(emu.avd.width, emu.avd.height) if emu else 1600
            self.grpc.set_physical_orientation("portrait", short_s, long_s)
            graceful = self.grpc.request_graceful_shutdown()
            self.grpc.close()
            self.grpc = None

        if emu and emu.is_alive():
            def _reap() -> None:
                try:
                    emu.process.wait(timeout=6.0 if graceful else 1.5)
                except Exception:
                    try:
                        emu.process.terminate()
                    except Exception:
                        pass

            threading.Thread(target=_reap, daemon=True).start()

        self._reset_stopped_ui()

    def _reset_stopped_ui(self) -> None:
        self.stage.embed_host.hide()
        self.stage.splash.show()
        self.stage.btn_big_start.setEnabled(True)
        self.stage.btn_big_start.setText("▶  KHỞI ĐỘNG MÁY ẢO CHƠI GAME")

        self.cmb_avd.setEnabled(True)
        self.btn_power.setText("▶ Khởi động")
        self.btn_power.setObjectName("PrimaryBtn")
        self.btn_power.style().unpolish(self.btn_power)
        self.btn_power.style().polish(self.btn_power)

        self._set_status_pill("● Đang tắt", "off")
        self.setWindowTitle("Chill Emu — Android Gaming PC")
        if self.overlay:
            self.overlay.hide()

    def _on_runtime_state_updated(self, state: AndroidRuntimeState) -> None:
        if not self.running_emu:
            return

        pkg_changed = state.foreground_package and (state.foreground_package != self.foreground_package)
        if state.foreground_package:
            self.foreground_package = state.foreground_package

        self.is_system_screen = state.is_system_or_store
        self.ime_visible = state.ime_visible

        # 1. Smart Keymap Bypass for Play Store, Google Sign-In, Launcher & Soft Keyboard (WebView login/chat!)
        if self.keymapper:
            should_bypass = self.is_system_screen or self.ime_visible
            if should_bypass and not self.keymapper.system_bypass:
                self.keymapper.release_held_keys_only()
            self.keymapper.system_bypass = should_bypass

        # 2. Dynamic Orientation Switching based on foreground game/app
        lock_mode = str(self.cmb_orient.currentData() or "auto")
        if lock_mode in ("portrait", "landscape"):
            target_orient = lock_mode
        else:
            req = state.desired_orientation
            if req in ("portrait", "landscape"):
                target_orient = req
            elif self.foreground_package.startswith(("com.android.vending", "com.google.android.gms")):
                # Play Store & Google Sign-In look spacious and comfortable in widescreen 16:9 on PC!
                target_orient = "landscape"
            else:
                target_orient = self.current_view_mode

        if target_orient != self.current_view_mode:
            self._apply_view_orientation(target_orient)
        elif pkg_changed:
            self._auto_select_profile_for_context()

        # Sync live resolution if Android reported exact cur_width x cur_height
        if self.grpc and state.cur_width > 0 and state.cur_height > 0:
            if (self.current_view_mode == "landscape" and state.cur_width >= state.cur_height) or (
                self.current_view_mode == "portrait" and state.cur_height >= state.cur_width
            ):
                self.grpc.display_width = state.cur_width
                self.grpc.display_height = state.cur_height

        self._refresh_status_badge()

    def _on_monitor_tick(self) -> None:
        if not self.running_emu:
            return
        if not self.running_emu.is_alive():
            self.stop_emulator()
            return

        found = find_emulator_windows(
            self.running_emu.process.pid, self.running_emu.console_port
        )
        if found:
            self.qemu_pids = found.qemu_pids
            hide_stock_toolbars(found.tool_hwnds)
            if not self.embedded_hwnd and found.main_hwnd:
                self.embedded_hwnd = found.main_hwnd
                self.stage.splash.hide()
                self.stage.embed_host.show()
                embed_window_as_child(
                    self.embedded_hwnd,
                    int(self.stage.embed_host.winId()),
                    self.stage.embed_host.width(),
                    self.stage.embed_host.height(),
                )
                self._sync_embedded_and_overlay()
                if not (self.grpc and self.grpc.is_booted):
                    self._set_status_pill("◌ Đang khởi động Android...", "booting")

        if self.embedded_hwnd:
            ensure_embedded_geometry(
                self.embedded_hwnd,
                int(self.stage.embed_host.winId()),
                self.stage.embed_host.width(),
                self.stage.embed_host.height(),
            )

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
            # Auto-sync Windows Clipboard -> Android Clipboard when focused in Play Store / Google Login
            if focused and self.grpc and self.grpc.is_connected and (self.is_system_screen or self.ime_visible):
                clip_txt = QApplication.clipboard().text()
                if clip_txt and len(clip_txt) < 512 and clip_txt != self._last_synced_clip:
                    self._last_synced_clip = clip_txt
                    self.grpc.set_clipboard(clip_txt)

            self.keymapper.set_focus_state(focused)
            self._sync_overlay_only(app_focused=focused)

    def _sync_embedded_and_overlay(self) -> None:
        if self.embedded_hwnd:
            resize_embedded_window(
                self.embedded_hwnd,
                self.stage.embed_host.width(),
                self.stage.embed_host.height(),
            )
        self._sync_overlay_only(app_focused=True)

    def _sync_overlay_only(self, app_focused: bool = True) -> None:
        if not self.overlay:
            return
        if not self.running_emu or not self.embedded_hwnd or not self.isVisible() or self.isMinimized():
            self.overlay.hide()
            return
        # Hide game keymap hints while browsing Play Store / Google Login / Home Launcher (unless editing!)
        if self.is_system_screen and not self.overlay.edit_mode:
            self.overlay.hide()
            return
        if not app_focused and not self.overlay.edit_mode:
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
    # Event Handlers & Sidebar Tools
    # ------------------------------------------------------------------

    def _set_status_pill(self, text: str, state: str) -> None:
        self.lbl_status.setText(text)
        self.lbl_status.setProperty("state", state)
        self.lbl_status.style().unpolish(self.lbl_status)
        self.lbl_status.style().polish(self.lbl_status)

    def _refresh_status_badge(self) -> None:
        if not self.running_emu or not (self.grpc and self.grpc.is_booted):
            return
        if self.overlay and self.overlay.active_toggle_ids:
            n = len(self.overlay.active_toggle_ids)
            self._set_status_pill(f"⚡ Đang treo AFK Auto-Click ({n} nút)", "ready")
            return
        if (self.grpc and self.grpc.text_input_focused) or self.ime_visible:
            self._set_status_pill("⌨ Đang nhập chữ (Gõ phím tự nhiên)", "typing")
            return
        if self.foreground_package.startswith(("com.android.vending", "com.google.android.gms")):
            self._set_status_pill("🛒 Google Play (Gõ phím tự nhiên)", "typing")
            return
        ov = self.settings.get_overrides(self.running_emu.avd.name)
        orient_lbl = "Dọc 9:16" if self.current_view_mode == "portrait" else "Ngang 16:9"
        self._set_status_pill(f"● {orient_lbl} • GPU {ov.gpu_mode} • {ov.vsync_fps}Hz", "ready")

    def _on_boot_completed(self) -> None:
        if not self.running_emu:
            return
        # Apply initial orientation on boot
        self._apply_view_orientation(self.current_view_mode, force=True)
        self._refresh_status_badge()

    def _on_text_focus_changed(self, focused: bool) -> None:
        if focused and self.keymapper:
            self.keymapper.release_held_keys_only()
        self._refresh_status_badge()

    def _on_toggle_state_changed(self, active_ids: Set[str]) -> None:
        if self.overlay:
            self.overlay.set_active_toggles(active_ids)
        self._refresh_status_badge()

    def _on_global_hotkey(self, key_name: str) -> None:
        if key_name == "F11":
            self.toggle_fullscreen()
        elif key_name == "F12":
            self.toggle_keymap_hints()
        elif key_name == "F10":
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

    def _refresh_km_toggle_style(self) -> None:
        on = self.btn_km_toggle.isChecked()
        self.btn_km_toggle.setText("🎮 Phím: BẬT" if on else "🎮 Phím: TẮT")
        self.btn_km_toggle.setStyleSheet(
            "background-color: #065f46; border-color: #10b981; color: #ecfdf5;"
            if on
            else "background-color: #1e293b; border-color: #475569; color: #94a3b8;"
        )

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
        QTimer.singleShot(50, self._sync_embedded_and_overlay)

    def toggle_keymap_editor(self) -> None:
        if not self.running_emu or not self.embedded_hwnd or not self.overlay:
            self.btn_edit_km.setChecked(False)
            QMessageBox.information(
                self, "Chưa mở máy ảo", "Hãy khởi động máy ảo trước để căn chỉnh phím trực tiếp trên màn hình game!"
            )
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
        self._sync_overlay_only(app_focused=True)

    def _paste_host_clipboard(self) -> None:
        """Sync Windows clipboard & type directly into focused Android field (great for Google Sign-In!)."""
        if not self.grpc or not self.grpc.is_connected:
            return
        txt = QApplication.clipboard().text()
        if not txt:
            return
        self.grpc.set_clipboard(txt)
        self.grpc.send_text(txt)

    def _prompt_install_apk(self) -> None:
        if not self.running_emu:
            QMessageBox.information(self, "Chưa bật máy", "Hãy khởi động máy ảo trước khi cài APK.")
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
            QMessageBox.information(self, "Chưa bật máy", "Hãy khởi động máy ảo trước khi cài APK.")
            return
        serial = self.running_emu.adb_serial
        self._set_status_pill(f"📦 Đang cài {path.name}...", "booting")

        def _worker() -> None:
            ok, msg = self.sdk.install_package(serial, path)
            self._signals.apkInstallFinished.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_apk_install_finished(self, ok: bool, msg: str) -> None:
        self._refresh_status_badge()
        if ok:
            self.tray.showMessage("Cài đặt thành công", msg, QSystemTrayIcon.MessageIcon.Information, 3000)
        else:
            QMessageBox.warning(self, "Lỗi cài đặt APK/XAPK", msg)

    def _open_play_store(self) -> None:
        if self.running_emu:
            self.sdk.open_play_store(self.running_emu.adb_serial)

    def _take_screenshot(self) -> None:
        if not self.grpc or not self.grpc.is_connected:
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = SCREENSHOTS_DIR / f"ChillEmu_{stamp}.png"
        if self.grpc.take_screenshot(out):
            self.tray.showMessage(
                "Đã chụp màn hình",
                f"Đã lưu tại: {out}",
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )

    def _shake_device(self) -> None:
        if self.grpc:
            self.grpc.trigger_shake()

    def _send_hw_key(self, key_name: str) -> None:
        if self.grpc:
            self.grpc.send_android_key(key_name)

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
        self.hide()
        self.tray.showMessage(
            "Chill Emu đang chạy ẩn",
            "Nhấn đúp biểu tượng ở khay hệ thống (System Tray) để mở lại.",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()
        QTimer.singleShot(80, self._sync_embedded_and_overlay)

    # ------------------------------------------------------------------
    # Window Events
    # ------------------------------------------------------------------

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._sync_overlay_only(app_focused=True)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.overlay:
            if self.isMinimized():
                self.overlay.hide()
            else:
                QTimer.singleShot(60, self._sync_embedded_and_overlay)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._monitor_timer.stop()
        self.stop_emulator()
        if self.overlay:
            self.overlay.close()
        self.tray.hide()
        super().closeEvent(event)
