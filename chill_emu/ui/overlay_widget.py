"""Pro Dual-Mode Translucent HUD & Interactive Keymapping Editor Overlay.

Supports:
- WASD 8-way D-Pad (with resize handle)
- Tap / Rapid-Fire / AFK Auto-Click spots
- Directional Swipe gestures (start -> end arrow)
- MOBA Skill Aim (cursor-directed cast ring)
- Multi-Step Macro Combos (numbered chain + step editor)
- FPS Free-Look Camera + Left-Click Fire anchor
- Live HUD opacity slider, Duplicate-key warning, Separate Save / Cancel (Esc), & Play-mode press glow
"""

from __future__ import annotations

import math
from typing import Callable, List, Optional, Set, Tuple

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QMenu,
    QPushButton,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from chill_emu.backend.win32_embed import set_overlay_click_through, set_window_owner
from chill_emu.input.keymapper import (
    AimSkillMapping,
    DpadMapping,
    FreeLookMapping,
    KeymapProfile,
    MacroMapping,
    MacroStep,
    SwipeMapping,
    TapMapping,
    normalize_vk,
    vk_to_name,
)
from chill_emu.ui.icons import svg_icon


class _MacroStepsDialog(QDialog):
    """Compact step editor for adjusting delays and hold times in a Macro Combo."""

    def __init__(self, macro: MacroMapping, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.macro = macro
        self.setWindowTitle(f"Chỉnh chuỗi Macro — {macro.label} ({macro.key or '?'})")
        self.resize(420, 320)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        lbl = QLabel("Các bước chạm tuần tự (mẹo: kéo trực tiếp từng điểm số 1, 2, 3... trên màn hình game):")
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        lay.addWidget(lbl)

        self.list_steps = QListWidget()
        self.list_steps.currentRowChanged.connect(self._on_row_changed)
        lay.addWidget(self.list_steps, 1)

        edit_row = QHBoxLayout()
        edit_row.addWidget(QLabel("Trễ sau bước (ms):"))
        self.spn_delay = QSpinBox()
        self.spn_delay.setRange(10, 5000)
        self.spn_delay.setSingleStep(20)
        self.spn_delay.valueChanged.connect(self._apply_delay)
        edit_row.addWidget(self.spn_delay)

        edit_row.addWidget(QLabel("Giữ (ms):"))
        self.spn_hold = QSpinBox()
        self.spn_hold.setRange(15, 800)
        self.spn_hold.setSingleStep(10)
        self.spn_hold.valueChanged.connect(self._apply_hold)
        edit_row.addWidget(self.spn_hold)
        lay.addLayout(edit_row)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("＋ Thêm bước")
        btn_add.clicked.connect(self._add_step)
        btn_del = QPushButton("Xóa bước")
        btn_del.setObjectName("DangerBtn")
        btn_del.clicked.connect(self._del_step)
        btn_ok = QPushButton("Xong")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_del)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_ok)
        lay.addLayout(btn_row)

        self._refresh()

    def _refresh(self) -> None:
        cur = self.list_steps.currentRow()
        self.list_steps.clear()
        for idx, st in enumerate(self.macro.steps, start=1):
            self.list_steps.addItem(
                f"Bước {idx}: ({st.nx:.2f}, {st.ny:.2f}) • Trễ {st.delay_ms}ms • Giữ {st.hold_ms}ms"
            )
        if self.macro.steps:
            self.list_steps.setCurrentRow(max(0, min(cur, len(self.macro.steps) - 1)))

    def _on_row_changed(self, row: int) -> None:
        if 0 <= row < len(self.macro.steps):
            st = self.macro.steps[row]
            self.spn_delay.blockSignals(True)
            self.spn_hold.blockSignals(True)
            self.spn_delay.setValue(st.delay_ms)
            self.spn_hold.setValue(st.hold_ms)
            self.spn_delay.blockSignals(False)
            self.spn_hold.blockSignals(False)

    def _apply_delay(self, val: int) -> None:
        row = self.list_steps.currentRow()
        if 0 <= row < len(self.macro.steps):
            self.macro.steps[row].delay_ms = val
            self._refresh()

    def _apply_hold(self, val: int) -> None:
        row = self.list_steps.currentRow()
        if 0 <= row < len(self.macro.steps):
            self.macro.steps[row].hold_ms = val
            self._refresh()

    def _add_step(self) -> None:
        if self.macro.steps:
            last = self.macro.steps[-1]
            nx = min(0.95, last.nx + 0.06)
            ny = max(0.08, last.ny - 0.05)
        else:
            nx, ny = self.macro.nx, self.macro.ny
        self.macro.steps.append(MacroStep(nx=nx, ny=ny, delay_ms=100, hold_ms=35))
        self._refresh()
        self.list_steps.setCurrentRow(len(self.macro.steps) - 1)

    def _del_step(self) -> None:
        row = self.list_steps.currentRow()
        if 0 <= row < len(self.macro.steps) and len(self.macro.steps) > 1:
            self.macro.steps.pop(row)
            self._refresh()


class KeymapOverlayWindow(QWidget):
    """Top-level translucent HUD & Pro Drag-and-Drop Keymapping Editor aligned over viewport."""

    profileChanged = Signal()
    editFinished = Signal()
    opacityChanged = Signal(float)

    def __init__(
        self,
        profile: KeymapProfile,
        parent: Optional[QWidget] = None,
        on_save_requested: Optional[Callable[[KeymapProfile], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.profile = profile
        self._backup_profile: Optional[KeymapProfile] = None
        self._on_save_requested = on_save_requested

        self.edit_mode: bool = False
        self.show_hints: bool = True
        self.hint_opacity: float = 0.50
        self.active_toggle_ids: Set[str] = set()
        self.pressed_keys: Set[str] = set()
        self.free_look_active: bool = False
        self.perf_text: str = ""
        self._owner_hwnd: int = 0
        self._last_sync_rect: Optional[Tuple[int, int, int, int]] = None

        # Editor interaction state
        self._create_tool: str = "tap"  # "tap" | "swipe" | "aim" | "macro"
        self._dragging_kind: Optional[str] = None
        self._dragging_id: Optional[str] = None
        self._dragging_subidx: int = -1
        # ("tap", id) | ("dpad", dir) | ("swipe", id) | ("aim", id) | ("macro", id) | ("free_look", "toggle")
        self._selected_target: Optional[Tuple[str, str]] = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setMouseTracking(True)

        self._build_editor_bar()

    def _build_editor_bar(self) -> None:
        self._editor_bar = QWidget(self)
        self._editor_bar.setStyleSheet(
            "QWidget#EditorBar { background-color: rgba(11, 17, 30, 240); "
            "border: 1px solid #0284c7; border-radius: 10px; }"
            "QPushButton, QToolButton { background-color: #162238; color: #e2e8f0; "
            "border: 1px solid #2b3f60; border-radius: 6px; padding: 3px 8px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover, QToolButton:hover { border-color: #38bdf8; background-color: #1e2f4d; }"
            "QToolButton:checked { background-color: #0284c7; border-color: #38bdf8; color: #ffffff; }"
            "QPushButton#SaveBtn { background-color: #0284c7; border-color: #38bdf8; color: #ffffff; }"
            "QPushButton#SaveBtn:hover { background-color: #0ea5e9; }"
            "QPushButton#CancelBtn { background-color: #1e293b; border-color: #475569; color: #cbd5e1; }"
        )
        self._editor_bar.setObjectName("EditorBar")
        vbox = QVBoxLayout(self._editor_bar)
        vbox.setContentsMargins(10, 6, 10, 6)
        vbox.setSpacing(5)

        # Row 1: Creation tools + Save / Cancel
        row1 = QHBoxLayout()
        row1.setSpacing(5)

        self._tool_buttons: dict[str, QToolButton] = {}
        for tool_id, label, icon_name, tip in (
            ("tap", "Chạm", "target", "Click màn hình để thêm nút Chạm / Rapid / AFK"),
            ("swipe", "Vuốt", "swipe", "Kéo chuột trên màn hình để tạo thao tác Vuốt 1 phím"),
            ("aim", "MOBA", "aim", "Click để đặt kỹ năng Định hướng theo con trỏ chuột"),
            ("macro", "Macro", "macro", "Click để tạo chuỗi Combo đa điểm 1 phím"),
        ):
            btn = QToolButton()
            btn.setText(f" {label}")
            btn.setIcon(svg_icon(icon_name, "#cbd5e1", "#ffffff", size=13))
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.setCheckable(True)
            btn.setChecked(tool_id == "tap")
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, t=tool_id: self._select_tool(t))
            row1.addWidget(btn)
            self._tool_buttons[tool_id] = btn

        self._btn_dpad = QToolButton()
        self._btn_dpad.setText("WASD")
        self._btn_dpad.setCheckable(True)
        self._btn_dpad.setToolTip("Bật / Tắt cụm di chuyển 8 hướng WASD")
        self._btn_dpad.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_dpad.clicked.connect(self._toggle_dpad)
        row1.addWidget(self._btn_dpad)

        self._btn_freelook = QToolButton()
        self._btn_freelook.setText(" FPS")
        self._btn_freelook.setIcon(svg_icon("mouse_look", "#cbd5e1", "#ffffff", size=13))
        self._btn_freelook.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._btn_freelook.setCheckable(True)
        self._btn_freelook.setToolTip("Bật / Tắt khóa chuột xoay camera 3D (FPS Free-Look + Chuột trái bắn)")
        self._btn_freelook.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_freelook.clicked.connect(self._toggle_free_look)
        row1.addWidget(self._btn_freelook)

        row1.addStretch(1)

        btn_reset = QPushButton("Mặc định")
        btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset.clicked.connect(self._reset_default)
        row1.addWidget(btn_reset)

        btn_cancel = QPushButton("Hủy (Esc)")
        btn_cancel.setObjectName("CancelBtn")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self._cancel_editing)
        row1.addWidget(btn_cancel)

        btn_save = QPushButton("Lưu")
        btn_save.setObjectName("SaveBtn")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.clicked.connect(self._save_and_close)
        row1.addWidget(btn_save)
        vbox.addLayout(row1)

        # Row 2: Live HUD opacity slider + Duplicate-key warning + short tip
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        lbl_op = QLabel("Độ mờ HUD:")
        lbl_op.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent; border: none;")
        row2.addWidget(lbl_op)

        self._sld_opacity = QSlider(Qt.Orientation.Horizontal)
        self._sld_opacity.setRange(10, 100)
        self._sld_opacity.setValue(int(round(self.hint_opacity * 100)))
        self._sld_opacity.setFixedWidth(100)
        self._sld_opacity.valueChanged.connect(self._on_opacity_slider_changed)
        row2.addWidget(self._sld_opacity)

        self._lbl_op_val = QLabel(f"{self._sld_opacity.value()}%")
        self._lbl_op_val.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 700; background: transparent;")
        self._lbl_op_val.setMinimumWidth(32)
        row2.addWidget(self._lbl_op_val)

        self._lbl_dup_warn = QLabel("")
        self._lbl_dup_warn.setStyleSheet(
            "color: #fbbf24; background: rgba(245, 158, 11, 35); border: 1px solid #f59e0b; "
            "border-radius: 5px; padding: 1px 7px; font-size: 11px; font-weight: 700;"
        )
        self._lbl_dup_warn.hide()
        row2.addWidget(self._lbl_dup_warn)

        row2.addStretch(1)

        self._lbl_help = QLabel("Chuột trái chọn/kéo • Nhấn phím để gán • Chuột phải tùy chỉnh/xóa")
        self._lbl_help.setStyleSheet("color: #64748b; font-size: 11px; background: transparent; border: none;")
        row2.addWidget(self._lbl_help)
        vbox.addLayout(row2)

        self._editor_bar.hide()

    def _select_tool(self, tool_id: str) -> None:
        self._create_tool = tool_id
        for tid, btn in self._tool_buttons.items():
            btn.setChecked(tid == tool_id)
        tips = {
            "tap": "Click khoảng trống để thêm nút Chạm • Kéo để di chuyển • Chuột phải đổi Rapid/AFK",
            "swipe": "Nhấn giữ và kéo từ điểm đầu đến điểm cuối để tạo nút Vuốt (Swipe)",
            "aim": "Click khoảng trống để đặt nút MOBA Định hướng • Kéo chấm tròn xanh để chỉnh bán kính",
            "macro": "Click khoảng trống để tạo Combo Macro • Chuột phải vào nút để chỉnh các bước & độ trễ",
        }
        self._lbl_help.setText(tips.get(tool_id, ""))

    def _on_opacity_slider_changed(self, value: int) -> None:
        self.hint_opacity = round(value / 100.0, 2)
        self._lbl_op_val.setText(f"{value}%")
        self.opacityChanged.emit(self.hint_opacity)
        self.update()

    def _refresh_editor_indicators(self) -> None:
        self._btn_dpad.setChecked(bool(self.profile.dpad and self.profile.dpad.enabled))
        self._btn_freelook.setChecked(bool(self.profile.free_look and self.profile.free_look.enabled))
        self._sld_opacity.blockSignals(True)
        self._sld_opacity.setValue(int(round(self.hint_opacity * 100)))
        self._lbl_op_val.setText(f"{self._sld_opacity.value()}%")
        self._sld_opacity.blockSignals(False)

        dups = sorted(self.profile.find_duplicate_keys())
        if dups:
            self._lbl_dup_warn.setText(f"⚠ Trùng phím: {', '.join(dups)}")
            self._lbl_dup_warn.show()
        else:
            self._lbl_dup_warn.hide()

    def set_profile(self, profile: KeymapProfile) -> None:
        self.profile = profile
        self._selected_target = None
        self._refresh_editor_indicators()
        self.update()

    def set_active_toggles(self, active_ids: Set[str]) -> None:
        self.active_toggle_ids = set(active_ids)
        self.update()

    def set_pressed_keys(self, keys: Set[str]) -> None:
        upper = {k.upper() for k in keys}
        if upper != self.pressed_keys:
            self.pressed_keys = upper
            if self.isVisible() and not self.edit_mode:
                self.update()

    def set_free_look_active(self, active: bool) -> None:
        if active != self.free_look_active:
            self.free_look_active = active
            self.update()

    def set_perf_text(self, text: str) -> None:
        if text != self.perf_text:
            self.perf_text = text
            self.update()

    def set_owner_hwnd(self, owner_hwnd: int) -> None:
        self._owner_hwnd = int(owner_hwnd or 0)
        set_window_owner(int(self.winId()), self._owner_hwnd)

    def sync_to_viewport(self, global_top_left: QPoint, width: int, height: int, visible: bool) -> None:
        """Keep overlay locked to exact screen rect of the embedded emulator viewport (dirty-checked)."""
        need_visible = (
            self.edit_mode
            or self.show_hints
            or self.free_look_active
            or bool(self.active_toggle_ids)
            or bool(self.perf_text)
        )
        if not visible or width < 40 or height < 40 or not need_visible:
            if self.isVisible():
                self.hide()
            self._last_sync_rect = None
            return

        target_rect = (global_top_left.x(), global_top_left.y(), width, height)
        rect_changed = target_rect != self._last_sync_rect
        if rect_changed:
            self._last_sync_rect = target_rect
            self.setGeometry(*target_rect)
            self._layout_editor_bar(width)

        if not self.isVisible():
            self.show()
        self._apply_win32_mode()

    def _layout_editor_bar(self, width: int) -> None:
        if not self.edit_mode:
            return
        narrow = width < 640
        self._lbl_help.setVisible(not narrow)
        bar_w = max(300, min(width - 16, 860))
        bar_h = 72
        self._editor_bar.setGeometry((width - bar_w) // 2, 8, bar_w, bar_h)

    def set_edit_mode(self, enabled: bool) -> None:
        self.edit_mode = enabled
        self._selected_target = None
        self._dragging_kind = None
        self._dragging_id = None
        self._dragging_subidx = -1

        if enabled:
            self._backup_profile = self.profile.clone()
            self._refresh_editor_indicators()
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, False)
            self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, False)
            self._layout_editor_bar(max(320, self.width()))
            self._editor_bar.show()
            self.show()
            self.activateWindow()
            self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        else:
            self._editor_bar.hide()
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, True)
            self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
            if self.show_hints or self.free_look_active:
                self.show()
            else:
                self.hide()

        self._apply_win32_mode()
        self.update()

    def _apply_win32_mode(self) -> None:
        hwnd = int(self.winId())
        set_overlay_click_through(hwnd, click_through=not self.edit_mode, owner_hwnd=self._owner_hwnd)

    # ------------------------------------------------------------------
    # Editor Toolbar Actions
    # ------------------------------------------------------------------

    def _toggle_dpad(self) -> None:
        if self.profile.dpad is None:
            self.profile.dpad = DpadMapping(enabled=True)
        else:
            self.profile.dpad.enabled = not self.profile.dpad.enabled
        self._refresh_editor_indicators()
        self.update()

    def _toggle_free_look(self) -> None:
        if self.profile.free_look is None:
            self.profile.free_look = FreeLookMapping(enabled=True)
        else:
            self.profile.free_look.enabled = not self.profile.free_look.enabled
        self._refresh_editor_indicators()
        self.update()

    def _reset_default(self) -> None:
        default = KeymapProfile.create_default(orientation=self.profile.orientation)
        default.name = self.profile.name
        default.display_name = self.profile.display_name
        self.profile = default
        self._selected_target = None
        self._refresh_editor_indicators()
        self.update()

    def _cancel_editing(self) -> None:
        """Discard unsaved edits and restore backup profile."""
        if self._backup_profile is not None:
            self.profile = self._backup_profile
            self._backup_profile = None
        self.set_edit_mode(False)
        self.editFinished.emit()

    def _save_and_close(self) -> None:
        self._backup_profile = None
        self.profile.save()
        if self._on_save_requested:
            self._on_save_requested(self.profile)
        self.set_edit_mode(False)
        self.profileChanged.emit()
        self.editFinished.emit()

    # ------------------------------------------------------------------
    # Painting HUD & Pro Editor Canvas
    # ------------------------------------------------------------------

    def paintEvent(self, _event) -> None:
        w = max(1, self.width())
        h = max(1, self.height())

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if self.edit_mode:
            painter.fillRect(self.rect(), QColor(7, 11, 20, 125))
            grid_pen = QPen(QColor(56, 189, 248, 28), 1, Qt.PenStyle.DotLine)
            painter.setPen(grid_pen)
            for gx in range(1, 4):
                painter.drawLine(int(w * gx / 4), 0, int(w * gx / 4), h)
            for gy in range(1, 4):
                painter.drawLine(0, int(h * gy / 4), w, int(h * gy / 4))

        # Free-Look Active Banner & Perf Telemetry HUD during gameplay
        if not self.edit_mode and self.perf_text:
            fm_w = max(140, len(self.perf_text) * 6 + 24)
            perf_rect = QRectF(12, 12, fm_w, 26)
            painter.setBrush(QColor(9, 13, 22, 210))
            painter.setPen(QPen(QColor(56, 189, 248, 130), 1.2))
            painter.drawRoundedRect(perf_rect, 8, 8)
            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            painter.setPen(QColor("#38bdf8"))
            painter.drawText(perf_rect, Qt.AlignmentFlag.AlignCenter, self.perf_text)

        if not self.edit_mode and self.free_look_active:
            banner = QRectF(w / 2 - 155, 12, 310, 28)
            painter.setBrush(QColor(15, 23, 42, 220))
            painter.setPen(QPen(QColor("#38bdf8"), 1.5))
            painter.drawRoundedRect(banner, 14, 14)
            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
            painter.setPen(QColor("#38bdf8"))
            tk = self.profile.free_look.toggle_key or "ALT"
            painter.drawText(banner, Qt.AlignmentFlag.AlignCenter, f"FPS Mouse Look ON — Nhấn {tk} để thả chuột")

        if not self.edit_mode and not self.show_hints and not self.active_toggle_ids:
            painter.end()
            return

        alpha_scale = 1.0 if self.edit_mode else self.hint_opacity
        dup_keys = self.profile.find_duplicate_keys() if self.edit_mode else set()

        # 1. Draw D-Pad (WASD)
        dpad = self.profile.dpad
        if dpad and dpad.enabled and (self.edit_mode or self.show_hints):
            cx, cy, rad = dpad.nx * w, dpad.ny * h, dpad.radius * h
            painter.setBrush(QColor(15, 23, 42, int(165 * alpha_scale)))
            painter.setPen(QPen(QColor(56, 189, 248, int(215 * alpha_scale)), 2))
            painter.drawEllipse(QPointF(cx, cy), rad, rad)
            painter.setBrush(QColor(56, 189, 248, int(180 * alpha_scale)))
            painter.drawEllipse(QPointF(cx, cy), 5, 5)

            for dir_id, k_txt, ox, oy in (
                ("up", dpad.key_up, 0.0, -0.68),
                ("down", dpad.key_down, 0.0, 0.68),
                ("left", dpad.key_left, -0.68, 0.0),
                ("right", dpad.key_right, 0.68, 0.0),
            ):
                k_up = (k_txt or "").upper()
                self._draw_key_pill(
                    painter,
                    cx + ox * rad,
                    cy + oy * rad,
                    k_txt or "?",
                    sublabel="",
                    alpha_scale=alpha_scale,
                    is_selected=(self._selected_target == ("dpad", dir_id)),
                    is_active_afk=False,
                    is_pressed=(not self.edit_mode and k_up in self.pressed_keys),
                    is_duplicate=(k_up in dup_keys),
                    radius=15,
                )

            if self.edit_mode:
                hx, hy = cx + rad * 0.7071, cy + rad * 0.7071
                painter.setBrush(QColor("#38bdf8"))
                painter.setPen(QPen(QColor("#ffffff"), 1.5))
                painter.drawEllipse(QPointF(hx, hy), 6, 6)

        # 2. Draw Tap Spots
        for tap in self.profile.taps:
            is_afk = tap.id in self.active_toggle_ids
            if not self.edit_mode and not self.show_hints and not is_afk:
                continue
            tx, ty = tap.nx * w, tap.ny * h
            k_up = (tap.key or "").upper()
            badge_sub = ""
            if self.edit_mode:
                if tap.mode == "rapid":
                    badge_sub = f"⚡{tap.cps}/s"
                elif tap.mode == "toggle_rapid":
                    badge_sub = f"∞AFK {tap.cps}/s"
                else:
                    badge_sub = tap.label
            elif is_afk:
                badge_sub = "AFK ON"

            self._draw_key_pill(
                painter,
                tx,
                ty,
                tap.key or "?",
                sublabel=badge_sub,
                alpha_scale=1.0 if is_afk else alpha_scale,
                is_selected=(self._selected_target == ("tap", tap.id)),
                is_active_afk=is_afk,
                is_pressed=(not self.edit_mode and k_up in self.pressed_keys),
                is_duplicate=(k_up in dup_keys),
                radius=19 if self.edit_mode else 15,
            )

        # 3. Draw Swipe Arrows
        if self.edit_mode or self.show_hints:
            for sw in self.profile.swipes:
                p1 = QPointF(sw.x1 * w, sw.y1 * h)
                p2 = QPointF(sw.x2 * w, sw.y2 * h)
                k_up = (sw.key or "").upper()
                is_sel = self._selected_target == ("swipe", sw.id)
                line_col = QColor("#f59e0b") if is_sel else QColor(168, 85, 247, int(230 * alpha_scale))
                painter.setPen(QPen(line_col, 2.5, Qt.PenStyle.SolidLine))
                painter.drawLine(p1, p2)
                self._draw_arrowhead(painter, p1, p2, line_col)

                self._draw_key_pill(
                    painter,
                    p1.x(),
                    p1.y(),
                    sw.key or "?",
                    sublabel=f"Vuốt {sw.duration_ms}ms" if self.edit_mode else "",
                    alpha_scale=alpha_scale,
                    is_selected=is_sel,
                    is_active_afk=False,
                    is_pressed=(not self.edit_mode and k_up in self.pressed_keys),
                    is_duplicate=(k_up in dup_keys),
                    accent="#a855f7",
                    radius=16,
                )
                if self.edit_mode:
                    painter.setBrush(QColor("#c084fc"))
                    painter.setPen(QPen(QColor("#ffffff"), 1.5))
                    painter.drawEllipse(p2, 6, 6)

        # 4. Draw MOBA Skill Aim Controls
        if self.edit_mode or self.show_hints:
            for aim in self.profile.aims:
                ax, ay, arad = aim.nx * w, aim.ny * h, aim.radius * h
                k_up = (aim.key or "").upper()
                is_sel = self._selected_target == ("aim", aim.id)
                ring_col = QColor(16, 185, 129, int(215 * alpha_scale))
                painter.setBrush(QColor(16, 185, 129, int(35 * alpha_scale)))
                painter.setPen(QPen(ring_col, 1.8, Qt.PenStyle.DashLine))
                painter.drawEllipse(QPointF(ax, ay), arad, arad)

                self._draw_key_pill(
                    painter,
                    ax,
                    ay,
                    aim.key or "?",
                    sublabel="MOBA Aim" if self.edit_mode else "",
                    alpha_scale=alpha_scale,
                    is_selected=is_sel,
                    is_active_afk=False,
                    is_pressed=(not self.edit_mode and k_up in self.pressed_keys),
                    is_duplicate=(k_up in dup_keys),
                    accent="#10b981",
                    radius=17,
                )
                if self.edit_mode:
                    hx, hy = ax + arad * 0.7071, ay + arad * 0.7071
                    painter.setBrush(QColor("#34d399"))
                    painter.setPen(QPen(QColor("#ffffff"), 1.5))
                    painter.drawEllipse(QPointF(hx, hy), 6, 6)

        # 5. Draw Macro Combos
        if self.edit_mode or self.show_hints:
            for mac in self.profile.macros:
                mx, my = mac.nx * w, mac.ny * h
                k_up = (mac.key or "").upper()
                is_sel = self._selected_target == ("macro", mac.id)

                if self.edit_mode and mac.steps:
                    prev_pt = QPointF(mx, my)
                    chain_col = QColor(244, 114, 182, 200)
                    painter.setPen(QPen(chain_col, 1.8, Qt.PenStyle.DashLine))
                    for idx, st in enumerate(mac.steps, start=1):
                        pt = QPointF(st.nx * w, st.ny * h)
                        painter.drawLine(prev_pt, pt)
                        painter.setBrush(QColor("#db2777"))
                        painter.setPen(QPen(QColor("#ffffff"), 1.5))
                        painter.drawEllipse(pt, 10, 10)
                        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
                        painter.setPen(QColor("#ffffff"))
                        painter.drawText(QRectF(pt.x() - 10, pt.y() - 10, 20, 20), Qt.AlignmentFlag.AlignCenter, str(idx))
                        painter.setPen(QPen(chain_col, 1.8, Qt.PenStyle.DashLine))
                        prev_pt = pt

                self._draw_key_pill(
                    painter,
                    mx,
                    my,
                    mac.key or "?",
                    sublabel=f"Macro ({len(mac.steps)})" if self.edit_mode else "",
                    alpha_scale=alpha_scale,
                    is_selected=is_sel,
                    is_active_afk=False,
                    is_pressed=(not self.edit_mode and k_up in self.pressed_keys),
                    is_duplicate=(k_up in dup_keys),
                    accent="#ec4899",
                    radius=17,
                )

        # 6. Draw FPS Free-Look Camera & Fire Anchor
        fl = self.profile.free_look
        if fl and fl.enabled and (self.edit_mode or self.show_hints):
            fx, fy = fl.anchor_nx * w, fl.anchor_ny * h
            is_sel = self._selected_target == ("free_look", "toggle")
            k_up = (fl.toggle_key or "").upper()
            painter.setBrush(QColor(15, 23, 42, int(170 * alpha_scale)))
            painter.setPen(QPen(QColor(251, 146, 60, int(230 * alpha_scale)), 2))
            painter.drawEllipse(QPointF(fx, fy), 24, 24)
            painter.drawLine(QPointF(fx - 30, fy), QPointF(fx - 14, fy))
            painter.drawLine(QPointF(fx + 14, fy), QPointF(fx + 30, fy))
            painter.drawLine(QPointF(fx, fy - 30), QPointF(fx, fy - 14))
            painter.drawLine(QPointF(fx, fy + 14), QPointF(fx, fy + 30))

            self._draw_key_pill(
                painter,
                fx,
                fy,
                fl.toggle_key or "ALT",
                sublabel=f"FPS Look (x{fl.sensitivity:.1f})" if self.edit_mode else "",
                alpha_scale=alpha_scale,
                is_selected=is_sel,
                is_active_afk=self.free_look_active,
                is_pressed=False,
                is_duplicate=(k_up in dup_keys),
                accent="#fb923c",
                radius=15,
            )
            if fl.fire_enabled:
                bx, by = fl.fire_nx * w, fl.fire_ny * h
                self._draw_key_pill(
                    painter,
                    bx,
                    by,
                    "LMB",
                    sublabel="Bắn (FPS)" if self.edit_mode else "",
                    alpha_scale=alpha_scale,
                    is_selected=False,
                    is_active_afk=False,
                    is_pressed=False,
                    is_duplicate=False,
                    accent="#f97316",
                    radius=15,
                )

        painter.end()

    @staticmethod
    def _draw_arrowhead(painter: QPainter, p1: QPointF, p2: QPointF, color: QColor) -> None:
        angle = math.atan2(p2.y() - p1.y(), p2.x() - p1.x())
        size = 10.0
        a1 = QPointF(p2.x() - size * math.cos(angle - 0.5), p2.y() - size * math.sin(angle - 0.5))
        a2 = QPointF(p2.x() - size * math.cos(angle + 0.5), p2.y() - size * math.sin(angle + 0.5))
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygonF([p2, a1, a2]))

    def _draw_key_pill(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        key_text: str,
        sublabel: str,
        alpha_scale: float,
        is_selected: bool,
        is_active_afk: bool,
        is_pressed: bool = False,
        is_duplicate: bool = False,
        accent: str = "#38bdf8",
        radius: int = 18,
    ) -> None:
        acc_col = QColor(accent)
        if is_selected:
            bg = QColor(245, 158, 11, 240)
            border = QColor(254, 243, 199, 255)
            fg = QColor(15, 23, 42, 255)
        elif is_pressed:
            bg = QColor(14, 165, 233, 235)
            border = QColor(186, 230, 253, 255)
            fg = QColor(255, 255, 255, 255)
        elif is_active_afk:
            bg = QColor(5, 150, 105, 230)
            border = QColor(52, 211, 153, 255)
            fg = QColor(255, 255, 255, 255)
        elif is_duplicate:
            bg = QColor(127, 29, 29, 230)
            border = QColor(251, 191, 36, 255)
            fg = QColor(254, 243, 199, 255)
        else:
            bg = QColor(15, 23, 42, int(215 * alpha_scale))
            border = QColor(acc_col.red(), acc_col.green(), acc_col.blue(), int(230 * alpha_scale))
            fg = QColor(248, 250, 252, int(245 * alpha_scale))

        w_box = max(radius * 2, min(86, len(key_text) * 9 + 18))
        h_box = radius * 2
        rect = QRectF(cx - w_box / 2, cy - h_box / 2, w_box, h_box)

        if is_pressed:
            glow = QRectF(rect.x() - 4, rect.y() - 4, rect.width() + 8, rect.height() + 8)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(56, 189, 248, 170), 3.0))
            painter.drawRoundedRect(glow, radius + 4, radius + 4)

        painter.setBrush(bg)
        painter.setPen(QPen(border, 2.2 if (is_selected or is_active_afk or is_duplicate) else 1.5))
        painter.drawRoundedRect(rect, radius, radius)

        font = QFont("Segoe UI", 9 if len(key_text) > 3 else 10, QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(fg)
        disp_text = "Phím..." if (is_selected and not key_text) else key_text
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, disp_text)

        if sublabel:
            sub_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
            painter.setFont(sub_font)
            sub_rect = QRectF(cx - 60, cy + h_box / 2 + 2, 120, 16)
            painter.setPen(QColor(226, 232, 240, int(235 * alpha_scale)))
            painter.drawText(sub_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, sublabel)

    # ------------------------------------------------------------------
    # Mouse & Keyboard Interaction (Edit Mode Only)
    # ------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.edit_mode:
            return
        pos = event.position()
        if self._editor_bar.isVisible() and self._editor_bar.geometry().contains(pos.toPoint()):
            super().mousePressEvent(event)
            return

        w = max(1, self.width())
        h = max(1, self.height())
        px, py = pos.x(), pos.y()

        # Right-click context menus
        if event.button() == Qt.MouseButton.RightButton:
            if (hit := self._hit_test_tap(px, py, w, h)) is not None:
                self._show_tap_context_menu(hit, event.globalPosition().toPoint())
                return
            if (sw := self._hit_test_swipe(px, py, w, h)) is not None:
                self._show_swipe_context_menu(sw, event.globalPosition().toPoint())
                return
            if (aim := self._hit_test_aim(px, py, w, h)) is not None:
                self._show_aim_context_menu(aim, event.globalPosition().toPoint())
                return
            if (mac := self._hit_test_macro(px, py, w, h)) is not None:
                self._show_macro_context_menu(mac, event.globalPosition().toPoint())
                return
            if self._hit_test_free_look(px, py, w, h):
                self._show_free_look_menu(event.globalPosition().toPoint())
                return
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        # 1. Hit-test existing controls first (Macro steps -> Macro -> Aim -> Swipe -> Tap -> FPS Look -> D-Pad)
        for mac in reversed(self.profile.macros):
            for s_idx, st in enumerate(mac.steps):
                if math.hypot(px - st.nx * w, py - st.ny * h) <= 13:
                    self._dragging_kind = "macro_step"
                    self._dragging_id = mac.id
                    self._dragging_subidx = s_idx
                    self._selected_target = ("macro", mac.id)
                    self.setFocus()
                    self.update()
                    return
            if math.hypot(px - mac.nx * w, py - mac.ny * h) <= 22:
                self._dragging_kind = "macro"
                self._dragging_id = mac.id
                self._selected_target = ("macro", mac.id)
                self.setFocus()
                self.update()
                return

        for aim in reversed(self.profile.aims):
            ax, ay, arad = aim.nx * w, aim.ny * h, aim.radius * h
            hx, hy = ax + arad * 0.7071, ay + arad * 0.7071
            if math.hypot(px - hx, py - hy) <= 14:
                self._dragging_kind = "aim_radius"
                self._dragging_id = aim.id
                self.update()
                return
            if math.hypot(px - ax, py - ay) <= 22:
                self._dragging_kind = "aim"
                self._dragging_id = aim.id
                self._selected_target = ("aim", aim.id)
                self.setFocus()
                self.update()
                return

        for sw in reversed(self.profile.swipes):
            if math.hypot(px - sw.x2 * w, py - sw.y2 * h) <= 14:
                self._dragging_kind = "swipe_end"
                self._dragging_id = sw.id
                self._selected_target = ("swipe", sw.id)
                self.update()
                return
            if math.hypot(px - sw.x1 * w, py - sw.y1 * h) <= 22:
                self._dragging_kind = "swipe_start"
                self._dragging_id = sw.id
                self._selected_target = ("swipe", sw.id)
                self.setFocus()
                self.update()
                return

        if (hit_tap := self._hit_test_tap(px, py, w, h)) is not None:
            self._selected_target = ("tap", hit_tap.id)
            self._dragging_kind = "tap"
            self._dragging_id = hit_tap.id
            self.setFocus()
            self.update()
            return

        fl = self.profile.free_look
        if fl and fl.enabled:
            if fl.fire_enabled and math.hypot(px - fl.fire_nx * w, py - fl.fire_ny * h) <= 20:
                self._dragging_kind = "fps_fire"
                self.update()
                return
            if math.hypot(px - fl.anchor_nx * w, py - fl.anchor_ny * h) <= 26:
                self._selected_target = ("free_look", "toggle")
                self._dragging_kind = "fps_anchor"
                self.setFocus()
                self.update()
                return

        dpad = self.profile.dpad
        if dpad and dpad.enabled:
            cx, cy, rad = dpad.nx * w, dpad.ny * h, dpad.radius * h
            hx, hy = cx + rad * 0.7071, cy + rad * 0.7071
            if math.hypot(px - hx, py - hy) <= 14:
                self._dragging_kind = "dpad_radius"
                self.update()
                return
            for dir_id, ox, oy in (("up", 0, -0.68), ("down", 0, 0.68), ("left", -0.68, 0), ("right", 0.68, 0)):
                if math.hypot(px - (cx + ox * rad), py - (cy + oy * rad)) <= 18:
                    self._selected_target = ("dpad", dir_id)
                    self._dragging_kind = "dpad"
                    self.setFocus()
                    self.update()
                    return
            if math.hypot(px - cx, py - cy) <= rad:
                self._selected_target = None
                self._dragging_kind = "dpad"
                self.update()
                return

        # 2. Empty canvas click -> create new control based on active tool!
        nx = max(0.03, min(0.97, px / w))
        ny = max(0.06, min(0.96, py / h))

        if self._create_tool == "swipe":
            new_sw = SwipeMapping(
                label="Vuốt",
                x1=nx,
                y1=ny,
                x2=min(0.96, nx + 0.12),
                y2=max(0.06, ny - 0.12),
                key="",
            )
            self.profile.swipes.append(new_sw)
            self._selected_target = ("swipe", new_sw.id)
            self._dragging_kind = "swipe_end"
            self._dragging_id = new_sw.id
        elif self._create_tool == "aim":
            new_aim = AimSkillMapping(label="MOBA Aim", nx=nx, ny=ny, radius=0.13, key="")
            self.profile.aims.append(new_aim)
            self._selected_target = ("aim", new_aim.id)
            self._dragging_kind = "aim"
            self._dragging_id = new_aim.id
        elif self._create_tool == "macro":
            new_mac = MacroMapping(
                label="Combo",
                nx=nx,
                ny=ny,
                key="",
                steps=[
                    MacroStep(nx=min(0.95, nx + 0.06), ny=max(0.08, ny - 0.06), delay_ms=80, hold_ms=35),
                    MacroStep(nx=min(0.95, nx + 0.13), ny=max(0.08, ny - 0.10), delay_ms=100, hold_ms=35),
                ],
            )
            self.profile.macros.append(new_mac)
            self._selected_target = ("macro", new_mac.id)
            self._dragging_kind = "macro"
            self._dragging_id = new_mac.id
        else:
            new_tap = TapMapping(label="Nút mới", nx=nx, ny=ny, key="")
            self.profile.taps.append(new_tap)
            self._selected_target = ("tap", new_tap.id)
            self._dragging_kind = "tap"
            self._dragging_id = new_tap.id

        self.setFocus()
        self._refresh_editor_indicators()
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.edit_mode or not self._dragging_kind:
            return
        w = max(1, self.width())
        h = max(1, self.height())
        px, py = event.position().x(), event.position().y()
        nx = max(0.02, min(0.98, px / w))
        ny = max(0.03, min(0.97, py / h))

        kind = self._dragging_kind
        if kind == "tap" and self._dragging_id:
            for tap in self.profile.taps:
                if tap.id == self._dragging_id:
                    tap.nx, tap.ny = nx, ny
                    break
        elif kind == "dpad" and self.profile.dpad:
            self.profile.dpad.nx = max(0.08, min(0.92, nx))
            self.profile.dpad.ny = max(0.12, min(0.88, ny))
        elif kind == "dpad_radius" and self.profile.dpad:
            dist = math.hypot(px - self.profile.dpad.nx * w, py - self.profile.dpad.ny * h)
            self.profile.dpad.radius = max(0.06, min(0.28, dist / h))
        elif kind == "swipe_start" and self._dragging_id:
            for sw in self.profile.swipes:
                if sw.id == self._dragging_id:
                    sw.x1, sw.y1 = nx, ny
                    break
        elif kind == "swipe_end" and self._dragging_id:
            for sw in self.profile.swipes:
                if sw.id == self._dragging_id:
                    sw.x2, sw.y2 = nx, ny
                    break
        elif kind == "aim" and self._dragging_id:
            for aim in self.profile.aims:
                if aim.id == self._dragging_id:
                    aim.nx, aim.ny = nx, ny
                    break
        elif kind == "aim_radius" and self._dragging_id:
            for aim in self.profile.aims:
                if aim.id == self._dragging_id:
                    dist = math.hypot(px - aim.nx * w, py - aim.ny * h)
                    aim.radius = max(0.06, min(0.30, dist / h))
                    break
        elif kind == "macro" and self._dragging_id:
            for mac in self.profile.macros:
                if mac.id == self._dragging_id:
                    mac.nx, mac.ny = nx, ny
                    break
        elif kind == "macro_step" and self._dragging_id:
            for mac in self.profile.macros:
                if mac.id == self._dragging_id and 0 <= self._dragging_subidx < len(mac.steps):
                    mac.steps[self._dragging_subidx].nx = nx
                    mac.steps[self._dragging_subidx].ny = ny
                    break
        elif kind == "fps_anchor" and self.profile.free_look:
            self.profile.free_look.anchor_nx, self.profile.free_look.anchor_ny = nx, ny
        elif kind == "fps_fire" and self.profile.free_look:
            self.profile.free_look.fire_nx, self.profile.free_look.fire_ny = nx, ny

        self.update()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._dragging_kind = None
        self._dragging_id = None
        self._dragging_subidx = -1

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self.edit_mode:
            return
        if event.key() == Qt.Key.Key_Escape:
            self._cancel_editing()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self._selected_target:
            kind, tid = self._selected_target
            if kind == "tap":
                self.profile.taps = [t for t in self.profile.taps if t.id != tid]
            elif kind == "swipe":
                self.profile.swipes = [s for s in self.profile.swipes if s.id != tid]
            elif kind == "aim":
                self.profile.aims = [a for a in self.profile.aims if a.id != tid]
            elif kind == "macro":
                self.profile.macros = [m for m in self.profile.macros if m.id != tid]
            else:
                return
            self._selected_target = None
            self._refresh_editor_indicators()
            self.update()
            return

        if not self._selected_target:
            return

        vk = normalize_vk(int(event.nativeVirtualKey()))
        if vk <= 0:
            return
        key_name = vk_to_name(vk)

        kind, target_id = self._selected_target
        if kind == "tap":
            for tap in self.profile.taps:
                if tap.id == target_id:
                    tap.key = key_name
                    break
        elif kind == "dpad" and self.profile.dpad:
            setattr(self.profile.dpad, f"key_{target_id}", key_name)
        elif kind == "swipe":
            for sw in self.profile.swipes:
                if sw.id == target_id:
                    sw.key = key_name
                    break
        elif kind == "aim":
            for aim in self.profile.aims:
                if aim.id == target_id:
                    aim.key = key_name
                    break
        elif kind == "macro":
            for mac in self.profile.macros:
                if mac.id == target_id:
                    mac.key = key_name
                    break
        elif kind == "free_look" and self.profile.free_look:
            self.profile.free_look.toggle_key = key_name

        self._selected_target = None
        self._refresh_editor_indicators()
        self.update()

    # ------------------------------------------------------------------
    # Hit Tests & Context Menus
    # ------------------------------------------------------------------

    def _hit_test_tap(self, px: float, py: float, w: int, h: int) -> Optional[TapMapping]:
        for tap in reversed(self.profile.taps):
            if math.hypot(px - tap.nx * w, py - tap.ny * h) <= 24:
                return tap
        return None

    def _hit_test_swipe(self, px: float, py: float, w: int, h: int) -> Optional[SwipeMapping]:
        for sw in reversed(self.profile.swipes):
            if math.hypot(px - sw.x1 * w, py - sw.y1 * h) <= 24 or math.hypot(px - sw.x2 * w, py - sw.y2 * h) <= 16:
                return sw
        return None

    def _hit_test_aim(self, px: float, py: float, w: int, h: int) -> Optional[AimSkillMapping]:
        for aim in reversed(self.profile.aims):
            if math.hypot(px - aim.nx * w, py - aim.ny * h) <= 24:
                return aim
        return None

    def _hit_test_macro(self, px: float, py: float, w: int, h: int) -> Optional[MacroMapping]:
        for mac in reversed(self.profile.macros):
            if math.hypot(px - mac.nx * w, py - mac.ny * h) <= 24:
                return mac
        return None

    def _hit_test_free_look(self, px: float, py: float, w: int, h: int) -> bool:
        fl = self.profile.free_look
        return bool(fl and fl.enabled and math.hypot(px - fl.anchor_nx * w, py - fl.anchor_ny * h) <= 28)

    def _make_context_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #38bdf8; padding: 4px; }"
            "QMenu::item { padding: 6px 16px; border-radius: 4px; }"
            "QMenu::item:selected { background-color: #0284c7; }"
        )
        return menu

    def _show_tap_context_menu(self, tap: TapMapping, global_pos: QPoint) -> None:
        menu = self._make_context_menu()
        act_normal = menu.addAction(f"{'✓ ' if tap.mode == 'tap' else ''}Chạm / Giữ chuẩn (Tap & Hold)")
        act_rapid = menu.addAction(f"{'✓ ' if tap.mode == 'rapid' else ''}Click liên thanh khi giữ (Rapid)")
        act_afk = menu.addAction(f"{'✓ ' if tap.mode == 'toggle_rapid' else ''}Treo máy Auto-Click (AFK Toggle)")
        menu.addSeparator()
        act_cps = menu.addAction(f"Tốc độ Auto-Click ({tap.cps} lần/giây)...")
        act_rename = menu.addAction("Đổi tên nhãn...")
        menu.addSeparator()
        act_delete = menu.addAction("Xóa nút này")

        chosen = menu.exec(global_pos)
        if chosen == act_normal:
            tap.mode = "tap"
        elif chosen == act_rapid:
            tap.mode = "rapid"
        elif chosen == act_afk:
            tap.mode = "toggle_rapid"
        elif chosen == act_cps:
            val, ok = QInputDialog.getInt(self, "Tốc độ Auto-Click", "Số lần chạm/giây (1 - 25):", tap.cps, 1, 25)
            if ok:
                tap.cps = val
        elif chosen == act_rename:
            txt, ok = QInputDialog.getText(self, "Đổi nhãn nút", "Tên hiển thị:", text=tap.label)
            if ok:
                tap.label = txt.strip()
        elif chosen == act_delete:
            self.profile.taps = [t for t in self.profile.taps if t.id != tap.id]
            if self._selected_target == ("tap", tap.id):
                self._selected_target = None
        self._refresh_editor_indicators()
        self.update()

    def _show_swipe_context_menu(self, sw: SwipeMapping, global_pos: QPoint) -> None:
        menu = self._make_context_menu()
        act_dur = menu.addAction(f"Thời gian vuốt ({sw.duration_ms} ms)...")
        act_del = menu.addAction("Xóa thao tác Vuốt")
        chosen = menu.exec(global_pos)
        if chosen == act_dur:
            val, ok = QInputDialog.getInt(self, "Thời gian vuốt", "Thời gian (40 - 1000 ms):", sw.duration_ms, 40, 1000)
            if ok:
                sw.duration_ms = val
        elif chosen == act_del:
            self.profile.swipes = [s for s in self.profile.swipes if s.id != sw.id]
        self._refresh_editor_indicators()
        self.update()

    def _show_aim_context_menu(self, aim: AimSkillMapping, global_pos: QPoint) -> None:
        menu = self._make_context_menu()
        act_del = menu.addAction("Xóa nút MOBA Aim")
        if menu.exec(global_pos) == act_del:
            self.profile.aims = [a for a in self.profile.aims if a.id != aim.id]
        self._refresh_editor_indicators()
        self.update()

    def _show_macro_context_menu(self, mac: MacroMapping, global_pos: QPoint) -> None:
        menu = self._make_context_menu()
        act_steps = menu.addAction(f"Chỉnh chuỗi bước ({len(mac.steps)} bước)...")
        act_rename = menu.addAction("Đổi tên Macro...")
        menu.addSeparator()
        act_del = menu.addAction("Xóa Macro")
        chosen = menu.exec(global_pos)
        if chosen == act_steps:
            _MacroStepsDialog(mac, parent=self).exec()
        elif chosen == act_rename:
            txt, ok = QInputDialog.getText(self, "Đổi tên Macro", "Tên hiển thị:", text=mac.label)
            if ok:
                mac.label = txt.strip()
        elif chosen == act_del:
            self.profile.macros = [m for m in self.profile.macros if m.id != mac.id]
        self._refresh_editor_indicators()
        self.update()

    def _show_free_look_menu(self, global_pos: QPoint) -> None:
        fl = self.profile.free_look
        menu = self._make_context_menu()
        act_sens = menu.addAction(f"Độ nhạy chuột ({fl.sensitivity:.1f}x)...")
        act_fire = menu.addAction(f"{'✓ ' if fl.fire_enabled else ''}Chuột trái bắn (LMB Fire)")
        act_off = menu.addAction("Tắt FPS Mouse Look")
        chosen = menu.exec(global_pos)
        if chosen == act_sens:
            val, ok = QInputDialog.getDouble(self, "Độ nhạy chuột FPS", "Hệ số (0.2 - 4.0):", fl.sensitivity, 0.2, 4.0, 1)
            if ok:
                fl.sensitivity = val
        elif chosen == act_fire:
            fl.fire_enabled = not fl.fire_enabled
        elif chosen == act_off:
            fl.enabled = False
        self._refresh_editor_indicators()
        self.update()
