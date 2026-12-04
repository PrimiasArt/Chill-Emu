"""BlueStacks-style Multi-Touch Keymapper with WASD thumbstick, Skill Taps, and Auto-Repeat."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from chill_emu.backend.grpc_client import EmulatorGrpcClient
from chill_emu.config import KEYMAPS_DIR, ensure_dirs


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Win32 Hook constants & 64-bit safe signatures
WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK

user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT

user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL

user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL

user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


# Human-readable key name <-> Win32 Virtual-Key mapping
KEY_TO_VK: Dict[str, int] = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "SHIFT": 0x10,
    "LSHIFT": 0xA0,
    "RSHIFT": 0xA1,
    "CTRL": 0x11,
    "LCTRL": 0xA2,
    "ALT": 0x12,
    "LALT": 0xA4,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    **{f"NUM{i}": 0x60 + i for i in range(0, 10)},
}

VK_TO_KEY: Dict[int, str] = {}
for _k, _v in KEY_TO_VK.items():
    VK_TO_KEY.setdefault(_v, _k)
# Map left/right modifiers cleanly to friendly names
VK_TO_KEY[0xA0] = "SHIFT"
VK_TO_KEY[0xA1] = "SHIFT"
VK_TO_KEY[0xA2] = "CTRL"
VK_TO_KEY[0xA3] = "CTRL"
VK_TO_KEY[0xA4] = "ALT"
VK_TO_KEY[0xA5] = "ALT"


def normalize_vk(vk: int) -> int:
    """Normalize Left/Right Shift/Ctrl/Alt to generic VK codes for easy binding."""
    if vk in (0xA0, 0xA1):
        return 0x10  # SHIFT
    if vk in (0xA2, 0xA3):
        return 0x11  # CTRL
    if vk in (0xA4, 0xA5):
        return 0x12  # ALT
    return vk


def vk_to_name(vk: int) -> str:
    return VK_TO_KEY.get(normalize_vk(vk), f"VK_{vk}")


def name_to_vk(name: str) -> Optional[int]:
    if not name:
        return None
    upper = name.strip().upper()
    if upper in ("LSHIFT", "RSHIFT"):
        return 0x10
    if upper in ("LCTRL", "RCTRL"):
        return 0x11
    if upper in ("LALT", "RALT"):
        return 0x12
    if upper in KEY_TO_VK:
        return KEY_TO_VK[upper]
    if upper.startswith("VK_") and upper[3:].isdigit():
        return int(upper[3:])
    return None


# ----------------------------------------------------------------------
# Keymap Data Models
# ----------------------------------------------------------------------

@dataclass
class DpadMapping:
    """Virtual 8-way analog thumbstick mapped to 4 directional keys (default WASD)."""

    enabled: bool = True
    nx: float = 0.17          # Normalized X [0..1]
    ny: float = 0.72          # Normalized Y [0..1]
    radius: float = 0.13      # Normalized radius relative to viewport height
    key_up: str = "W"
    key_down: str = "S"
    key_left: str = "A"
    key_right: str = "D"


@dataclass
class TapMapping:
    """Single virtual touch spot (Tap/Hold, Rapid-Fire while held, or Toggle Auto-Click)."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    label: str = "Skill"
    nx: float = 0.80
    ny: float = 0.75
    key: str = "SPACE"
    mode: str = "tap"         # "tap" | "rapid" | "toggle_rapid"
    cps: int = 10             # Clicks per second for rapid / toggle_rapid


@dataclass
class KeymapProfile:
    """Complete keymapping layout saved as JSON."""

    name: str = "default_landscape"
    display_name: str = "Mặc định Màn Ngang (16:9)"
    orientation: str = "landscape"  # "landscape" | "portrait"
    dpad: Optional[DpadMapping] = field(default_factory=DpadMapping)
    taps: List[TapMapping] = field(default_factory=list)

    @classmethod
    def create_default(cls, orientation: str = "landscape") -> "KeymapProfile":
        if orientation == "portrait":
            return cls(
                name="default_portrait",
                display_name="Mặc định Màn Dọc (9:16)",
                orientation="portrait",
                dpad=DpadMapping(
                    enabled=True,
                    nx=0.50,
                    ny=0.76,
                    radius=0.11,
                    key_up="W",
                    key_down="S",
                    key_left="A",
                    key_right="D",
                ),
                taps=[
                    TapMapping(id="atk", label="Chính / Đánh", nx=0.50, ny=0.91, key="SPACE", mode="tap"),
                    TapMapping(id="sk1", label="Kỹ năng Trái", nx=0.20, ny=0.89, key="Q", mode="tap"),
                    TapMapping(id="sk2", label="Kỹ năng Phải", nx=0.80, ny=0.89, key="E", mode="tap"),
                    TapMapping(id="ult", label="Tuyệt kỹ", nx=0.84, ny=0.75, key="R", mode="tap"),
                    TapMapping(id="auto", label="Auto / Skip", nx=0.88, ny=0.08, key="F", mode="toggle_rapid", cps=8),
                ],
            )
        return cls(
            name="default_landscape",
            display_name="Mặc định Màn Ngang (16:9)",
            orientation="landscape",
            dpad=DpadMapping(
                enabled=True,
                nx=0.16,
                ny=0.73,
                radius=0.13,
                key_up="W",
                key_down="S",
                key_left="A",
                key_right="D",
            ),
            taps=[
                TapMapping(id="atk", label="Đánh thường", nx=0.86, ny=0.78, key="SPACE", mode="tap"),
                TapMapping(id="sk1", label="Chiêu 1", nx=0.73, ny=0.83, key="Q", mode="tap"),
                TapMapping(id="sk2", label="Chiêu 2", nx=0.77, ny=0.64, key="E", mode="tap"),
                TapMapping(id="ult", label="Chiêu Cuối", nx=0.88, ny=0.55, key="R", mode="tap"),
                TapMapping(id="dash", label="Né / Chạy", nx=0.93, ny=0.72, key="SHIFT", mode="tap"),
                TapMapping(id="auto", label="Auto / Skip", nx=0.92, ny=0.10, key="F", mode="toggle_rapid", cps=8),
            ],
        )

    def to_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict) -> "KeymapProfile":
        dpad_raw = data.get("dpad")
        dpad = DpadMapping(**dpad_raw) if isinstance(dpad_raw, dict) else None
        taps = [TapMapping(**t) for t in data.get("taps", []) if isinstance(t, dict)]
        return cls(
            name=data.get("name", "custom"),
            display_name=data.get("display_name", data.get("name", "Custom")),
            orientation=data.get("orientation", "landscape"),
            dpad=dpad,
            taps=taps,
        )

    def save(self) -> Path:
        ensure_dirs()
        path = KEYMAPS_DIR / f"{self.name}.json"
        path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    @classmethod
    def load(cls, name: str) -> "KeymapProfile":
        ensure_dirs()
        path = KEYMAPS_DIR / f"{name}.json"
        if not path.exists():
            orient = "portrait" if "portrait" in name.lower() else "landscape"
            prof = cls.create_default(orientation=orient)
            prof.name = name
            prof.save()
            return prof
        try:
            return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            return cls.create_default()

    @classmethod
    def list_profiles(cls) -> List[str]:
        ensure_dirs()
        if not (KEYMAPS_DIR / "default_landscape.json").exists():
            cls.create_default("landscape").save()
        if not (KEYMAPS_DIR / "default_portrait.json").exists():
            cls.create_default("portrait").save()
        return sorted(p.stem for p in KEYMAPS_DIR.glob("*.json"))


# ----------------------------------------------------------------------
# Real-time Multi-Touch Keymapper Engine
# ----------------------------------------------------------------------

DPAD_SLOT = 9
TAP_SLOTS = list(range(1, 9))  # Slots 1..8 for up to 8 simultaneous skill fingers


class KeymapperEngine:
    """Intercepts mapped keys when Chill Emu is focused and injects concurrent multi-touch."""

    def __init__(
        self,
        grpc_client: EmulatorGrpcClient,
        on_global_hotkey: Optional[Callable[[str], None]] = None,
        on_toggle_state_changed: Optional[Callable[[Set[str]], None]] = None,
    ) -> None:
        self.grpc = grpc_client
        self._on_global_hotkey = on_global_hotkey
        self._on_toggle_state_changed = on_toggle_state_changed

        self.profile: KeymapProfile = KeymapProfile.load("default_landscape")
        self.enabled: bool = True
        self.edit_mode: bool = False
        self.window_focused: bool = False
        self.system_bypass: bool = False  # True in Play Store / Google Sign-In / Launcher / IME typing

        self._lock = threading.Lock()
        self._pressed_vks: Set[int] = set()

        # Lookup tables rebuilt whenever profile changes
        self._dpad_vks: Dict[int, str] = {}            # vk -> "up"|"down"|"left"|"right"
        self._tap_by_vk: Dict[int, List[TapMapping]] = {}
        self._bound_vks: Set[int] = set()

        # Touch state tracking
        self._dpad_active: bool = False
        self._dpad_last_pos: Tuple[float, float] = (0.16, 0.73)
        self._dpad_seq: int = 0

        self._free_slots: List[int] = list(TAP_SLOTS)
        self._active_tap_slots: Dict[str, Tuple[int, float, float]] = {}  # tap.id -> (slot, nx, ny)
        self._rapid_held_ids: Set[str] = set()
        self._rapid_toggled_ids: Set[str] = set()

        # Hook & rapid-fire background threads
        self._running = False
        self._hook_thread: Optional[threading.Thread] = None
        self._hook_thread_id: int = 0
        self._hook_proc_ref: Optional[HOOKPROC] = None
        self._rapid_thread: Optional[threading.Thread] = None

        self.set_profile(self.profile)

    def set_profile(self, profile: KeymapProfile) -> None:
        """Apply a new KeymapProfile and rebuild O(1) virtual-key lookup tables."""
        self.release_all_touches()
        with self._lock:
            self.profile = profile
            self._dpad_vks.clear()
            self._tap_by_vk.clear()
            self._bound_vks.clear()

            if profile.dpad and profile.dpad.enabled:
                for dir_name, key_str in (
                    ("up", profile.dpad.key_up),
                    ("down", profile.dpad.key_down),
                    ("left", profile.dpad.key_left),
                    ("right", profile.dpad.key_right),
                ):
                    vk = name_to_vk(key_str)
                    if vk is not None:
                        self._dpad_vks[vk] = dir_name
                        self._bound_vks.add(vk)

            for tap in profile.taps:
                vk = name_to_vk(tap.key)
                if vk is not None:
                    self._tap_by_vk.setdefault(vk, []).append(tap)
                    self._bound_vks.add(vk)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._hook_thread = threading.Thread(
            target=self._win32_hook_loop, name="ChillEmu-KeyHook", daemon=True
        )
        self._rapid_thread = threading.Thread(
            target=self._rapid_fire_loop, name="ChillEmu-RapidTap", daemon=True
        )
        self._hook_thread.start()
        self._rapid_thread.start()

    def stop(self) -> None:
        self._running = False
        self.release_all_touches()
        if self._hook_thread_id:
            user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)

    def set_focus_state(self, focused: bool) -> None:
        if self.window_focused and not focused:
            self.window_focused = False
            # Release held WASD/hold keys when user Alt-Tabs away (keep toggle_rapid running if AFK grinding!)
            self.release_held_keys_only()
        else:
            self.window_focused = focused

    @property
    def should_intercept_game_keys(self) -> bool:
        return (
            self.enabled
            and not self.edit_mode
            and not self.system_bypass
            and self.window_focused
            and self.grpc.is_connected
            and not self.grpc.text_input_focused
        )

    # ------------------------------------------------------------------
    # Win32 Low-Level Keyboard Hook
    # ------------------------------------------------------------------

    def _win32_hook_loop(self) -> None:
        self._hook_thread_id = kernel32.GetCurrentThreadId()

        def _callback(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and self.window_focused:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = normalize_vk(int(kb.vkCode))
                is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                is_up = w_param in (WM_KEYUP, WM_SYSKEYUP)

                # Global hotkeys when Chill Emu is focused (F11 Fullscreen, F12 Hints, F10 Boss Key)
                if is_down and vk in (0x79, 0x7A, 0x7B) and not self.edit_mode:  # F10, F11, F12
                    if vk not in self._pressed_vks:
                        self._pressed_vks.add(vk)
                        if self._on_global_hotkey:
                            self._on_global_hotkey(vk_to_name(vk))
                    return 1
                if is_up and vk in (0x79, 0x7A, 0x7B):
                    self._pressed_vks.discard(vk)
                    return 1

                if self.should_intercept_game_keys and vk in self._bound_vks:
                    if is_down:
                        if vk not in self._pressed_vks:
                            self._pressed_vks.add(vk)
                            self._handle_key_down(vk)
                        return 1  # Swallow key so QEMU does not type characters!
                    elif is_up:
                        if vk in self._pressed_vks:
                            self._pressed_vks.discard(vk)
                            self._handle_key_up(vk)
                        return 1

                if is_up:
                    self._pressed_vks.discard(vk)

            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        self._hook_proc_ref = HOOKPROC(_callback)
        hook_id = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, None, 0)
        if not hook_id:
            return
        try:
            msg = wintypes.MSG()
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(hook_id)

    # ------------------------------------------------------------------
    # Multi-Touch Translation Logic
    # ------------------------------------------------------------------

    def _handle_key_down(self, vk: int) -> None:
        with self._lock:
            is_dpad = vk in self._dpad_vks
            taps = list(self._tap_by_vk.get(vk, []))

        if is_dpad:
            self._update_dpad_vector()

        for tap in taps:
            if tap.mode == "tap":
                self._press_tap_slot(tap)
            elif tap.mode == "rapid":
                with self._lock:
                    self._rapid_held_ids.add(tap.id)
            elif tap.mode == "toggle_rapid":
                with self._lock:
                    if tap.id in self._rapid_toggled_ids:
                        self._rapid_toggled_ids.discard(tap.id)
                    else:
                        self._rapid_toggled_ids.add(tap.id)
                    active_copy = set(self._rapid_toggled_ids)
                if self._on_toggle_state_changed:
                    self._on_toggle_state_changed(active_copy)

    def _handle_key_up(self, vk: int) -> None:
        with self._lock:
            is_dpad = vk in self._dpad_vks
            taps = list(self._tap_by_vk.get(vk, []))

        if is_dpad:
            self._update_dpad_vector()

        for tap in taps:
            if tap.mode == "tap":
                self._release_tap_slot(tap.id)
            elif tap.mode == "rapid":
                with self._lock:
                    self._rapid_held_ids.discard(tap.id)

    def _press_tap_slot(self, tap: TapMapping) -> None:
        with self._lock:
            if tap.id in self._active_tap_slots:
                return
            if not self._free_slots:
                return
            slot = self._free_slots.pop(0)
            self._active_tap_slots[tap.id] = (slot, tap.nx, tap.ny)
        self.grpc.send_touches([(slot, tap.nx, tap.ny, True)])

    def _release_tap_slot(self, tap_id: str) -> None:
        with self._lock:
            info = self._active_tap_slots.pop(tap_id, None)
            if info is None:
                return
            slot, nx, ny = info
            if slot not in self._free_slots:
                self._free_slots.append(slot)
        self.grpc.send_touches([(slot, nx, ny, False)])

    def _update_dpad_vector(self) -> None:
        with self._lock:
            dpad = self.profile.dpad
            if not dpad or not dpad.enabled:
                return
            dirs = {
                self._dpad_vks[vk]
                for vk in self._pressed_vks
                if vk in self._dpad_vks
            }

            vx = (1.0 if "right" in dirs else 0.0) - (1.0 if "left" in dirs else 0.0)
            vy = (1.0 if "down" in dirs else 0.0) - (1.0 if "up" in dirs else 0.0)

            if vx == 0.0 and vy == 0.0:
                if self._dpad_active:
                    self._dpad_active = False
                    self._dpad_seq += 1
                    lx, ly = self._dpad_last_pos
                    self.grpc.send_touches([(DPAD_SLOT, lx, ly, False)])
                return

            mag = math.hypot(vx, vy)
            vx /= mag
            vy /= mag

            # Convert radius (normalized by height) to aspect-corrected normalized X/Y
            aspect = max(0.5, self.grpc.display_width / max(1, self.grpc.display_height))
            ry = dpad.radius
            rx = dpad.radius / aspect
            tx = max(0.01, min(0.99, dpad.nx + vx * rx))
            ty = max(0.01, min(0.99, dpad.ny + vy * ry))

            was_active = self._dpad_active
            self._dpad_active = True
            self._dpad_last_pos = (tx, ty)
            self._dpad_seq += 1
            seq_now = self._dpad_seq
            cx, cy = dpad.nx, dpad.ny

        if not was_active:
            # Touch joystick center first, then slide 12ms later so mobile engines lock onto the thumbstick
            self.grpc.send_touches([(DPAD_SLOT, cx, cy, True)])

            def _slide_after_center() -> None:
                time.sleep(0.012)
                with self._lock:
                    if self._dpad_active and self._dpad_seq == seq_now:
                        self.grpc.send_touches([(DPAD_SLOT, tx, ty, True)])

            threading.Thread(target=_slide_after_center, daemon=True).start()
        else:
            self.grpc.send_touches([(DPAD_SLOT, tx, ty, True)])

    def _rapid_fire_loop(self) -> None:
        last_fire: Dict[str, float] = {}
        while self._running:
            time.sleep(0.015)
            if not self.grpc.is_connected or self.edit_mode:
                continue
            with self._lock:
                active_ids = set(self._rapid_held_ids) | set(self._rapid_toggled_ids)
                if not active_ids:
                    continue
                taps = [t for t in self.profile.taps if t.id in active_ids]

            now = time.perf_counter()
            for tap in taps:
                interval = 1.0 / max(1, min(25, tap.cps))
                if now - last_fire.get(tap.id, 0.0) >= interval:
                    last_fire[tap.id] = now
                    # Quick tap pulse on slot 8 if free, or dedicated brief pulse
                    self._pulse_single_tap(tap.nx, tap.ny)

    def _pulse_single_tap(self, nx: float, ny: float) -> None:
        with self._lock:
            if not self._free_slots:
                return
            slot = self._free_slots.pop(0)

        def _release() -> None:
            time.sleep(0.025)
            self.grpc.send_touches([(slot, nx, ny, False)])
            with self._lock:
                if slot not in self._free_slots:
                    self._free_slots.append(slot)

        self.grpc.send_touches([(slot, nx, ny, True)])
        threading.Thread(target=_release, daemon=True).start()

    def release_held_keys_only(self) -> None:
        """Release held WASD & tap buttons (used on Alt-Tab so AFK toggle_rapid continues if desired)."""
        touches_to_lift: List[Tuple[int, float, float, bool]] = []
        with self._lock:
            self._pressed_vks.clear()
            self._rapid_held_ids.clear()
            if self._dpad_active:
                self._dpad_active = False
                self._dpad_seq += 1
                touches_to_lift.append((DPAD_SLOT, self._dpad_last_pos[0], self._dpad_last_pos[1], False))
            for _, (slot, nx, ny) in list(self._active_tap_slots.items()):
                touches_to_lift.append((slot, nx, ny, False))
                if slot not in self._free_slots:
                    self._free_slots.append(slot)
            self._active_tap_slots.clear()

        if touches_to_lift:
            self.grpc.send_touches(touches_to_lift)

    def release_all_touches(self) -> None:
        """Stop all held touches AND stop any active toggle_rapid auto-clickers."""
        with self._lock:
            had_toggles = bool(self._rapid_toggled_ids)
            self._rapid_toggled_ids.clear()
        self.release_held_keys_only()
        if had_toggles and self._on_toggle_state_changed:
            self._on_toggle_state_changed(set())
