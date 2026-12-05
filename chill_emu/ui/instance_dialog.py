"""Modern Card-Based Multi-Instance & Performance Tuning Dialog for Chill Emu."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import threading
from typing import Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from chill_emu.backend.sdk_manager import PRESETS, AvdInfo, SdkManager
from chill_emu.config import AppSettings, InstanceOverrides, PROJECT_ROOT
from chill_emu.ui.icons import svg_icon


class _DownloadSignals(QObject):
    progress = Signal(str)
    finished = Signal(bool, str)


class _CloneSignals(QObject):
    finished = Signal(bool, str, str)


class _ArchiveSignals(QObject):
    progress = Signal(str)
    finished = Signal(bool, str, str)


class _InstanceCardWidget(QFrame):
    """Rich card row representing an Android AVD instance inside QListWidget."""

    launchClicked = Signal(object)

    def __init__(
        self,
        avd: AvdInfo,
        overrides: InstanceOverrides,
        disk_mb: float,
        is_active: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.avd = avd
        self.setObjectName("InstanceCard")
        self.setProperty("selected", False)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(10)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        lbl_name = QLabel(avd.display_name)
        lbl_name.setStyleSheet("font-weight: 700; font-size: 13px; color: #f8fafc; background: transparent;")
        top_row.addWidget(lbl_name)

        badge_text = "Đang chạy" if is_active else ("Play Store" if avd.has_playstore else "AOSP")
        badge_style = (
            "background: #0b261d; color: #34d399; border: 1px solid #059669;"
            if is_active
            else "background: #132248; color: #60a5fa; border: 1px solid #1d4ed8;"
        )
        lbl_badge = QLabel(badge_text)
        lbl_badge.setStyleSheet(
            f"{badge_style} border-radius: 6px; padding: 1px 6px; font-size: 10px; font-weight: 700;"
        )
        top_row.addWidget(lbl_badge)
        top_row.addStretch(1)
        info_col.addLayout(top_row)

        short_s, long_s = min(avd.width, avd.height), max(avd.width, avd.height)
        disk_str = f"{disk_mb / 1024.0:.1f} GB" if disk_mb >= 1024 else f"{disk_mb:.0f} MB"
        eco_tags = []
        if overrides.low_ram_mode or avd.ram_mb <= 2048:
            eco_tags.append("Low-RAM")
        if overrides.no_audio:
            eco_tags.append("Tắt âm")
        eco_str = (" • " + " • ".join(eco_tags)) if eco_tags else ""
        lbl_meta = QLabel(
            f"{avd.name}  •  {avd.cpu_cores} CPU • {avd.ram_mb} MB • "
            f"{long_s}×{short_s} @ {overrides.vsync_fps}Hz • {overrides.gpu_mode} • {disk_str}{eco_str}"
        )
        lbl_meta.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
        info_col.addWidget(lbl_meta)
        lay.addLayout(info_col, 1)

        btn_run = QPushButton()
        btn_run.setIcon(svg_icon("play", "#ffffff", "#ffffff", size=14))
        btn_run.setToolTip(f"Mở cửa sổ Multi-Instance cho {avd.name}")
        btn_run.setObjectName("PrimaryBtn")
        btn_run.setFixedSize(30, 30)
        btn_run.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_run.clicked.connect(lambda: self.launchClicked.emit(avd))
        lay.addWidget(btn_run)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)


class InstanceManagerDialog(QDialog):
    """Create, tune hardware (Eco/Balanced/Ultra), manage snapshots, and launch Multi-Instance."""

    instancesChanged = Signal(str)

    def __init__(
        self,
        sdk: SdkManager,
        settings: AppSettings,
        active_avd_name: Optional[str] = None,
        is_running: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.sdk = sdk
        self.settings = settings
        self.active_avd_name = active_avd_name
        self.is_running = is_running
        self._dl_signals = _DownloadSignals()
        self._dl_signals.progress.connect(self._on_dl_progress)
        self._dl_signals.finished.connect(self._on_dl_finished)
        self._clone_signals = _CloneSignals()
        self._clone_signals.finished.connect(self._on_clone_finished)
        self._arc_signals = _ArchiveSignals()
        self._arc_signals.progress.connect(self._on_arc_progress)
        self._arc_signals.finished.connect(self._on_arc_finished)

        self.setWindowTitle("Chill Emu — Quản lý Máy ảo & Multi-Instance")
        self.resize(900, 610)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Compatibility banner if only 16KB page-size image is installed
        self._compat_banner = QWidget()
        self._compat_banner.setStyleSheet(
            "background-color: #1a2234; border: 1px solid #f59e0b; border-radius: 9px; padding: 4px;"
        )
        banner_lay = QHBoxLayout(self._compat_banner)
        banner_lay.setContentsMargins(10, 6, 10, 6)
        self._lbl_compat = QLabel(
            "<b>Tối ưu Nhân Android & Máy Yếu:</b> Nhân Android 16KB / API 37 ngốn rất nhiều RAM (đòi 16GB). "
            "Máy yếu <b>4–8GB RAM</b> nên tải <b>Android 12 Lite</b>; máy >= 12GB nên tải <b>Android 14 Chuẩn Game</b>."
        )
        self._lbl_compat.setWordWrap(True)
        self._lbl_compat.setStyleSheet("border: none; background: transparent;")
        banner_lay.addWidget(self._lbl_compat, 1)

        self._btn_dl_lite = QPushButton(" Android 12 Siêu Nhẹ (Máy yếu)")
        self._btn_dl_lite.setIcon(svg_icon("download", "#cbd5e1", "#38bdf8", size=14))
        self._btn_dl_lite.setToolTip("Tải nhân Android 12 Google Play x86_64 (~1.1GB) — chiếm ít RAM nhất, mượt trên máy 4–8GB RAM")
        self._btn_dl_lite.clicked.connect(
            lambda: self._start_image_download("system-images;android-31;google_apis_playstore;x86_64", "Android 12 Siêu Nhẹ")
        )
        banner_lay.addWidget(self._btn_dl_lite)

        self._btn_dl_img = QPushButton(" Android 14 Chuẩn Game")
        self._btn_dl_img.setIcon(svg_icon("download", "#ffffff", "#ffffff", size=14))
        self._btn_dl_img.setObjectName("PrimaryBtn")
        self._btn_dl_img.clicked.connect(
            lambda: self._start_image_download("system-images;android-34;google_apis_playstore;x86_64", "Android 14 Chuẩn Game")
        )
        banner_lay.addWidget(self._btn_dl_img)
        root.addWidget(self._compat_banner)

        # Main split layout
        split = QHBoxLayout()
        split.setSpacing(14)
        root.addLayout(split, 1)

        # Left column: Card list + actions
        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        lbl_list = QLabel("<b>Danh sách Máy ảo (Instances)</b>")
        left_col.addWidget(lbl_list)

        self.list_widget = QListWidget()
        self.list_widget.setSpacing(4)
        self.list_widget.setStyleSheet(
            "QListWidget { background-color: #090e18; border: 1px solid #1b263b; border-radius: 10px; padding: 6px; }"
            "QListWidget::item { background: transparent; border: none; padding: 0px; }"
            "QListWidget::item:selected { background: transparent; }"
        )
        self.list_widget.currentItemChanged.connect(self._on_selection_changed)
        left_col.addWidget(self.list_widget, 1)

        self.left_btns = QHBoxLayout()
        self.left_btns.setSpacing(6)
        self.btn_spawn = QPushButton(" Mở Độc lập")
        self.btn_spawn.setIcon(svg_icon("play", "#ffffff", "#ffffff", size=14))
        self.btn_spawn.setObjectName("PrimaryBtn")
        self.btn_spawn.setToolTip("Mở máy ảo này trong một cửa sổ Chill Emu độc lập")
        self.btn_spawn.clicked.connect(self._spawn_multi_instance)
        self.left_btns.addWidget(self.btn_spawn, 1)

        self.btn_shared_ro = QPushButton(" Tab Phụ 0GB")
        self.btn_shared_ro.setIcon(svg_icon("share", "#cbd5e1", "#38bdf8", size=14))
        self.btn_shared_ro.setToolTip(
            "Mở thêm cửa sổ dùng chung máy ảo đang chọn (-read-only): 0 GB tốn thêm ổ cứng, "
            "giữ nguyên Play Store & game đã cài, không cần đăng nhập lại!"
        )
        self.btn_shared_ro.clicked.connect(self._spawn_shared_readonly)
        self.left_btns.addWidget(self.btn_shared_ro, 1)

        self.btn_clone = QPushButton(" Nhân bản")
        self.btn_clone.setIcon(svg_icon("clone", "#cbd5e1", "#38bdf8", size=14))
        self.btn_clone.setToolTip("Nhân bản máy ảo đang chọn (giữ nguyên toàn bộ game & dữ liệu đã cài)")
        self.btn_clone.clicked.connect(self._clone_selected)
        self.left_btns.addWidget(self.btn_clone)

        self.btn_delete = QPushButton(" Xóa")
        self.btn_delete.setIcon(svg_icon("trash", "#fee2e2", "#ffffff", size=14))
        self.btn_delete.setObjectName("DangerBtn")
        self.btn_delete.clicked.connect(self._delete_selected)
        self.left_btns.addWidget(self.btn_delete)
        left_col.addLayout(self.left_btns)

        backup_btns = QHBoxLayout()
        backup_btns.setSpacing(6)
        self.btn_export = QPushButton(" Sao lưu Phiên & Game (.zip)")
        self.btn_export.setIcon(svg_icon("archive", "#cbd5e1", "#38bdf8", size=14))
        self.btn_export.setToolTip("Đóng gói máy ảo kèm phiên đăng nhập Google đã xác thực để dự phòng hoặc chép sang PC khác")
        self.btn_export.clicked.connect(self._export_selected_backup)
        backup_btns.addWidget(self.btn_export, 1)

        self.btn_import = QPushButton(" Khôi phục (.zip)")
        self.btn_import.setIcon(svg_icon("upload", "#cbd5e1", "#38bdf8", size=14))
        self.btn_import.setToolTip("Nhập gói backup máy ảo (.zip) vào Portable Vault mà không cần đăng nhập/2FA lại")
        self.btn_import.clicked.connect(self._import_backup_archive)
        backup_btns.addWidget(self.btn_import, 1)
        left_col.addLayout(backup_btns)

        self._lbl_bg_status = QLabel("")
        self._lbl_bg_status.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 600;")
        self._lbl_bg_status.hide()
        left_col.addWidget(self._lbl_bg_status)
        split.addLayout(left_col, 6)

        # Right column: Create New + Tune Selected Hardware
        right_col = QVBoxLayout()
        right_col.setSpacing(10)

        grp_create = QGroupBox("Tạo Máy ảo Mới")
        lay_create = QFormLayout(grp_create)
        lay_create.setSpacing(8)

        self.inp_new_name = QLineEdit("ChillEmu_2")
        lay_create.addRow("Tên máy ảo:", self.inp_new_name)

        self.cmb_preset = QComboBox()
        for key, preset in PRESETS.items():
            self.cmb_preset.addItem(preset.label, key)
        self.cmb_preset.setCurrentIndex(1)
        lay_create.addRow("Chế độ tối ưu:", self.cmb_preset)

        self.cmb_sysimg = QComboBox()
        lay_create.addRow("Nhân Android:", self.cmb_sysimg)

        btn_create = QPushButton(" Tạo máy ảo ngay")
        btn_create.setIcon(svg_icon("plus", "#ffffff", "#ffffff", size=14))
        btn_create.setObjectName("PrimaryBtn")
        btn_create.clicked.connect(self._create_instance)
        lay_create.addRow("", btn_create)
        right_col.addWidget(grp_create)

        grp_tune = QGroupBox("Tinh chỉnh Phần cứng & Eco")
        lay_tune = QFormLayout(grp_tune)
        lay_tune.setSpacing(8)

        self.spn_cpu = QSpinBox()
        self.spn_cpu.setRange(1, 16)
        self.spn_cpu.setSuffix(" nhân CPU")
        lay_tune.addRow("Số nhân CPU:", self.spn_cpu)

        self.spn_ram = QSpinBox()
        self.spn_ram.setRange(1024, 16384)
        self.spn_ram.setSingleStep(256)
        self.spn_ram.setSuffix(" MB")
        lay_tune.addRow("Dung lượng RAM:", self.spn_ram)

        self.cmb_res = QComboBox()
        self.cmb_res.addItem("960 x 540 (qHD - Siêu nhẹ cho Máy Yếu 4-8GB RAM, 213 DPI)", (960, 540, 213))
        self.cmb_res.addItem("1280 x 720 (HD - Nhẹ treo máy, 240 DPI)", (1280, 720, 240))
        self.cmb_res.addItem("1600 x 900 (HD+ - Chuẩn mượt, 280 DPI)", (1600, 900, 280))
        self.cmb_res.addItem("1920 x 1080 (Full HD - Sắc nét, 320 DPI)", (1920, 1080, 320))
        self.cmb_res.addItem("2560 x 1440 (2K QHD - Siêu nét, 400 DPI)", (2560, 1440, 400))
        lay_tune.addRow("Độ phân giải:", self.cmb_res)

        self.cmb_fps = QComboBox()
        self.cmb_fps.addItem("30 FPS (Eco treo máy)", 30)
        self.cmb_fps.addItem("60 FPS (Mượt chuẩn)", 60)
        self.cmb_fps.addItem("120 FPS (Cao cấp GPU rời)", 120)
        lay_tune.addRow("Tần số quét:", self.cmb_fps)

        self.cmb_gpu = QComboBox()
        self.cmb_gpu.addItem("GPU Rời trực tiếp (host - Khuyên dùng)", "host")
        self.cmb_gpu.addItem("ANGLE Direct3D 11 (angle_indirect)", "angle_indirect")
        self.cmb_gpu.addItem("Vulkan Native (vulkan)", "vulkan")
        lay_tune.addRow("Chế độ Đồ họa:", self.cmb_gpu)

        self.chk_low_ram = QCheckBox("Chế độ Máy Yếu (-lowram: gọt tiến trình ngầm Android, giảm ~500MB RAM)")
        lay_tune.addRow("", self.chk_low_ram)

        self.chk_no_snap_save = QCheckBox("Không lưu Snapshot khi tắt (-no-snapshot-save: tránh tràn RAM lúc thoát)")
        lay_tune.addRow("", self.chk_no_snap_save)

        self.chk_no_audio = QCheckBox("Tắt âm thanh (-no-audio) để giảm CPU khi treo nhiều acc")
        lay_tune.addRow("", self.chk_no_audio)

        self.chk_throttle = QCheckBox("Tự hạ ưu tiên CPU khi thu gọn xuống Khay hệ thống")
        self.chk_throttle.setChecked(True)
        lay_tune.addRow("", self.chk_throttle)

        tune_btns = QHBoxLayout()
        self.btn_save_hw = QPushButton("Lưu cấu hình")
        self.btn_save_hw.setObjectName("PrimaryBtn")
        self.btn_save_hw.clicked.connect(self._save_hardware_changes)
        self.btn_potato = QPushButton("⚡ Tối ưu Máy Yếu (1.5GB)")
        self.btn_potato.setToolTip(
            "Hạ ngay máy đang chọn xuống 2 CPU • 1536MB RAM • 540p • 30FPS • ANGLE D3D11 • Low-RAM cho máy 4–8GB RAM"
        )
        self.btn_potato.clicked.connect(self._apply_potato_one_click)
        self.btn_wipe_snap = QPushButton("Xóa Snapshot")
        self.btn_wipe_snap.setToolTip("Xóa Quickboot snapshot bị lỗi để máy khởi động sạch lần sau")
        self.btn_wipe_snap.clicked.connect(self._wipe_snapshots)
        tune_btns.addWidget(self.btn_save_hw, 1)
        tune_btns.addWidget(self.btn_potato)
        tune_btns.addWidget(self.btn_wipe_snap)
        lay_tune.addRow("", tune_btns)

        upg_row = QHBoxLayout()
        self.cmb_upgrade_img = QComboBox()
        self.btn_upgrade_os = QPushButton("Nâng cấp (Giữ Login)")
        self.btn_upgrade_os.setToolTip(
            "Nâng cấp/Đổi System Image tại chỗ (In-Place OTA): giữ nguyên 100% tài khoản Google, 2FA và game!"
        )
        self.btn_upgrade_os.clicked.connect(self._upgrade_selected_os)
        upg_row.addWidget(self.cmb_upgrade_img, 1)
        upg_row.addWidget(self.btn_upgrade_os)
        lay_tune.addRow("Đổi nhân Android:", upg_row)

        right_col.addWidget(grp_tune)
        right_col.addStretch(1)
        split.addLayout(right_col, 5)

        self._refresh_all()

    def _refresh_all(self) -> None:
        images = self.sdk.list_system_images()
        self.cmb_sysimg.clear()
        self.cmb_upgrade_img.clear()
        has_4k_play = False
        for img in images:
            self.cmb_sysimg.addItem(img.display_name, img)
            self.cmb_upgrade_img.addItem(img.display_name, img)
            if img.has_playstore and not img.is_16k_page:
                has_4k_play = True
        self._compat_banner.setVisible(bool(images) and not has_4k_play)

        avds = self.sdk.list_avds()
        self.list_widget.clear()
        existing_names = {a.name for a in avds}
        next_idx = 1
        while f"ChillEmu_{next_idx}" in existing_names:
            next_idx += 1
        self.inp_new_name.setText(f"ChillEmu_{next_idx}")

        select_row = 0
        for idx, avd in enumerate(avds):
            ov = self.settings.get_overrides(avd.name)
            is_act = avd.name == self.active_avd_name and self.is_running
            disk_mb = self.sdk.get_avd_disk_usage_mb(avd)
            card = _InstanceCardWidget(avd, ov, disk_mb, is_act)
            card.launchClicked.connect(self._spawn_avd_window)

            item = QListWidgetItem(self.list_widget)
            item.setData(Qt.ItemDataRole.UserRole, avd)
            item.setSizeHint(card.sizeHint())
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, card)
            if avd.name == self.active_avd_name:
                select_row = idx

        if avds:
            self.list_widget.setCurrentRow(select_row)

    def _selected_avd(self) -> Optional[AvdInfo]:
        item = self.list_widget.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _on_selection_changed(
        self,
        current: Optional[QListWidgetItem],
        prev: Optional[QListWidgetItem],
    ) -> None:
        if prev is not None:
            w_prev = self.list_widget.itemWidget(prev)
            if isinstance(w_prev, _InstanceCardWidget):
                w_prev.set_selected(False)
        if not current:
            return
        w_cur = self.list_widget.itemWidget(current)
        if isinstance(w_cur, _InstanceCardWidget):
            w_cur.set_selected(True)

        avd: AvdInfo = current.data(Qt.ItemDataRole.UserRole)
        ov = self.settings.get_overrides(avd.name)

        self.spn_cpu.setValue(avd.cpu_cores)
        self.spn_ram.setValue(avd.ram_mb)

        w, h = max(avd.width, avd.height), min(avd.width, avd.height)
        matched_res = 1
        for i in range(self.cmb_res.count()):
            rw, rh, _ = self.cmb_res.itemData(i)
            if rw == w and rh == h:
                matched_res = i
                break
        self.cmb_res.setCurrentIndex(matched_res)

        for i in range(self.cmb_fps.count()):
            if self.cmb_fps.itemData(i) == ov.vsync_fps:
                self.cmb_fps.setCurrentIndex(i)
                break

        for i in range(self.cmb_gpu.count()):
            if self.cmb_gpu.itemData(i) == ov.gpu_mode:
                self.cmb_gpu.setCurrentIndex(i)
                break

        self.chk_low_ram.setChecked(ov.low_ram_mode)
        self.chk_no_snap_save.setChecked(ov.no_snapshot_save)
        self.chk_no_audio.setChecked(ov.no_audio)
        self.chk_throttle.setChecked(ov.throttle_when_hidden)

    def _create_instance(self) -> None:
        img = self.cmb_sysimg.currentData()
        if not img:
            QMessageBox.warning(self, "Thiếu System Image", "Chưa có System Image nào trong Android SDK.")
            return
        raw_name = self.inp_new_name.text().strip()
        preset_key = self.cmb_preset.currentData()
        preset = PRESETS[preset_key]

        try:
            created = self.sdk.create_gaming_avd(
                name=raw_name,
                display_name=f"{raw_name} ({preset_key.upper()})",
                image=img,
                cpu_cores=preset.cpu_cores,
                ram_mb=preset.ram_mb,
                width=preset.width,
                height=preset.height,
                dpi=preset.dpi,
            )
            ov = self.settings.get_overrides(created.name)
            ov.vsync_fps = preset.vsync_fps
            ov.no_audio = preset_key in ("potato", "eco")
            ov.low_ram_mode = preset_key == "potato"
            ov.no_snapshot_save = preset_key == "potato"
            if preset_key == "potato":
                ov.gpu_mode = "angle_indirect"
            self.settings.set_overrides(created.name, ov)
            self._refresh_all()
            self.instancesChanged.emit(created.name)
            QMessageBox.information(
                self,
                "Đã tạo máy ảo",
                f"Đã tạo thành công máy ảo '{created.name}' ({preset.width}x{preset.height}, {preset.vsync_fps} FPS)!",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi tạo máy ảo", str(exc))

    def _save_hardware_changes(self) -> None:
        avd = self._selected_avd()
        if not avd:
            return
        w, h, dpi = self.cmb_res.currentData()
        fps = int(self.cmb_fps.currentData())
        gpu = str(self.cmb_gpu.currentData())

        try:
            self.sdk.update_avd_hardware(
                avd_name=avd.name,
                cpu_cores=self.spn_cpu.value(),
                ram_mb=self.spn_ram.value(),
                width=w,
                height=h,
                dpi=dpi,
            )
            ov = self.settings.get_overrides(avd.name)
            ov.vsync_fps = fps
            ov.gpu_mode = gpu
            ov.low_ram_mode = self.chk_low_ram.isChecked()
            ov.no_snapshot_save = self.chk_no_snap_save.isChecked()
            ov.no_audio = self.chk_no_audio.isChecked()
            ov.throttle_when_hidden = self.chk_throttle.isChecked()
            self.settings.set_overrides(avd.name, ov)
            self._refresh_all()
            self.instancesChanged.emit(avd.name)
            note = (
                "\n(Khởi động lại máy ảo để áp dụng cấu hình mới.)"
                if (avd.name == self.active_avd_name and self.is_running)
                else ""
            )
            QMessageBox.information(self, "Đã lưu", f"Đã cập nhật cấu hình cho {avd.name}!{note}")
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi lưu cấu hình", str(exc))

    def _apply_potato_one_click(self) -> None:
        """Instant 1-click tuning for weak 4GB-8GB RAM laptops & integrated GPUs."""
        self.spn_cpu.setValue(2)
        self.spn_ram.setValue(1536)
        self.cmb_res.setCurrentIndex(0)  # 960 x 540 (213 DPI)
        self.cmb_fps.setCurrentIndex(0)  # 30 FPS
        for i in range(self.cmb_gpu.count()):
            if self.cmb_gpu.itemData(i) == "angle_indirect":
                self.cmb_gpu.setCurrentIndex(i)
                break
        self.chk_low_ram.setChecked(True)
        self.chk_no_snap_save.setChecked(True)
        self._save_hardware_changes()

    def _wipe_snapshots(self) -> None:
        avd = self._selected_avd()
        if not avd:
            return
        if avd.name == self.active_avd_name and self.is_running:
            QMessageBox.warning(self, "Đang chạy", "Hãy tắt máy ảo trước khi xóa snapshot.")
            return
        removed = self.sdk.clear_avd_snapshots(avd.name)
        msg = (
            f"Đã xóa Quickboot Snapshot của '{avd.name}'. Lần sau máy sẽ khởi động sạch."
            if removed
            else f"Máy ảo '{avd.name}' hiện không có Quickboot Snapshot nào."
        )
        QMessageBox.information(self, "Quản lý Snapshot", msg)

    def _clone_selected(self) -> None:
        avd = self._selected_avd()
        if not avd:
            return
        if avd.name == self.active_avd_name and self.is_running:
            QMessageBox.warning(self, "Đang chạy", "Hãy tắt máy ảo nguồn trước khi nhân bản để đảm bảo toàn vẹn dữ liệu.")
            return
        default_name = f"{avd.name}_Clone"
        new_name, ok = QInputDialog.getText(
            self,
            "Nhân bản Máy ảo (Clone AVD)",
            f"Nhập tên bản sao cho '{avd.name}' (giữ toàn bộ game đã cài):",
            text=default_name,
        )
        if not ok or not new_name.strip():
            return

        self.btn_clone.setEnabled(False)
        self.btn_clone.setText(" Đang nhân bản...")
        src_ov = self.settings.get_overrides(avd.name)

        def _worker() -> None:
            try:
                created = self.sdk.clone_avd(avd, new_name.strip())
                self.settings.set_overrides(created.name, src_ov)
                self._clone_signals.finished.emit(True, created.name, f"Đã nhân bản thành công máy ảo '{created.name}'!")
            except Exception as exc:
                self._clone_signals.finished.emit(False, "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_clone_finished(self, ok: bool, created_name: str, msg: str) -> None:
        self.btn_clone.setEnabled(True)
        self.btn_clone.setText(" Nhân bản")
        if ok:
            self._refresh_all()
            self.instancesChanged.emit(created_name)
            QMessageBox.information(self, "Nhân bản thành công", msg)
        else:
            QMessageBox.warning(self, "Lỗi nhân bản máy ảo", msg)

    def _delete_selected(self) -> None:
        avd = self._selected_avd()
        if not avd:
            return
        if avd.name == self.active_avd_name and self.is_running:
            QMessageBox.warning(self, "Đang chạy", "Hãy tắt máy ảo này trước khi xóa.")
            return
        ans = QMessageBox.question(
            self,
            "Xác nhận xóa",
            f"Bạn có chắc muốn xóa vĩnh viễn máy ảo '{avd.name}' và toàn bộ dữ liệu bên trong?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.sdk.delete_avd(avd.name)
            self._refresh_all()
            self.instancesChanged.emit("")

    def _spawn_avd_window(self, avd: AvdInfo, read_only: bool = False) -> None:
        main_py = PROJECT_ROOT / "main.py"
        cmd = [sys.executable, str(main_py), "--avd", avd.name, "--autostart"]
        if read_only:
            cmd.append("--readonly")
        subprocess.Popen(cmd, cwd=str(PROJECT_ROOT))

    def _spawn_multi_instance(self) -> None:
        avd = self._selected_avd()
        if avd:
            self._spawn_avd_window(avd, read_only=False)

    def _spawn_shared_readonly(self) -> None:
        avd = self._selected_avd()
        if avd:
            self._spawn_avd_window(avd, read_only=True)

    def _upgrade_selected_os(self) -> None:
        avd = self._selected_avd()
        img = self.cmb_upgrade_img.currentData()
        if not avd or not img:
            return
        if avd.name == self.active_avd_name and self.is_running:
            QMessageBox.warning(self, "Đang chạy", "Hãy tắt máy ảo trước khi nâng cấp nhân Android.")
            return
        ans = QMessageBox.question(
            self,
            "Nâng cấp Nhân Android giữ nguyên Dữ liệu",
            f"Chuyển '{avd.name}' sang nhân:\n{img.display_name}\n\n"
            "Toàn bộ tài khoản Google, xác thực 2FA và game đã cài sẽ được giữ nguyên (tương tự cập nhật OTA).",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            self.sdk.upgrade_avd_system_image(avd.name, img)
            self._refresh_all()
            self.instancesChanged.emit(avd.name)
            QMessageBox.information(
                self,
                "Nâng cấp thành công",
                f"Đã cập nhật nhân Android cho '{avd.name}' mà không mất dữ liệu đăng nhập!",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi nâng cấp nhân Android", str(exc))

    def _export_selected_backup(self) -> None:
        avd = self._selected_avd()
        if not avd:
            return
        if avd.name == self.active_avd_name and self.is_running:
            QMessageBox.warning(self, "Đang chạy", "Hãy tắt máy ảo trước khi đóng gói sao lưu để đảm bảo toàn vẹn dữ liệu.")
            return
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            f"Sao lưu Máy ảo & Phiên Google ({avd.name})",
            str(Path.home() / "Desktop" / f"{avd.name}_backup.zip"),
            "Chill Emu AVD Backup (*.zip)",
        )
        if not out_str:
            return
        out_path = Path(out_str)
        self.btn_export.setEnabled(False)
        self.btn_import.setEnabled(False)
        self._lbl_bg_status.show()

        def _worker() -> None:
            try:
                self.sdk.export_avd_backup(
                    avd, out_path, on_progress=lambda s: self._arc_signals.progress.emit(s)
                )
                self._arc_signals.finished.emit(True, avd.name, f"Đã sao lưu máy ảo ra:\n{out_path}")
            except Exception as exc:
                self._arc_signals.finished.emit(False, "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _import_backup_archive(self) -> None:
        in_str, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn gói Backup Máy ảo (.zip) để khôi phục",
            str(Path.home() / "Desktop"),
            "Chill Emu AVD Backup (*.zip)",
        )
        if not in_str:
            return
        in_path = Path(in_str)
        default_name = in_path.stem.replace("_backup", "")
        target_name, ok = QInputDialog.getText(
            self,
            "Khôi phục Máy ảo (Giữ nguyên phiên Google)",
            "Tên máy ảo sau khi khôi phục:",
            text=default_name,
        )
        if not ok or not target_name.strip():
            return

        self.btn_export.setEnabled(False)
        self.btn_import.setEnabled(False)
        self._lbl_bg_status.show()

        def _worker() -> None:
            try:
                restored = self.sdk.import_avd_backup(
                    in_path,
                    target_name=target_name.strip(),
                    on_progress=lambda s: self._arc_signals.progress.emit(s),
                )
                self._arc_signals.finished.emit(
                    True,
                    restored.name,
                    f"Đã khôi phục thành công '{restored.name}' (giữ nguyên phiên đăng nhập & dữ liệu)!",
                )
            except Exception as exc:
                self._arc_signals.finished.emit(False, "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_arc_progress(self, msg: str) -> None:
        self._lbl_bg_status.setText(msg)

    def _on_arc_finished(self, ok: bool, avd_name: str, msg: str) -> None:
        self.btn_export.setEnabled(True)
        self.btn_import.setEnabled(True)
        self._lbl_bg_status.hide()
        if ok:
            self._refresh_all()
            self.instancesChanged.emit(avd_name)
            QMessageBox.information(self, "Hoàn tất", msg)
        else:
            QMessageBox.warning(self, "Lỗi Sao lưu / Khôi phục", msg)

    def _start_image_download(
        self,
        package_id: str = "system-images;android-34;google_apis_playstore;x86_64",
        label: str = "Android 14 Chuẩn Game",
    ) -> None:
        self._btn_dl_img.setEnabled(False)
        self._btn_dl_lite.setEnabled(False)
        self._btn_dl_img.setText(f" Đang tải {label}...")

        def _worker() -> None:
            ok, msg = self.sdk.install_recommended_gaming_image(
                package_id=package_id,
                on_output=lambda line: self._dl_signals.progress.emit(line),
            )
            self._dl_signals.finished.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_dl_progress(self, line: str) -> None:
        short = line[:95] + ("..." if len(line) > 95 else "")
        self._lbl_compat.setText(f"<b>Đang tải System Image:</b> {short}")

    def _on_dl_finished(self, ok: bool, msg: str) -> None:
        self._btn_dl_img.setEnabled(True)
        self._btn_dl_lite.setEnabled(True)
        self._btn_dl_img.setText(" Android 14 Chuẩn Game")
        if ok:
            self._refresh_all()
            QMessageBox.information(self, "Hoàn tất", msg)
        else:
            QMessageBox.warning(self, "Không thể tải tự động", msg)
