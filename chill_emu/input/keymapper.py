"""Pro Multi-Touch Keymapper: WASD, Taps/AFK, Swipes, MOBA Aim, Macro Combos, FPS Look & Pinch Zoom."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
import heapq
import json
import math
from pathlib import Path
import queue
import threading
import time
from typing import Callable, Dict, FrozenSet, List, Optional, Set, Tuple
import uuid

from chill_emu.backend.grpc_client import EmulatorGrpcClient
from chill_emu.config import KEYMAPS_DIR, ensure_dirs


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Win32 Hook constants & 64-bit safe signatures
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEWHEEL = 0x020A
WM_QUIT = 0x0012
WM_APP_SYNC_MOUSE_HOOK = 0x8001
VK_CONTROL = 0x11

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

user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL

user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL

user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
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
VK_TO_KEY[0xA0] = "SHIFT"
VK_TO_KEY[0xA1] = "SHIFT"
VK_TO_KEY[0xA2] = "CTRL"
VK_TO_KEY[0xA3] = "CTRL"
VK_TO_KEY[0xA4] = "ALT"
VK_TO_KEY[0xA5] = "ALT"


def normalize_vk(vk: int) -> int:
    if vk in (0xA0, 0xA1):
        return 0x10
    if vk in (0xA2, 0xA3):
        return 0x11
    if vk in (0xA4, 0xA5):
        return 0x12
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
# Keymap Data Models (100% Backward-Compatible JSON)
# ----------------------------------------------------------------------

@dataclass
class DpadMapping:
    """Virtual 8-way analog thumbstick mapped to 4 directional keys (default WASD)."""

    enabled: bool = True
    nx: float = 0.17
    ny: float = 0.72
    radius: float = 0.13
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
    cps: int = 10


@dataclass
class SwipeMapping:
    """Directional swipe/drag gesture bound to a single key (e.g. dodge roll, page flip)."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    label: str = "Vuốt"
    x1: float = 0.50
    y1: float = 0.65
    x2: float = 0.50
    y2: float = 0.35
    key: str = "C"
    duration_ms: int = 150
    steps: int = 8


@dataclass
class AimSkillMapping:
    """MOBA directional skill cast: hold key to drag skill toward mouse cursor, release to cast."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    label: str = "Định hướng"
    nx: float = 0.78
    ny: float = 0.70
    radius: float = 0.14
    key: str = "1"
    center_nx: float = 0.50
    center_ny: float = 0.50


@dataclass
class MacroStep:
    """Single touch step inside a Macro Combo."""

    nx: float = 0.50
    ny: float = 0.50
    delay_ms: int = 90
    hold_ms: int = 35


@dataclass
class MacroMapping:
    """Timed multi-touch combo chain triggered by a single key."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    label: str = "Combo"
    nx: float = 0.62
    ny: float = 0.78
    key: str = "V"
    steps: List[MacroStep] = field(default_factory=list)


@dataclass
class FreeLookMapping:
    """FPS / 3D ARPG camera mouse-look + left-click fire configuration."""

    enabled: bool = False
    toggle_key: str = "ALT"
    anchor_nx: float = 0.65
    anchor_ny: float = 0.45
    sensitivity: float = 1.0
    fire_enabled: bool = True
    fire_nx: float = 0.86
    fire_ny: float = 0.78


@dataclass
class KeymapProfile:
    """Complete pro keymapping layout saved as JSON."""

    name: str = "default_landscape"
    display_name: str = "Mặc định Màn Ngang (16:9)"
    orientation: str = "landscape"  # "landscape" | "portrait"
    dpad: Optional[DpadMapping] = field(default_factory=DpadMapping)
    taps: List[TapMapping] = field(default_factory=list)
    swipes: List[SwipeMapping] = field(default_factory=list)
    aims: List[AimSkillMapping] = field(default_factory=list)
    macros: List[MacroMapping] = field(default_factory=list)
    free_look: FreeLookMapping = field(default_factory=FreeLookMapping)
    pinch_zoom_enabled: bool = True

    def find_duplicate_keys(self) -> Set[str]:
        """Return uppercase key names bound to more than one control in this profile."""
        counts: Dict[str, int] = {}

        def _add(k: str) -> None:
            u = (k or "").strip().upper()
            if u:
                counts[u] = counts.get(u, 0) + 1

        if self.dpad and self.dpad.enabled:
            for k in (self.dpad.key_up, self.dpad.key_down, self.dpad.key_left, self.dpad.key_right):
                _add(k)
        for t in self.taps:
            _add(t.key)
        for s in self.swipes:
            _add(s.key)
        for a in self.aims:
            _add(a.key)
        for m in self.macros:
            _add(m.key)
        if self.free_look and self.free_look.enabled:
            _add(self.free_look.toggle_key)
        return {k for k, c in counts.items() if c > 1}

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

    def clone(self) -> "KeymapProfile":
        return KeymapProfile.from_dict(self.to_dict())

    @classmethod
    def from_dict(cls, data: Dict) -> "KeymapProfile":
        def _filter(dc_cls, d: Dict) -> Dict:
            valid = set(dc_cls.__dataclass_fields__.keys())
            return {k: v for k, v in d.items() if k in valid}

        dpad_raw = data.get("dpad")
        dpad = DpadMapping(**_filter(DpadMapping, dpad_raw)) if isinstance(dpad_raw, dict) else None
        taps = [TapMapping(**_filter(TapMapping, t)) for t in data.get("taps", []) if isinstance(t, dict)]
        swipes = [SwipeMapping(**_filter(SwipeMapping, s)) for s in data.get("swipes", []) if isinstance(s, dict)]
        aims = [AimSkillMapping(**_filter(AimSkillMapping, a)) for a in data.get("aims", []) if isinstance(a, dict)]

        macros: List[MacroMapping] = []
        for m in data.get("macros", []):
            if not isinstance(m, dict):
                continue
            steps = [MacroStep(**_filter(MacroStep, st)) for st in m.get("steps", []) if isinstance(st, dict)]
            mf = _filter(MacroMapping, m)
            mf["steps"] = steps
            macros.append(MacroMapping(**mf))

        fl_raw = data.get("free_look")
        free_look = FreeLookMapping(**_filter(FreeLookMapping, fl_raw)) if isinstance(fl_raw, dict) else FreeLookMapping()

        return cls(
            name=data.get("name", "custom"),
            display_name=data.get("display_name", data.get("name", "Custom")),
            orientation=data.get("orientation", "landscape"),
            dpad=dpad,
            taps=taps,
            swipes=swipes,
            aims=aims,
            macros=macros,
            free_look=free_look,
            pinch_zoom_enabled=bool(data.get("pinch_zoom_enabled", True)),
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
# Unified Zero-Spawn Timed Action Scheduler (heapq + Condition)
# ----------------------------------------------------------------------

class _TouchScheduler:
    """Single background worker thread executing timed touch actions with 0% idle CPU."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._heap: List[Tuple[float, int, Callable[[], None]]] = []
        self._seq: int = 0
        self._running: bool = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        with self._cond:
            if self._running:
                return
            self._running = True
            self._thread = threading.Thread(
                target=self._loop, name="ChillEmu-TouchSched", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._running = False
            self._heap.clear()
            self._cond.notify_all()

    def schedule_in(self, delay_sec: float, fn: Callable[[], None]) -> None:
        run_at = time.monotonic() + max(0.0, delay_sec)
        with self._cond:
            if not self._running:
                return
            self._seq += 1
            heapq.heappush(self._heap, (run_at, self._seq, fn))
            self._cond.notify()

    def _loop(self) -> None:
        while True:
            task: Optional[Callable[[], None]] = None
            with self._cond:
                while self._running:
                    if not self._heap:
                        self._cond.wait()
                        continue
                    run_at, _seq, fn = self._heap[0]
                    wait_s = run_at - time.monotonic()
                    if wait_s <= 0.0005:
                        heapq.heappop(self._heap)
                        task = fn
                        break
                    self._cond.wait(timeout=wait_s)
                if not self._running:
                    return
            if task is not None:
                try:
                    task()
                except Exception:
                    pass


# ----------------------------------------------------------------------
# Real-time Pro Multi-Touch Keymapper Engine
# ----------------------------------------------------------------------

DPAD_SLOT = 9
LOOK_SLOT = 10
PINCH_SLOT_A = 11
PINCH_SLOT_B = 12
FIRE_SLOT = 13
TAP_SLOTS = list(range(1, 9))  # Slots 1..8 for concurrent Taps, Swipes, MOBA Aims, Macros


class KeymapperEngine:
    """Intercepts mapped keys/mouse via lock-free Win32 hooks and injects pro multi-touch gestures."""

    def __init__(
        self,
        grpc_client: EmulatorGrpcClient,
        on_global_hotkey: Optional[Callable[[str], None]] = None,
        on_toggle_state_changed: Optional[Callable[[Set[str]], None]] = None,
        on_active_keys_changed: Optional[Callable[[Set[str]], None]] = None,
        on_free_look_changed: Optional[Callable[[bool], None]] = None,
        on_touches_sent: Optional[Callable[[List[Tuple[int, float, float, bool]]], None]] = None,
        viewport_rect_provider: Optional[Callable[[], Optional[Tuple[int, int, int, int]]]] = None,
        global_hotkeys: Optional[Tuple[str, ...]] = None,
    ) -> None:
        self.grpc = grpc_client
        self._on_global_hotkey = on_global_hotkey
        self._on_toggle_state_changed = on_toggle_state_changed
        self._on_active_keys_changed = on_active_keys_changed
        self._on_free_look_changed = on_free_look_changed
        self._on_touches_sent = on_touches_sent
        self._viewport_rect_provider = viewport_rect_provider

        self.profile: KeymapProfile = KeymapProfile.load("default_landscape")
        self.enabled: bool = True
        self.edit_mode: bool = False
        self.window_focused: bool = False
        self.system_bypass: bool = False

        self._lock = threading.Lock()
        self._pressed_vks: Set[int] = set()

        # O(1) lookup tables rebuilt whenever profile changes
        self._dpad_vks: Dict[int, str] = {}
        self._tap_by_vk: Dict[int, List[TapMapping]] = {}
        self._tap_by_id: Dict[str, TapMapping] = {}
        self._swipe_by_vk: Dict[int, List[SwipeMapping]] = {}
        self._aim_by_vk: Dict[int, List[AimSkillMapping]] = {}
        self._macro_by_vk: Dict[int, List[MacroMapping]] = {}
        self._free_look_vk: Optional[int] = None
        self._bound_vks: FrozenSet[int] = frozenset()
        self._hotkey_vks: FrozenSet[int] = frozenset({0x79, 0x7A, 0x7B})
        if global_hotkeys:
            self.set_global_hotkeys(global_hotkeys)

        # Touch state tracking
        self._dpad_active: bool = False
        self._dpad_last_pos: Tuple[float, float] = (0.16, 0.73)
        self._dpad_seq: int = 0

        self._free_slots: List[int] = list(TAP_SLOTS)
        self._active_tap_slots: Dict[str, Tuple[int, float, float]] = {}
        self._active_aim_slots: Dict[str, Tuple[int, AimSkillMapping, float, float, int]] = {}
        self._aim_gen: int = 0
        self._rapid_held_ids: Set[str] = set()
        self._rapid_toggled_ids: Set[str] = set()
        self._rapid_generations: Dict[str, int] = {}
        self._macro_gen: int = 0

        # FPS Free-Look & Pinch Zoom state
        self.free_look_active: bool = False
        self._look_touch_down: bool = False
        self._look_cur_nx: float = 0.65
        self._look_cur_ny: float = 0.45
        self._look_center_screen: Tuple[int, int] = (0, 0)
        self._fire_down: bool = False
        self._pinch_busy: bool = False

        # Non-blocking hooks + unified scheduler
        self._running = False
        self._input_queue: "queue.SimpleQueue[Optional[Tuple]]" = queue.SimpleQueue()
        self._hook_pressed_vks: Set[int] = set()
        self._hook_thread: Optional[threading.Thread] = None
        self._hook_thread_id: int = 0
        self._kbd_proc_ref: Optional[HOOKPROC] = None
        self._mouse_proc_ref: Optional[HOOKPROC] = None
        self._dispatch_thread: Optional[threading.Thread] = None
        self._scheduler = _TouchScheduler()

        self.set_profile(self.profile)

    def _dispatch_touches(self, touches: List[Tuple[int, float, float, bool]]) -> None:
        self.grpc.send_touches(touches)
        if self._on_touches_sent:
            try:
                self._on_touches_sent(touches)
            except Exception:
                pass

    def set_global_hotkeys(self, key_names: Tuple[str, ...]) -> None:
        vks = {vk for name in key_names if (vk := name_to_vk(name)) is not None}
        self._hotkey_vks = frozenset(vks)

    def set_profile(self, profile: KeymapProfile) -> None:
        """Apply a new KeymapProfile and rebuild O(1) virtual-key lookup tables."""
        self.release_all_touches()
        with self._lock:
            self.profile = profile
            self._dpad_vks.clear()
            self._tap_by_vk.clear()
            self._tap_by_id.clear()
            self._swipe_by_vk.clear()
            self._aim_by_vk.clear()
            self._macro_by_vk.clear()
            self._free_look_vk = None
            bound: Set[int] = set()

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
                        bound.add(vk)

            for tap in profile.taps:
                self._tap_by_id[tap.id] = tap
                vk = name_to_vk(tap.key)
                if vk is not None:
                    self._tap_by_vk.setdefault(vk, []).append(tap)
                    bound.add(vk)

            for sw in profile.swipes:
                vk = name_to_vk(sw.key)
                if vk is not None:
                    self._swipe_by_vk.setdefault(vk, []).append(sw)
                    bound.add(vk)

            for aim in profile.aims:
                vk = name_to_vk(aim.key)
                if vk is not None:
                    self._aim_by_vk.setdefault(vk, []).append(aim)
                    bound.add(vk)

            for mac in profile.macros:
                vk = name_to_vk(mac.key)
                if vk is not None:
                    self._macro_by_vk.setdefault(vk, []).append(mac)
                    bound.add(vk)

            if profile.free_look and profile.free_look.enabled:
                fl_vk = name_to_vk(profile.free_look.toggle_key)
                if fl_vk is not None:
                    self._free_look_vk = fl_vk
                    bound.add(fl_vk)

            self._bound_vks = frozenset(bound)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._scheduler.start()
        self._dispatch_thread = threading.Thread(
            target=self._input_dispatch_loop, name="ChillEmu-InputDispatch", daemon=True
        )
        self._hook_thread = threading.Thread(
            target=self._win32_hook_loop, name="ChillEmu-InputHooks", daemon=True
        )
        self._dispatch_thread.start()
        self._hook_thread.start()

    def stop(self) -> None:
        self._running = False
        self.release_all_touches()
        self._scheduler.stop()
        self._input_queue.put(None)
        if self._hook_thread_id:
            user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)

    def set_focus_state(self, focused: bool) -> None:
        if self.window_focused and not focused:
            self.window_focused = False
            if self.free_look_active:
                self.set_free_look_active(False)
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
    # Lock-Free Win32 Keyboard + Mouse Hooks & Fast Input Dispatcher
    # ------------------------------------------------------------------

    def _win32_hook_loop(self) -> None:
        self._hook_thread_id = kernel32.GetCurrentThreadId()

        def _kbd_callback(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and self.window_focused:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = normalize_vk(int(kb.vkCode))
                is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                is_up = w_param in (WM_KEYUP, WM_SYSKEYUP)

                hotkeys = self._hotkey_vks
                if vk in hotkeys and not self.edit_mode:
                    if is_down:
                        if vk not in self._hook_pressed_vks:
                            self._hook_pressed_vks.add(vk)
                            self._input_queue.put(("hotkey", vk))
                        return 1
                    if is_up:
                        self._hook_pressed_vks.discard(vk)
                        return 1

                bound = self._bound_vks
                if self.should_intercept_game_keys and vk in bound:
                    if is_down:
                        if vk not in self._hook_pressed_vks:
                            self._hook_pressed_vks.add(vk)
                            self._input_queue.put(("down", vk))
                        return 1
                    if is_up:
                        if vk in self._hook_pressed_vks:
                            self._hook_pressed_vks.discard(vk)
                            self._input_queue.put(("up", vk))
                        return 1

                if is_up:
                    self._hook_pressed_vks.discard(vk)
            elif not self.window_focused and self._hook_pressed_vks:
                self._hook_pressed_vks.clear()

            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        def _mouse_callback(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0 and self.should_intercept_game_keys:
                ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents

                # 1. Ctrl + Mouse Wheel -> Pinch Zoom
                if w_param == WM_MOUSEWHEEL and self.profile.pinch_zoom_enabled:
                    if user32.GetAsyncKeyState(VK_CONTROL) & 0x8000:
                        delta = ctypes.c_short((ms.mouseData >> 16) & 0xFFFF).value
                        if delta != 0:
                            self._input_queue.put(("pinch", 1 if delta > 0 else -1))
                            return 1

                # 2. FPS Free-Look camera tracking + Left-Click Fire
                if self.free_look_active:
                    if w_param == WM_MOUSEMOVE:
                        cx, cy = self._look_center_screen
                        dx = int(ms.pt.x) - cx
                        dy = int(ms.pt.y) - cy
                        if dx != 0 or dy != 0:
                            self._input_queue.put(("look_delta", dx, dy))
                            user32.SetCursorPos(cx, cy)
                            return 1
                    elif w_param == WM_LBUTTONDOWN and self.profile.free_look.fire_enabled:
                        self._input_queue.put(("fire", 1))
                        return 1
                    elif w_param == WM_LBUTTONUP and self.profile.free_look.fire_enabled:
                        self._input_queue.put(("fire", 0))
                        return 1

            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        self._kbd_proc_ref = HOOKPROC(_kbd_callback)
        self._mouse_proc_ref = HOOKPROC(_mouse_callback)
        kbd_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_proc_ref, None, 0)
        mouse_hook = 0  # Attached ON DEMAND only while FPS Free-Look is actively locked!
        if not kbd_hook:
            return
        try:
            msg = wintypes.MSG()
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_APP_SYNC_MOUSE_HOOK:
                    if self.free_look_active and not mouse_hook:
                        mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc_ref, None, 0)
                    elif not self.free_look_active and mouse_hook:
                        user32.UnhookWindowsHookEx(mouse_hook)
                        mouse_hook = 0
                    continue
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(kbd_hook)
            if mouse_hook:
                user32.UnhookWindowsHookEx(mouse_hook)

    def _input_dispatch_loop(self) -> None:
        while self._running:
            item = self._input_queue.get()
            if item is None or not self._running:
                break
            kind = item[0]
            try:
                if kind == "hotkey":
                    if self._on_global_hotkey:
                        self._on_global_hotkey(vk_to_name(item[1]))
                elif kind == "down":
                    self._handle_key_down(item[1])
                elif kind == "up":
                    self._handle_key_up(item[1])
                elif kind == "pinch":
                    self.trigger_pinch_zoom(zoom_in=(item[1] > 0))
                elif kind == "look_delta":
                    self._handle_free_look_delta(item[1], item[2])
                elif kind == "fire":
                    self._handle_free_look_fire(bool(item[1]))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Key Translation Logic (WASD, Taps, Swipes, MOBA Aim, Macros, FPS Look)
    # ------------------------------------------------------------------

    def _emit_active_keys(self) -> None:
        if not self._on_active_keys_changed:
            return
        with self._lock:
            names = {vk_to_name(vk) for vk in self._pressed_vks}
        self._on_active_keys_changed(names)

    def _handle_key_down(self, vk: int) -> None:
        with self._lock:
            if vk in self._pressed_vks:
                return
            self._pressed_vks.add(vk)
            is_dpad = vk in self._dpad_vks
            taps = list(self._tap_by_vk.get(vk, []))
            swipes = list(self._swipe_by_vk.get(vk, []))
            aims = list(self._aim_by_vk.get(vk, []))
            macros = list(self._macro_by_vk.get(vk, []))
            is_free_look_toggle = self._free_look_vk is not None and vk == self._free_look_vk

        if is_free_look_toggle:
            self.set_free_look_active(not self.free_look_active)

        if is_dpad:
            self._update_dpad_vector()

        for tap in taps:
            if tap.mode == "tap":
                self._press_tap_slot(tap)
            elif tap.mode == "rapid":
                start_loop = False
                gen = 0
                with self._lock:
                    was_active = tap.id in self._rapid_held_ids or tap.id in self._rapid_toggled_ids
                    self._rapid_held_ids.add(tap.id)
                    if not was_active:
                        self._rapid_generations[tap.id] = self._rapid_generations.get(tap.id, 0) + 1
                        gen = self._rapid_generations[tap.id]
                        start_loop = True
                if start_loop:
                    self._fire_rapid_tick(tap.id, gen)
            elif tap.mode == "toggle_rapid":
                start_loop = False
                gen = 0
                with self._lock:
                    if tap.id in self._rapid_toggled_ids:
                        self._rapid_toggled_ids.discard(tap.id)
                        self._rapid_generations[tap.id] = self._rapid_generations.get(tap.id, 0) + 1
                    else:
                        was_active = tap.id in self._rapid_held_ids
                        self._rapid_toggled_ids.add(tap.id)
                        if not was_active:
                            self._rapid_generations[tap.id] = self._rapid_generations.get(tap.id, 0) + 1
                            gen = self._rapid_generations[tap.id]
                            start_loop = True
                    active_copy = set(self._rapid_toggled_ids)
                if start_loop:
                    self._fire_rapid_tick(tap.id, gen)
                if self._on_toggle_state_changed:
                    self._on_toggle_state_changed(active_copy)

        for sw in swipes:
            self.trigger_swipe(sw)

        for aim in aims:
            self._start_aim_skill(aim)

        for mac in macros:
            self.trigger_macro(mac)

        self._emit_active_keys()

    def _handle_key_up(self, vk: int) -> None:
        with self._lock:
            self._pressed_vks.discard(vk)
            is_dpad = vk in self._dpad_vks
            taps = list(self._tap_by_vk.get(vk, []))
            aims = list(self._aim_by_vk.get(vk, []))

        if is_dpad:
            self._update_dpad_vector()

        for tap in taps:
            if tap.mode == "tap":
                self._release_tap_slot(tap.id)
            elif tap.mode == "rapid":
                with self._lock:
                    self._rapid_held_ids.discard(tap.id)
                    if tap.id not in self._rapid_toggled_ids:
                        self._rapid_generations[tap.id] = self._rapid_generations.get(tap.id, 0) + 1

        for aim in aims:
            self._release_aim_skill(aim.id)

        self._emit_active_keys()

    # ------------------------------------------------------------------
    # Basic Tap & D-Pad
    # ------------------------------------------------------------------

    def _alloc_slot(self) -> Optional[int]:
        with self._lock:
            if not self._free_slots:
                return None
            return self._free_slots.pop(0)

    def _free_slot(self, slot: int) -> None:
        with self._lock:
            if slot not in self._free_slots and slot in TAP_SLOTS:
                self._free_slots.append(slot)

    def _press_tap_slot(self, tap: TapMapping) -> None:
        with self._lock:
            if tap.id in self._active_tap_slots or not self._free_slots:
                return
            slot = self._free_slots.pop(0)
            self._active_tap_slots[tap.id] = (slot, tap.nx, tap.ny)
        self._dispatch_touches([(slot, tap.nx, tap.ny, True)])

    def _release_tap_slot(self, tap_id: str) -> None:
        with self._lock:
            info = self._active_tap_slots.pop(tap_id, None)
            if info is None:
                return
            slot, nx, ny = info
            if slot not in self._free_slots:
                self._free_slots.append(slot)
        self._dispatch_touches([(slot, nx, ny, False)])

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
                    self._dispatch_touches([(DPAD_SLOT, lx, ly, False)])
                return

            mag = math.hypot(vx, vy)
            vx /= mag
            vy /= mag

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
            self._dispatch_touches([(DPAD_SLOT, cx, cy, True)])

            def _slide_after_center() -> None:
                with self._lock:
                    if not (self._dpad_active and self._dpad_seq == seq_now):
                        return
                self._dispatch_touches([(DPAD_SLOT, tx, ty, True)])

            self._scheduler.schedule_in(0.012, _slide_after_center)
        else:
            self._dispatch_touches([(DPAD_SLOT, tx, ty, True)])

    def _fire_rapid_tick(self, tap_id: str, generation: int) -> None:
        with self._lock:
            if not self._running or self._rapid_generations.get(tap_id) != generation:
                return
            if tap_id not in self._rapid_held_ids and tap_id not in self._rapid_toggled_ids:
                return
            tap = self._tap_by_id.get(tap_id)
            if tap is None:
                return
            interval = 1.0 / max(1, min(25, tap.cps))
            nx, ny = tap.nx, tap.ny

        if self.grpc.is_connected and not self.edit_mode:
            self._pulse_single_tap(nx, ny)

        self._scheduler.schedule_in(interval, lambda: self._fire_rapid_tick(tap_id, generation))

    def _pulse_single_tap(self, nx: float, ny: float, hold_sec: float = 0.025) -> None:
        slot = self._alloc_slot()
        if slot is None:
            return
        self._dispatch_touches([(slot, nx, ny, True)])

        def _release() -> None:
            self._dispatch_touches([(slot, nx, ny, False)])
            self._free_slot(slot)

        self._scheduler.schedule_in(hold_sec, _release)

    # ------------------------------------------------------------------
    # Pro Gesture 1: Smooth Multi-Step Swipe
    # ------------------------------------------------------------------

    def trigger_swipe(self, sw: SwipeMapping) -> None:
        """Emit an interpolated drag gesture from (x1, y1) -> (x2, y2) via unified scheduler."""
        slot = self._alloc_slot()
        if slot is None:
            return
        steps = max(2, min(24, int(sw.steps)))
        dur_s = max(0.04, min(1.5, sw.duration_ms / 1000.0))
        dt = dur_s / steps

        self._dispatch_touches([(slot, sw.x1, sw.y1, True)])
        for i in range(1, steps + 1):
            t = i / steps
            px = max(0.01, min(0.99, sw.x1 + (sw.x2 - sw.x1) * t))
            py = max(0.01, min(0.99, sw.y1 + (sw.y2 - sw.y1) * t))
            is_last = i == steps

            def _step(x: float = px, y: float = py, final: bool = is_last) -> None:
                self._dispatch_touches([(slot, x, y, True)])
                if final:
                    def _up() -> None:
                        self._dispatch_touches([(slot, x, y, False)])
                        self._free_slot(slot)

                    self._scheduler.schedule_in(0.014, _up)

            self._scheduler.schedule_in(dt * i, _step)

    # ------------------------------------------------------------------
    # Pro Gesture 2: MOBA Directional Skill Aim
    # ------------------------------------------------------------------

    def _compute_aim_target(self, aim: AimSkillMapping) -> Tuple[float, float]:
        """Project mouse cursor direction relative to hero center onto the skill aim ring."""
        rect = self._viewport_rect_provider() if self._viewport_rect_provider else None
        if not rect:
            return aim.nx, aim.ny
        vx, vy, vw, vh = rect
        if vw <= 10 or vh <= 10:
            return aim.nx, aim.ny

        pt = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return aim.nx, aim.ny

        mx = max(0.0, min(1.0, (pt.x - vx) / vw))
        my = max(0.0, min(1.0, (pt.y - vy) / vh))
        dx = mx - aim.center_nx
        dy = my - aim.center_ny
        aspect = max(0.5, self.grpc.display_width / max(1, self.grpc.display_height))
        # Convert to isotropic screen space so circular aim matches screen angle accurately
        dx_iso = dx * aspect
        dist = math.hypot(dx_iso, dy)
        if dist < 0.005:
            return aim.nx, aim.ny
        scale = min(1.0, dist / 0.32)
        ux = (dx_iso / dist) * scale
        uy = (dy / dist) * scale
        tx = max(0.01, min(0.99, aim.nx + (ux * aim.radius) / aspect))
        ty = max(0.01, min(0.99, aim.ny + uy * aim.radius))
        return tx, ty

    def _start_aim_skill(self, aim: AimSkillMapping) -> None:
        with self._lock:
            if aim.id in self._active_aim_slots or not self._free_slots:
                return
            slot = self._free_slots.pop(0)
            self._aim_gen += 1
            gen = self._aim_gen
            self._active_aim_slots[aim.id] = (slot, aim, aim.nx, aim.ny, gen)

        self._dispatch_touches([(slot, aim.nx, aim.ny, True)])
        self._scheduler.schedule_in(0.016, lambda: self._tick_aim_skill(aim.id, gen))

    def _tick_aim_skill(self, aim_id: str, gen: int) -> None:
        with self._lock:
            entry = self._active_aim_slots.get(aim_id)
            if not entry or entry[4] != gen or not self._running:
                return
            slot, aim, _lx, _ly, _g = entry
        tx, ty = self._compute_aim_target(aim)
        with self._lock:
            entry2 = self._active_aim_slots.get(aim_id)
            if not entry2 or entry2[4] != gen:
                return
            self._active_aim_slots[aim_id] = (slot, aim, tx, ty, gen)
        self._dispatch_touches([(slot, tx, ty, True)])
        self._scheduler.schedule_in(0.016, lambda: self._tick_aim_skill(aim_id, gen))

    def _release_aim_skill(self, aim_id: str) -> None:
        with self._lock:
            entry = self._active_aim_slots.pop(aim_id, None)
            if entry is None:
                return
            slot, _aim, lx, ly, _g = entry
            if slot not in self._free_slots:
                self._free_slots.append(slot)
        self._dispatch_touches([(slot, lx, ly, False)])

    # ------------------------------------------------------------------
    # Pro Gesture 3: Multi-Step Macro Combo
    # ------------------------------------------------------------------

    def trigger_macro(self, macro: MacroMapping) -> None:
        """Schedule a timed sequence of taps on the unified scheduler."""
        if not macro.steps:
            return
        with self._lock:
            self._macro_gen += 1
            gen = self._macro_gen

        elapsed = 0.0
        for step in macro.steps:
            delay_s = max(0.0, step.delay_ms / 1000.0)
            hold_s = max(0.015, min(0.8, step.hold_ms / 1000.0))
            nx, ny = step.nx, step.ny

            def _run_step(x: float = nx, y: float = ny, h: float = hold_s, g: int = gen) -> None:
                if not self._running or not self.grpc.is_connected or self.edit_mode:
                    return
                with self._lock:
                    if self._macro_gen < g:
                        return
                self._pulse_single_tap(x, y, hold_sec=h)

            self._scheduler.schedule_in(elapsed, _run_step)
            elapsed += delay_s + hold_s

    # ------------------------------------------------------------------
    # Pro Gesture 4: FPS Mouse Free-Look & Left-Click Fire
    # ------------------------------------------------------------------

    def set_free_look_active(self, active: bool) -> None:
        if active == self.free_look_active:
            return
        if active:
            rect = self._viewport_rect_provider() if self._viewport_rect_provider else None
            if not rect:
                return
            vx, vy, vw, vh = rect
            if vw < 64 or vh < 64:
                return
            self._look_center_screen = (vx + vw // 2, vy + vh // 2)
            fl = self.profile.free_look
            self._look_cur_nx = fl.anchor_nx
            self._look_cur_ny = fl.anchor_ny
            self._look_touch_down = False
            self.free_look_active = True
            user32.SetCursorPos(*self._look_center_screen)
        else:
            self.free_look_active = False
            lifts: List[Tuple[int, float, float, bool]] = []
            if self._look_touch_down:
                self._look_touch_down = False
                lifts.append((LOOK_SLOT, self._look_cur_nx, self._look_cur_ny, False))
            if self._fire_down:
                self._fire_down = False
                fl = self.profile.free_look
                lifts.append((FIRE_SLOT, fl.fire_nx, fl.fire_ny, False))
            if lifts:
                self._dispatch_touches(lifts)

        if self._hook_thread_id:
            user32.PostThreadMessageW(self._hook_thread_id, WM_APP_SYNC_MOUSE_HOOK, 0, 0)
        if self._on_free_look_changed:
            self._on_free_look_changed(self.free_look_active)

    def _handle_free_look_delta(self, dx: int, dy: int) -> None:
        if not self.free_look_active or not self.grpc.is_connected:
            return
        fl = self.profile.free_look
        rect = self._viewport_rect_provider() if self._viewport_rect_provider else None
        vw = rect[2] if rect and rect[2] > 64 else max(640, self.grpc.display_width)
        vh = rect[3] if rect and rect[3] > 64 else max(360, self.grpc.display_height)

        sens = max(0.2, min(4.0, fl.sensitivity))
        step_x = (dx / vw) * 0.9 * sens
        step_y = (dy / vh) * 0.9 * sens

        if not self._look_touch_down:
            self._look_cur_nx = fl.anchor_nx
            self._look_cur_ny = fl.anchor_ny
            self._look_touch_down = True
            self._dispatch_touches([(LOOK_SLOT, self._look_cur_nx, self._look_cur_ny, True)])

        nx = self._look_cur_nx + step_x
        ny = self._look_cur_ny + step_y

        # Seamless camera wrap when virtual finger nears screen edges
        if nx < 0.08 or nx > 0.94 or ny < 0.08 or ny > 0.92:
            self._dispatch_touches([(LOOK_SLOT, self._look_cur_nx, self._look_cur_ny, False)])
            self._look_cur_nx = max(0.15, min(0.85, fl.anchor_nx + step_x))
            self._look_cur_ny = max(0.15, min(0.85, fl.anchor_ny + step_y))
            self._dispatch_touches([(LOOK_SLOT, fl.anchor_nx, fl.anchor_ny, True)])
            self._dispatch_touches([(LOOK_SLOT, self._look_cur_nx, self._look_cur_ny, True)])
        else:
            self._look_cur_nx = nx
            self._look_cur_ny = ny
            self._dispatch_touches([(LOOK_SLOT, nx, ny, True)])

    def _handle_free_look_fire(self, down: bool) -> None:
        fl = self.profile.free_look
        if down == self._fire_down:
            return
        self._fire_down = down
        self._dispatch_touches([(FIRE_SLOT, fl.fire_nx, fl.fire_ny, down)])

    # ------------------------------------------------------------------
    # Pro Gesture 5: Two-Finger Pinch Zoom (Ctrl + Mouse Wheel)
    # ------------------------------------------------------------------

    def trigger_pinch_zoom(self, zoom_in: bool) -> None:
        """Emit a smooth 2-finger pinch-out (zoom_in=True) or pinch-in (zoom_in=False)."""
        if self._pinch_busy or not self.grpc.is_connected:
            return
        self._pinch_busy = True
        cx, cy = 0.50, 0.50
        start_r = 0.08 if zoom_in else 0.24
        end_r = 0.24 if zoom_in else 0.08
        steps = 5
        dt = 0.018

        self._dispatch_touches([
            (PINCH_SLOT_A, cx - start_r, cy, True),
            (PINCH_SLOT_B, cx + start_r, cy, True),
        ])
        for i in range(1, steps + 1):
            r = start_r + (end_r - start_r) * (i / steps)
            is_last = i == steps

            def _step(rad: float = r, final: bool = is_last) -> None:
                self._dispatch_touches([
                    (PINCH_SLOT_A, cx - rad, cy, True),
                    (PINCH_SLOT_B, cx + rad, cy, True),
                ])
                if final:
                    def _up() -> None:
                        self._dispatch_touches([
                            (PINCH_SLOT_A, cx - rad, cy, False),
                            (PINCH_SLOT_B, cx + rad, cy, False),
                        ])
                        self._pinch_busy = False

                    self._scheduler.schedule_in(0.015, _up)

            self._scheduler.schedule_in(dt * i, _step)

    # ------------------------------------------------------------------
    # Cleanup / Release All Touches
    # ------------------------------------------------------------------

    def release_held_keys_only(self) -> None:
        """Release held WASD, taps, and MOBA aims (keep AFK toggle_rapid active if desired)."""
        touches_to_lift: List[Tuple[int, float, float, bool]] = []
        with self._lock:
            self._pressed_vks.clear()
            for tid in list(self._rapid_held_ids):
                if tid not in self._rapid_toggled_ids:
                    self._rapid_generations[tid] = self._rapid_generations.get(tid, 0) + 1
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
            for _, (slot, _aim, lx, ly, _g) in list(self._active_aim_slots.items()):
                touches_to_lift.append((slot, lx, ly, False))
                if slot not in self._free_slots:
                    self._free_slots.append(slot)
            self._active_aim_slots.clear()

        if touches_to_lift:
            self._dispatch_touches(touches_to_lift)
        self._emit_active_keys()

    def release_all_touches(self) -> None:
        """Stop all held touches, Free-Look, macros, and active AFK auto-clickers."""
        if self.free_look_active:
            self.set_free_look_active(False)
        with self._lock:
            had_toggles = bool(self._rapid_toggled_ids)
            for tid in list(self._rapid_toggled_ids):
                self._rapid_generations[tid] = self._rapid_generations.get(tid, 0) + 1
            self._rapid_toggled_ids.clear()
            self._macro_gen += 1
        self.release_held_keys_only()
        if had_toggles and self._on_toggle_state_changed:
            self._on_toggle_state_changed(set())
