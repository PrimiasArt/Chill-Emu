"""Dual-mode Translucent HUD & Interactive Drag-and-Drop Keymapping Editor Overlay."""

from __future__ import annotations

import math
from typing import Callable, Optional, Set, Tuple

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QWidget,
)

from chill_emu.backend.win32_embed import set_overlay_click_through
from chill_emu.input.keymapper import (
    DpadMapping,
    KeymapProfile,
    TapMapping,
    normalize_vk,
    vk_to_name,
)


class KeymapOverlayWindow(QWidget):
    """Top-level translucent overlay aligned over the Android viewport.

    - Play mode: click-through (WS_EX_TRANSPARENT), draws subtle key hints & active AFK indicators.
    - Edit mode: interactive canvas to click-to-add Tap spots, drag WASD/Tap spots, and bind keys.
    """

    profileChanged = Signal()
    editFinished = Signal()

    def __init__(
        self,
        profile: KeymapProfile,
        parent: Optional[QWidget] = None,
        on_save_requested: Optional[Callable[[KeymapProfile], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.profile = profile
        self._on_save_requested = on_save_requested

        self.edit_mode: bool = False
        self.show_hints: bool = True
        self.hint_opacity: float = 0.50
        self.active_toggle_ids: Set[str] = set()

        # Editor interaction state
        self._dragging_kind: Optional[str] = None     # "dpad" | "dpad_radius" | "tap"
        self._dragging_tap_id: Optional[str] = None
        self._selected_target: Optional[Tuple[str, str]] = None  # ("tap", tap_id) | ("dpad", "up"|"down"|"left"|"right")

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        # Floating editor bar (visible ONLY in edit_mode)
        self._editor_bar = QWidget(self)
        self._editor_bar.setStyleSheet(
            "background-color: rgba(15, 23, 42, 235); border: 1px solid #0284c7; border-radius: 8px;"
        )
        bar_layout = QHBoxLayout(self._editor_bar)
        bar_layout.setContentsMargins(10, 6, 10, 6)
        bar_layout.setSpacing(8)

        lbl = QLabel(
            "🎯 <b>Chỉnh phím:</b> Click chuột trái lên màn hình để tạo nút • Kéo để di chuyển • Chuột phải để đổi chế độ/xóa"
        )
        lbl.setStyleSheet("border: none; background: transparent; color: #e2e8f0; font-size: 12px;")
        bar_layout.addWidget(lbl)
        bar_layout.addStretch(1)

        btn_dpad = QPushButton("🕹 Bật/Tắt WASD")
        btn_dpad.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dpad.clicked.connect(self._toggle_dpad)
        bar_layout.addWidget(btn_dpad)

        btn_reset = QPushButton("↺ Mặc định")
        btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset.clicked.connect(self._reset_default)
        bar_layout.addWidget(btn_reset)

        btn_done = QPushButton("💾 Lưu & Đóng")
        btn_done.setObjectName("PrimaryBtn")
        btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_done.clicked.connect(self._finish_editing)
        bar_layout.addWidget(btn_done)

        self._editor_bar.hide()

    def set_profile(self, profile: KeymapProfile) -> None:
        self.profile = profile
        self._selected_target = None
        self.update()

    def set_active_toggles(self, active_ids: Set[str]) -> None:
        self.active_toggle_ids = set(active_ids)
        self.update()

    def sync_to_viewport(self, global_top_left: QPoint, width: int, height: int, visible: bool) -> None:
        """Keep overlay locked to exact screen rect of the embedded emulator viewport."""
        if not visible or width < 40 or height < 40 or (not self.edit_mode and not self.show_hints):
            if self.isVisible():
                self.hide()
            return

        self.setGeometry(global_top_left.x(), global_top_left.y(), width, height)
        if self.edit_mode:
            bar_w = min(width - 24, 880)
            self._editor_bar.setGeometry((width - bar_w) // 2, 10, bar_w, 40)

        if not self.isVisible():
            self.show()
            self._apply_win32_mode()
        self.raise_()

    def set_edit_mode(self, enabled: bool) -> None:
        self.edit_mode = enabled
        self._selected_target = None
        self._dragging_kind = None

        if enabled:
            self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, False)
            self._editor_bar.show()
            self.show()
            self.activateWindow()
            self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        else:
            self._editor_bar.hide()
            self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
            if self.show_hints:
                self.show()
            else:
                self.hide()

        self._apply_win32_mode()
        self.update()

    def _apply_win32_mode(self) -> None:
        hwnd = int(self.winId())
        set_overlay_click_through(hwnd, click_through=not self.edit_mode)

    # ------------------------------------------------------------------
    # Editor Actions
    # ------------------------------------------------------------------

    def _toggle_dpad(self) -> None:
        if self.profile.dpad is None:
            self.profile.dpad = DpadMapping(enabled=True)
        else:
            self.profile.dpad.enabled = not self.profile.dpad.enabled
        self.update()

    def _reset_default(self) -> None:
        default = KeymapProfile.create_default(orientation=self.profile.orientation)
        default.name = self.profile.name
        default.display_name = self.profile.display_name
        self.profile = default
        self._selected_target = None
        self.update()

    def _finish_editing(self) -> None:
        self.profile.save()
        if self._on_save_requested:
            self._on_save_requested(self.profile)
        self.set_edit_mode(False)
        self.profileChanged.emit()
        self.editFinished.emit()

    # ------------------------------------------------------------------
    # Painting HUD & Editor Canvas
    # ------------------------------------------------------------------

    def paintEvent(self, _event) -> None:
        w = max(1, self.width())
        h = max(1, self.height())

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if self.edit_mode:
            # Semi-darkened backdrop grid so user clearly sees controls over the game
            painter.fillRect(self.rect(), QColor(8, 12, 22, 115))
            grid_pen = QPen(QColor(56, 189, 248, 28), 1, Qt.PenStyle.DotLine)
            painter.setPen(grid_pen)
            for gx in range(1, 4):
                painter.drawLine(int(w * gx / 4), 0, int(w * gx / 4), h)
            for gy in range(1, 4):
                painter.drawLine(0, int(h * gy / 4), w, int(h * gy / 4))

        alpha_scale = 1.0 if self.edit_mode else self.hint_opacity

        # 1. Draw D-Pad (WASD)
        dpad = self.profile.dpad
        if dpad and dpad.enabled:
            cx = dpad.nx * w
            cy = dpad.ny * h
            rad = dpad.radius * h

            ring_bg = QColor(15, 23, 42, int(170 * alpha_scale))
            ring_border = QColor(56, 189, 248, int(215 * alpha_scale))
            painter.setBrush(ring_bg)
            painter.setPen(QPen(ring_border, 2))
            painter.drawEllipse(QPointF(cx, cy), rad, rad)

            # Inner center dot
            painter.setBrush(QColor(56, 189, 248, int(180 * alpha_scale)))
            painter.drawEllipse(QPointF(cx, cy), 6, 6)

            # Directional key pills
            dir_offsets = [
                ("up", dpad.key_up, 0.0, -0.68),
                ("down", dpad.key_down, 0.0, 0.68),
                ("left", dpad.key_left, -0.68, 0.0),
                ("right", dpad.key_right, 0.68, 0.0),
            ]
            for dir_id, k_txt, ox, oy in dir_offsets:
                selected = self._selected_target == ("dpad", dir_id)
                self._draw_key_pill(
                    painter,
                    cx + ox * rad,
                    cy + oy * rad,
                    k_txt or "?",
                    sublabel="",
                    alpha_scale=alpha_scale,
                    is_selected=selected,
                    is_active_afk=False,
                    radius=15,
                )

            if self.edit_mode:
                # Resize handle on bottom-right edge of ring
                hx = cx + rad * 0.7071
                hy = cy + rad * 0.7071
                painter.setBrush(QColor("#38bdf8"))
                painter.setPen(QPen(QColor("#ffffff"), 1.5))
                painter.drawEllipse(QPointF(hx, hy), 6, 6)

        # 2. Draw Tap Spots
        for tap in self.profile.taps:
            tx = tap.nx * w
            ty = tap.ny * h
            selected = self._selected_target == ("tap", tap.id)
            is_afk = tap.id in self.active_toggle_ids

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
                is_selected=selected,
                is_active_afk=is_afk,
                radius=20 if self.edit_mode else 16,
            )

        painter.end()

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
        radius: int = 18,
    ) -> None:
        if is_selected:
            bg = QColor(245, 158, 11, 235)
            border = QColor(254, 243, 199, 255)
            fg = QColor(15, 23, 42, 255)
        elif is_active_afk:
            bg = QColor(5, 150, 105, 225)
            border = QColor(52, 211, 153, 255)
            fg = QColor(255, 255, 255, 255)
        else:
            bg = QColor(15, 23, 42, int(215 * alpha_scale))
            border = QColor(56, 189, 248, int(230 * alpha_scale))
            fg = QColor(248, 250, 252, int(245 * alpha_scale))

        w_box = max(radius * 2, min(86, len(key_text) * 9 + 18))
        h_box = radius * 2
        rect = QRectF(cx - w_box / 2, cy - h_box / 2, w_box, h_box)

        painter.setBrush(bg)
        painter.setPen(QPen(border, 2.0 if (is_selected or is_active_afk) else 1.5))
        painter.drawRoundedRect(rect, radius, radius)

        font = QFont("Segoe UI", 9 if len(key_text) > 3 else 10, QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(fg)
        disp_text = "Nhấn phím..." if (is_selected and not key_text) else key_text
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, disp_text)

        if sublabel:
            sub_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
            painter.setFont(sub_font)
            sub_rect = QRectF(cx - 55, cy + h_box / 2 + 2, 110, 16)
            painter.setPen(QColor(226, 232, 240, int(230 * alpha_scale)))
            painter.drawText(sub_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, sublabel)

    # ------------------------------------------------------------------
    # Mouse & Keyboard Interaction (Edit Mode Only)
    # ------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.edit_mode:
            return
        pos = event.position()
        # Ignore clicks inside top editor bar
        if self._editor_bar.isVisible() and self._editor_bar.geometry().contains(pos.toPoint()):
            super().mousePressEvent(event)
            return

        w = max(1, self.width())
        h = max(1, self.height())
        px, py = pos.x(), pos.y()

        # Hit test Tap Spots first
        hit_tap = self._hit_test_tap(px, py, w, h)
        if event.button() == Qt.MouseButton.RightButton:
            if hit_tap:
                self._show_tap_context_menu(hit_tap, event.globalPosition().toPoint())
            return

        if event.button() == Qt.MouseButton.LeftButton:
            if hit_tap:
                self._selected_target = ("tap", hit_tap.id)
                self._dragging_kind = "tap"
                self._dragging_tap_id = hit_tap.id
                self.setFocus()
                self.update()
                return

            # Hit test D-Pad handle / directional buttons / center
            dpad = self.profile.dpad
            if dpad and dpad.enabled:
                cx, cy = dpad.nx * w, dpad.ny * h
                rad = dpad.radius * h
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

            # Clicked empty space -> create a brand-new Tap Spot ready to bind a key!
            nx = max(0.02, min(0.98, px / w))
            ny = max(0.04, min(0.96, py / h))
            new_tap = TapMapping(label="Nút mới", nx=nx, ny=ny, key="")
            self.profile.taps.append(new_tap)
            self._selected_target = ("tap", new_tap.id)
            self._dragging_kind = "tap"
            self._dragging_tap_id = new_tap.id
            self.setFocus()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.edit_mode or not self._dragging_kind:
            return
        w = max(1, self.width())
        h = max(1, self.height())
        px, py = event.position().x(), event.position().y()

        if self._dragging_kind == "tap" and self._dragging_tap_id:
            for tap in self.profile.taps:
                if tap.id == self._dragging_tap_id:
                    tap.nx = max(0.02, min(0.98, px / w))
                    tap.ny = max(0.03, min(0.97, py / h))
                    break
            self.update()
        elif self._dragging_kind == "dpad" and self.profile.dpad:
            self.profile.dpad.nx = max(0.08, min(0.92, px / w))
            self.profile.dpad.ny = max(0.12, min(0.88, py / h))
            self.update()
        elif self._dragging_kind == "dpad_radius" and self.profile.dpad:
            cx = self.profile.dpad.nx * w
            cy = self.profile.dpad.ny * h
            dist = math.hypot(px - cx, py - cy)
            self.profile.dpad.radius = max(0.06, min(0.28, dist / h))
            self.update()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._dragging_kind = None
        self._dragging_tap_id = None

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self.edit_mode:
            return
        if event.key() == Qt.Key.Key_Escape:
            self._finish_editing()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self._selected_target:
            kind, tid = self._selected_target
            if kind == "tap":
                self.profile.taps = [t for t in self.profile.taps if t.id != tid]
                self._selected_target = None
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

        self._selected_target = None
        self.update()

    def _hit_test_tap(self, px: float, py: float, w: int, h: int) -> Optional[TapMapping]:
        for tap in reversed(self.profile.taps):
            tx, ty = tap.nx * w, tap.ny * h
            if math.hypot(px - tx, py - ty) <= 24:
                return tap
        return None

    def _show_tap_context_menu(self, tap: TapMapping, global_pos: QPoint) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #0f172a; color: #f8fafc; border: 1px solid #38bdf8; padding: 4px; }"
            "QMenu::item { padding: 6px 16px; border-radius: 4px; }"
            "QMenu::item:selected { background-color: #0284c7; }"
        )

        act_normal = menu.addAction(
            f"{'✓ ' if tap.mode == 'tap' else ''}Chạm / Giữ chuẩn (Tap & Hold)"
        )
        act_rapid = menu.addAction(
            f"{'✓ ' if tap.mode == 'rapid' else ''}Click liên thanh khi giữ phím (Rapid Tap)"
        )
        act_afk = menu.addAction(
            f"{'✓ ' if tap.mode == 'toggle_rapid' else ''}Treo máy Auto-Click Bật/Tắt (AFK Toggle)"
        )
        menu.addSeparator()
        act_cps = menu.addAction(f"⚙ Tốc độ Auto-Click ({tap.cps} lần/giây)...")
        act_rename = menu.addAction("✏ Đổi tên nhãn...")
        menu.addSeparator()
        act_delete = menu.addAction("🗑 Xóa nút này")

        chosen = menu.exec(global_pos)
        if chosen == act_normal:
            tap.mode = "tap"
        elif chosen == act_rapid:
            tap.mode = "rapid"
        elif chosen == act_afk:
            tap.mode = "toggle_rapid"
        elif chosen == act_cps:
            val, ok = QInputDialog.getInt(
                self, "Tốc độ Auto-Click", "Số lần chạm mỗi giây (1 - 25):", tap.cps, 1, 25
            )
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
        self.update()
