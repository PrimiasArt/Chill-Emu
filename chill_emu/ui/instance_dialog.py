"""Multi-Instance & Performance Tuning Dialog (BlueStacks Multi-Instance style)."""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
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


class _DownloadSignals(QObject):
    progress = Signal(str)
    finished = Signal(bool, str)


class InstanceManagerDialog(QDialog):
    """Create, clone, tune hardware (Eco/Balanced/Ultra), and launch multiple instances."""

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

        self.setWindowTitle("Chill Emu — Quản lý Máy ảo & Multi-Instance")
        self.resize(820, 540)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # Compatibility banner if only 16KB page-size image is installed
        self._compat_banner = QWidget()
        self._compat_banner.setStyleSheet(
            "background-color: #1e293b; border: 1px solid #f59e0b; border-radius: 8px; padding: 6px;"
        )
        banner_lay = QHBoxLayout(self._compat_banner)
        banner_lay.setContentsMargins(10, 6, 10, 6)
        self._lbl_compat = QLabel(
            "💡 <b>Gợi ý tương thích Game:</b> Máy đang dùng nhân Android 16KB Page Size. "
            "Để chơi mượt 99% game Google Play cũ & mới, nên tải thêm nhân <b>Android 14 (4KB + Google Play)</b>."
        )
        self._lbl_compat.setWordWrap(True)
        self._lbl_compat.setStyleSheet("border: none; background: transparent;")
        banner_lay.addWidget(self._lbl_compat, 1)

        self._btn_dl_img = QPushButton("⬇ Tải Android 14 Chuẩn Game")
        self._btn_dl_img.setObjectName("PrimaryBtn")
        self._btn_dl_img.clicked.connect(self._start_image_download)
        banner_lay.addWidget(self._btn_dl_img)
        root.addWidget(self._compat_banner)

        # Main split layout
        split = QHBoxLayout()
        split.setSpacing(14)
        root.addLayout(split, 1)

        # Left column: Instance list + New/Launch Multi-Instance
        left_col = QVBoxLayout()
        lbl_list = QLabel("<b>Danh sách Máy ảo (Instances)</b>")
        left_col.addWidget(lbl_list)

        self.list_widget = QListWidget()
        self.list_widget.currentItemChanged.connect(self._on_selection_changed)
        left_col.addWidget(self.list_widget, 1)

        left_btns = QHBoxLayout()
        self.btn_spawn = QPushButton("🚀 Mở cửa sổ Multi-Instance mới")
        self.btn_spawn.setObjectName("PrimaryBtn")
        self.btn_spawn.setToolTip("Mở thêm một cửa sổ Chill Emu độc lập để treo nhiều tài khoản cùng lúc")
        self.btn_spawn.clicked.connect(self._spawn_multi_instance)
        left_btns.addWidget(self.btn_spawn)

        self.btn_delete = QPushButton("🗑 Xóa")
        self.btn_delete.setObjectName("DangerBtn")
        self.btn_delete.clicked.connect(self._delete_selected)
        left_btns.addWidget(self.btn_delete)
        left_col.addLayout(left_btns)
        split.addLayout(left_col, 5)

        # Right column: Create New + Edit Selected Hardware
        right_col = QVBoxLayout()

        # Group 1: Quick Create New Instance
        grp_create = QGroupBox("➕ Tạo Máy ảo Mới (Treo thêm Acc / Chơi Game)")
        lay_create = QFormLayout(grp_create)
        lay_create.setSpacing(8)

        self.inp_new_name = QLineEdit("ChillEmu_2")
        lay_create.addRow("Tên máy ảo:", self.inp_new_name)

        self.cmb_preset = QComboBox()
        for key, preset in PRESETS.items():
            self.cmb_preset.addItem(preset.label, key)
        self.cmb_preset.setCurrentIndex(1)  # Balanced default
        lay_create.addRow("Chế độ tối ưu:", self.cmb_preset)

        self.cmb_sysimg = QComboBox()
        lay_create.addRow("Nhân Android:", self.cmb_sysimg)

        btn_create = QPushButton("✨ Tạo máy ảo ngay")
        btn_create.setObjectName("PrimaryBtn")
        btn_create.clicked.connect(self._create_instance)
        lay_create.addRow("", btn_create)
        right_col.addWidget(grp_create)

        # Group 2: Tune Selected Instance
        grp_tune = QGroupBox("⚙ Tinh chỉnh Phần cứng Máy đang chọn")
        lay_tune = QFormLayout(grp_tune)
        lay_tune.setSpacing(8)

        self.spn_cpu = QSpinBox()
        self.spn_cpu.setRange(1, 16)
        self.spn_cpu.setSuffix(" nhân CPU")
        lay_tune.addRow("Số nhân CPU:", self.spn_cpu)

        self.spn_ram = QSpinBox()
        self.spn_ram.setRange(1536, 16384)
        self.spn_ram.setSingleStep(512)
        self.spn_ram.setSuffix(" MB")
        lay_tune.addRow("Dung lượng RAM:", self.spn_ram)

        self.cmb_res = QComboBox()
        self.cmb_res.addItem("1280 x 720 (HD - Nhẹ treo máy, 240 DPI)", (1280, 720, 240))
        self.cmb_res.addItem("1600 x 900 (HD+ - Chuẩn mượt, 280 DPI)", (1600, 900, 280))
        self.cmb_res.addItem("1920 x 1080 (Full HD - Sắc nét, 320 DPI)", (1920, 1080, 320))
        self.cmb_res.addItem("2560 x 1440 (2K QHD - Siêu nét, 400 DPI)", (2560, 1440, 400))
        lay_tune.addRow("Độ phân giải:", self.cmb_res)

        self.cmb_fps = QComboBox()
        self.cmb_fps.addItem("30 FPS (Tiết kiệm CPU/GPU khi treo máy)", 30)
        self.cmb_fps.addItem("60 FPS (Mượt chuẩn)", 60)
        self.cmb_fps.addItem("120 FPS ( Tốc độ cao RTX Gaming)", 120)
        lay_tune.addRow("Tần số quét:", self.cmb_fps)

        self.cmb_gpu = QComboBox()
        self.cmb_gpu.addItem("GPU Rời trực tiếp (host - Khuyên dùng cho RTX)", "host")
        self.cmb_gpu.addItem("ANGLE Direct3D 11 (angle_indirect - Tương thích)", "angle_indirect")
        self.cmb_gpu.addItem("Vulkan Native (vulkan)", "vulkan")
        lay_tune.addRow("Chế độ Đồ họa:", self.cmb_gpu)

        self.btn_save_hw = QPushButton("💾 Lưu cấu hình máy đang chọn")
        self.btn_save_hw.clicked.connect(self._save_hardware_changes)
        lay_tune.addRow("", self.btn_save_hw)

        right_col.addWidget(grp_tune)
        right_col.addStretch(1)
        split.addLayout(right_col, 6)

        self._refresh_all()

    def _refresh_all(self) -> None:
        images = self.sdk.list_system_images()
        self.cmb_sysimg.clear()
        has_4k_play = False
        for img in images:
            self.cmb_sysimg.addItem(img.display_name, img)
            if img.has_playstore and not img.is_16k_page:
                has_4k_play = True
        self._compat_banner.setVisible(not has_4k_play)

        avds = self.sdk.list_avds()
        self.list_widget.clear()
        next_idx = len([a for a in avds if a.name.startswith("ChillEmu_")]) + 1
        self.inp_new_name.setText(f"ChillEmu_{next_idx}")

        select_row = 0
        for idx, avd in enumerate(avds):
            ov = self.settings.get_overrides(avd.name)
            play_tag = "Play Store" if avd.has_playstore else "AOSP"
            active_tag = " [Đang mở ở cửa sổ này]" if (avd.name == self.active_avd_name and self.is_running) else ""
            txt = (
                f"{avd.display_name} ({avd.name}){active_tag}\n"
                f"   {avd.cpu_cores} CPU • {avd.ram_mb} MB RAM • {avd.width}x{avd.height} • {ov.vsync_fps} FPS • {play_tag}"
            )
            item = QListWidgetItem(txt)
            item.setData(Qt.ItemDataRole.UserRole, avd)
            self.list_widget.addItem(item)
            if avd.name == self.active_avd_name:
                select_row = idx

        if avds:
            self.list_widget.setCurrentRow(select_row)

    def _selected_avd(self) -> Optional[AvdInfo]:
        item = self.list_widget.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _on_selection_changed(self, current: Optional[QListWidgetItem], _prev) -> None:
        if not current:
            return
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

    def _spawn_multi_instance(self) -> None:
        avd = self._selected_avd()
        if not avd:
            return
        main_py = PROJECT_ROOT / "main.py"
        subprocess.Popen(
            [sys.executable, str(main_py), "--avd", avd.name, "--autostart"],
            cwd=str(PROJECT_ROOT),
        )

    def _start_image_download(self) -> None:
        self._btn_dl_img.setEnabled(False)
        self._btn_dl_img.setText("⏳ Đang tải (~1.4 GB)...")

        def _worker() -> None:
            ok, msg = self.sdk.install_recommended_gaming_image(
                package_id="system-images;android-34;google_apis_playstore;x86_64",
                on_output=lambda line: self._dl_signals.progress.emit(line),
            )
            self._dl_signals.finished.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_dl_progress(self, line: str) -> None:
        short = line[:95] + ("..." if len(line) > 95 else "")
        self._lbl_compat.setText(f"⬇ <b>Đang tải Android 14 (Google Play 4KB):</b> {short}")

    def _on_dl_finished(self, ok: bool, msg: str) -> None:
        self._btn_dl_img.setEnabled(True)
        self._btn_dl_img.setText("⬇ Tải Android 14 Chuẩn Game")
        if ok:
            self._refresh_all()
            QMessageBox.information(self, "Hoàn tất", msg)
        else:
            QMessageBox.warning(self, "Không thể tải tự động", msg)
