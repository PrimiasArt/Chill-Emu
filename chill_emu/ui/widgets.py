"""Reusable modern UI widgets: Launchpad + Boot Stepper, In-App Toast, Mini Perf HUD, and Log Viewer."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chill_emu.backend.sdk_manager import AvdInfo
from chill_emu.config import InstanceOverrides
from chill_emu.ui.icons import svg_icon


class ToastBanner(QFrame):
    """Non-blocking in-app toast notification anchored at the bottom-center of the stage."""

    _PALETTES = {
        "info": ("#0f1e36", "#38bdf8", "#e0f2fe"),
        "success": ("#0a2a20", "#10b981", "#d1fae5"),
        "warning": ("#2f2108", "#f59e0b", "#fef3c7"),
        "error": ("#331015", "#ef4444", "#fee2e2"),
    }

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(8)

        self._dot = QLabel("●")
        self._dot.setStyleSheet("border: none; background: transparent; font-size: 11px;")
        lay.addWidget(self._dot)

        self._lbl = QLabel("")
        self._lbl.setStyleSheet("border: none; background: transparent; font-size: 12px; font-weight: 600;")
        self._lbl.setWordWrap(False)
        lay.addWidget(self._lbl)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_toast(self, message: str, level: str = "info", duration_ms: int = 2800) -> None:
        bg, border, fg = self._PALETTES.get(level, self._PALETTES["info"])
        self.setStyleSheet(
            f"ToastBanner {{ background-color: {bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )
        self._dot.setStyleSheet(f"border: none; background: transparent; color: {border}; font-size: 11px;")
        self._lbl.setStyleSheet(
            f"border: none; background: transparent; color: {fg}; font-size: 12px; font-weight: 600;"
        )
        self._lbl.setText(message)
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        self._timer.start(duration_ms)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if not parent:
            return
        max_w = max(180, parent.width() - 32)
        w = min(self.sizeHint().width() + 8, max_w)
        h = max(34, self.sizeHint().height())
        x = (parent.width() - w) // 2
        y = max(12, parent.height() - h - 18)
        self.setGeometry(x, y, w, h)


class PerfHudWidget(QFrame):
    """Compact translucent live telemetry pill (CPU%, RAM MB, Target FPS, AFK status)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(
            "PerfHudWidget { background-color: rgba(9, 13, 22, 205); "
            "border: 1px solid rgba(56, 189, 248, 120); border-radius: 8px; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(10)

        self._lbl_fps = QLabel("60 Hz")
        self._lbl_fps.setStyleSheet("color: #34d399; font-weight: 800; font-size: 11px; background: transparent;")
        self._lbl_cpu = QLabel("CPU 0%")
        self._lbl_cpu.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 11px; background: transparent;")
        self._lbl_ram = QLabel("RAM 0 MB")
        self._lbl_ram.setStyleSheet("color: #cbd5e1; font-weight: 600; font-size: 11px; background: transparent;")
        self._lbl_extra = QLabel("")
        self._lbl_extra.setStyleSheet("color: #c084fc; font-weight: 700; font-size: 11px; background: transparent;")

        lay.addWidget(self._lbl_fps)
        lay.addWidget(self._lbl_cpu)
        lay.addWidget(self._lbl_ram)
        lay.addWidget(self._lbl_extra)
        self.hide()

    def update_metrics(
        self,
        fps: int,
        cpu_pct: float,
        ram_mb: float,
        extra: str = "",
    ) -> None:
        self._lbl_fps.setText(f"{fps} Hz")
        self._lbl_cpu.setText(f"CPU {cpu_pct:.1f}%")
        if ram_mb >= 1024:
            self._lbl_ram.setText(f"RAM {ram_mb / 1024.0:.2f} GB")
        else:
            self._lbl_ram.setText(f"RAM {ram_mb:.0f} MB")
        self._lbl_extra.setText(extra)
        self._lbl_extra.setVisible(bool(extra))
        self.adjustSize()
        self.move(12, 12)
        self.raise_()


class LaunchpadWidget(QWidget):
    """Modern gaming Launchpad dashboard with instance specs and live 4-step Boot Stepper."""

    startRequested = Signal()
    coldBootRequested = Signal()
    openInstancesRequested = Signal()
    openSettingsRequested = Signal()
    openLogsRequested = Signal()

    _STEPS = [
        "1. Khởi chạy nhân WHPX & QEMU",
        "2. Nhúng màn hình tăng tốc GPU",
        "3. Khởi động Android & kênh gRPC",
        "4. Sẵn sàng chơi game",
    ]

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.setContentsMargins(20, 20, 20, 20)

        self.card = QFrame()
        self.card.setObjectName("LaunchCard")
        self.card.setMaximumWidth(560)
        self.card.setMinimumWidth(300)
        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(26, 24, 26, 22)
        card_lay.setSpacing(14)

        # Header Brand
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(svg_icon("bolt", "#38bdf8", "#38bdf8", size=28, stroke_width=2.2).pixmap(28, 28))
        icon_lbl.setStyleSheet("background: transparent; border: none;")
        hdr.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_title = QLabel("CHILL EMU")
        self.lbl_title.setStyleSheet(
            "font-size: 22px; font-weight: 900; color: #f8fafc; letter-spacing: 1.5px; background: transparent;"
        )
        self.lbl_sub = QLabel("Android Gaming Shell • WHPX + GPU Host • gRPC < 2ms")
        self.lbl_sub.setStyleSheet("font-size: 11px; color: #64748b; background: transparent;")
        title_col.addWidget(self.lbl_title)
        title_col.addWidget(self.lbl_sub)
        hdr.addLayout(title_col, 1)
        card_lay.addLayout(hdr)

        # Instance Specs Summary Panel
        self.spec_frame = QFrame()
        self.spec_frame.setObjectName("SpecChip")
        spec_lay = QVBoxLayout(self.spec_frame)
        spec_lay.setContentsMargins(14, 10, 14, 10)
        spec_lay.setSpacing(4)

        self.lbl_avd_name = QLabel("Chưa chọn máy ảo")
        self.lbl_avd_name.setStyleSheet("font-size: 14px; font-weight: 700; color: #38bdf8; background: transparent;")
        self.lbl_avd_specs = QLabel("Hãy mở Quản lý Máy ảo để tạo mới.")
        self.lbl_avd_specs.setWordWrap(True)
        self.lbl_avd_specs.setStyleSheet("font-size: 12px; color: #cbd5e1; background: transparent;")
        spec_lay.addWidget(self.lbl_avd_name)
        spec_lay.addWidget(self.lbl_avd_specs)
        card_lay.addWidget(self.spec_frame)

        # Boot Progress Stepper (hidden when idle)
        self.boot_panel = QFrame()
        self.boot_panel.setObjectName("SpecChip")
        boot_lay = QVBoxLayout(self.boot_panel)
        boot_lay.setContentsMargins(14, 12, 14, 12)
        boot_lay.setSpacing(6)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background: #0b1120; border-radius: 3px; border: none; }"
            "QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
            "stop:0 #0284c7, stop:1 #38bdf8); border-radius: 3px; }"
        )
        boot_lay.addWidget(self.progress_bar)

        self._step_labels: List[QLabel] = []
        for text in self._STEPS:
            lbl = QLabel(f"○  {text}")
            lbl.setStyleSheet("font-size: 12px; color: #64748b; background: transparent;")
            boot_lay.addWidget(lbl)
            self._step_labels.append(lbl)

        self.btn_view_logs = QPushButton("Xem Log Khởi động")
        self.btn_view_logs.setIcon(svg_icon("terminal", "#94a3b8", "#38bdf8", size=14))
        self.btn_view_logs.setObjectName("GhostBtn")
        self.btn_view_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_logs.clicked.connect(self.openLogsRequested.emit)
        boot_lay.addWidget(self.btn_view_logs, 0, Qt.AlignmentFlag.AlignRight)

        self.boot_panel.hide()
        card_lay.addWidget(self.boot_panel)

        # Primary CTA button
        self.btn_big_start = QPushButton("  KHỞI ĐỘNG MÁY ẢO CHƠI GAME")
        self.btn_big_start.setIcon(svg_icon("play", "#ffffff", "#ffffff", size=16))
        self.btn_big_start.setObjectName("PrimaryBtn")
        self.btn_big_start.setMinimumHeight(42)
        self.btn_big_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_big_start.setStyleSheet("font-size: 13px; font-weight: 800; border-radius: 9px;")
        self.btn_big_start.clicked.connect(self.startRequested.emit)
        card_lay.addWidget(self.btn_big_start)

        # Secondary Action Row
        sec_row = QHBoxLayout()
        sec_row.setSpacing(8)

        self.btn_cold_boot = QPushButton(" Cold Boot")
        self.btn_cold_boot.setIcon(svg_icon("cold_boot", "#cbd5e1", "#38bdf8", size=14))
        self.btn_cold_boot.setObjectName("GhostBtn")
        self.btn_cold_boot.setToolTip("Khởi động sạch bỏ qua Quickboot Snapshot (dùng khi máy ảo bị treo)")
        self.btn_cold_boot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cold_boot.clicked.connect(self.coldBootRequested.emit)
        sec_row.addWidget(self.btn_cold_boot, 1)

        self.btn_instances = QPushButton(" Máy ảo")
        self.btn_instances.setIcon(svg_icon("layers", "#cbd5e1", "#38bdf8", size=14))
        self.btn_instances.setObjectName("GhostBtn")
        self.btn_instances.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_instances.clicked.connect(self.openInstancesRequested.emit)
        sec_row.addWidget(self.btn_instances, 1)

        self.btn_settings = QPushButton(" Cài đặt")
        self.btn_settings.setIcon(svg_icon("settings", "#cbd5e1", "#38bdf8", size=14))
        self.btn_settings.setObjectName("GhostBtn")
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self.openSettingsRequested.emit)
        sec_row.addWidget(self.btn_settings, 1)

        card_lay.addLayout(sec_row)

        lbl_tip = QLabel("Kéo thả file .APK / .XAPK trực tiếp vào đây để cài game • F11 Toàn màn hình • F10 Boss Key")
        lbl_tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_tip.setWordWrap(True)
        lbl_tip.setStyleSheet("font-size: 11px; color: #64748b; background: transparent; margin-top: 2px;")
        card_lay.addWidget(lbl_tip)

        root.addWidget(self.card)

    def set_avd_summary(self, avd: Optional[AvdInfo], overrides: Optional[InstanceOverrides]) -> None:
        if not avd:
            self.lbl_avd_name.setText("Chưa có máy ảo")
            self.lbl_avd_specs.setText("Nhấn nút 'Máy ảo' để tạo máy ảo Android mới.")
            return
        ov = overrides or InstanceOverrides()
        short_s, long_s = min(avd.width, avd.height), max(avd.width, avd.height)
        audio_txt = "Tắt âm (Eco)" if ov.no_audio else "Âm thanh Bật"
        lowram_txt = " • Low-RAM" if (ov.low_ram_mode or avd.ram_mb <= 2048) else ""
        play_txt = "Google Play" if avd.has_playstore else "AOSP"
        self.lbl_avd_name.setText(f"{avd.display_name}  ({avd.name})")
        self.lbl_avd_specs.setText(
            f"{avd.cpu_cores} CPU  •  {avd.ram_mb} MB RAM{lowram_txt}  •  {long_s}×{short_s} @ {ov.vsync_fps}Hz\n"
            f"GPU: {ov.gpu_mode}  •  {play_txt}  •  {audio_txt}"
        )

    def set_boot_stage(self, stage: int) -> None:
        """stage: 0 = idle, 1..4 = booting steps."""
        is_booting = stage > 0
        self.boot_panel.setVisible(is_booting)
        self.btn_big_start.setEnabled(not is_booting)
        self.btn_cold_boot.setEnabled(not is_booting)
        if not is_booting:
            self.btn_big_start.setText("  KHỞI ĐỘNG MÁY ẢO CHƠI GAME")
            self.progress_bar.setValue(0)
            return

        self.btn_big_start.setText("  ĐANG KHỞI ĐỘNG MÁY ẢO...")
        self.progress_bar.setValue(min(100, stage * 25))
        for idx, lbl in enumerate(self._step_labels, start=1):
            base = self._STEPS[idx - 1]
            if idx < stage:
                lbl.setText(f"✓  {base}")
                lbl.setStyleSheet("font-size: 12px; color: #34d399; font-weight: 600; background: transparent;")
            elif idx == stage:
                lbl.setText(f"◉  {base}...")
                lbl.setStyleSheet("font-size: 12px; color: #38bdf8; font-weight: 700; background: transparent;")
            else:
                lbl.setText(f"○  {base}")
                lbl.setStyleSheet("font-size: 12px; color: #475569; background: transparent;")


class LogViewerDialog(QDialog):
    """Monospace live log viewer for diagnosing QEMU/WHPX/GPU startup."""

    def __init__(
        self,
        title: str,
        lines: List[str],
        log_path: Optional[Path] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(740, 440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        if log_path:
            lbl = QLabel(f"File log: {log_path}")
            lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
            lay.addWidget(lbl)

        self.editor = QPlainTextEdit()
        self.editor.setReadOnly(True)
        self.editor.setFont(QFont("Consolas", 10))
        self.editor.setStyleSheet(
            "background-color: #070b12; color: #cbd5e1; border: 1px solid #1e293b; border-radius: 8px; padding: 8px;"
        )
        self.editor.setPlainText("\n".join(lines) if lines else "(Chưa có dòng log nào từ emulator)")
        lay.addWidget(self.editor, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_copy = QPushButton("Sao chép Log")
        btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(self.editor.toPlainText()))
        btn_close = QPushButton("Đóng")
        btn_close.setObjectName("PrimaryBtn")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_copy)
        btn_row.addWidget(btn_close)
        lay.addLayout(btn_row)
