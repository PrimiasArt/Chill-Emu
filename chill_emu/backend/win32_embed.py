"""Win32 window discovery, stock toolbar hiding, borderless embedding, and process metrics."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import time
from typing import Dict, List, Optional, Set, Tuple


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
psapi = ctypes.windll.psapi

# Win32 Window Constants
GWL_STYLE = -16
GWL_EXSTYLE = -20

WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_CLIPSIBLINGS = 0x04000000
WS_CLIPCHILDREN = 0x02000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_SYSMENU = 0x00080000
WS_BORDER = 0x00800000
WS_DLGFRAME = 0x00400000
WS_EX_APPWINDOW = 0x00040000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOW = 5
SW_RESTORE = 9

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_NOCOPYBITS = 0x0100
LWA_ALPHA = 0x00000002

TH32CS_SNAPPROCESS = 0x00000002

# Process priority & query flags
PROCESS_SET_INFORMATION = 0x0200
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_VM_READ = 0x0010
NORMAL_PRIORITY_CLASS = 0x00000020
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

# 64-bit safe GetWindowLongPtrW / SetWindowLongPtrW
GetWindowLongPtrW = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
GetWindowLongPtrW.restype = ctypes.c_ssize_t

SetWindowLongPtrW = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
SetWindowLongPtrW.restype = ctypes.c_ssize_t


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def get_host_memory_mb() -> Tuple[int, int]:
    """Return (total_phys_mb, avail_phys_mb) of the Windows host via GlobalMemoryStatusEx."""
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        total_mb = int(stat.ullTotalPhys // (1024 * 1024))
        avail_mb = int(stat.ullAvailPhys // (1024 * 1024))
        return max(1024, total_mb), max(256, avail_mb)
    return 8192, 4096


@dataclass
class EmulatorWindows:
    """Discovered Win32 handles for a running QEMU Android Emulator."""

    main_hwnd: int
    tool_hwnds: List[int]
    qemu_pids: Set[int]


def is_window_valid(hwnd: int) -> bool:
    return bool(hwnd and user32.IsWindow(hwnd))


def get_process_tree_pids(root_pid: int) -> Set[int]:
    """Return root_pid and all descendant PIDs (e.g. qemu-system-x86_64.exe)."""
    pids: Set[int] = {root_pid}
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value:
        return pids
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        children_map: Dict[int, List[int]] = {}
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                children_map.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
        stack = [root_pid]
        while stack:
            cur = stack.pop()
            for child in children_map.get(cur, []):
                if child not in pids:
                    pids.add(child)
                    stack.append(child)
    finally:
        kernel32.CloseHandle(snap)
    return pids


def get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def get_window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def get_client_size(hwnd: int) -> Tuple[int, int]:
    """Return physical Win32 client (width, height) of hwnd, immune to Qt logical DPI mismatch."""
    rect = wintypes.RECT()
    if hwnd and user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return max(1, rect.right - rect.left), max(1, rect.bottom - rect.top)
    return 0, 0


def find_emulator_windows(
    root_pid: int,
    console_port: int,
    cached_pids: Optional[Set[int]] = None,
) -> Optional[EmulatorWindows]:
    """Find the main Android Emulator render window and any stock floating Qt toolbars."""
    pids = cached_pids if cached_pids is not None else get_process_tree_pids(root_pid)
    port_tag = f":{console_port}"

    main_candidates: List[Tuple[int, int]] = []
    tool_hwnds: List[int] = []

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        proc_id = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        title = get_window_title(hwnd)
        cls = get_window_class(hwnd)

        belongs = proc_id.value in pids or (port_tag in title and "Android Emulator" in title)
        if not belongs:
            return True

        if not user32.IsWindowVisible(hwnd) and "Android Emulator" not in title:
            return True

        left, top, w, h = get_window_rect(hwnd)
        if "Extended controls" in title or "Warnings" in title or "Dialog" in cls:
            return True
        # Stock floating side toolbar is titled "Emulator" or uses ToolSaveBits class
        if title == "Emulator" or "Tool" in cls or (0 < w < 120 and h > 150):
            tool_hwnds.append(hwnd)
        elif "Android Emulator" in title or ("Qt" in cls and w >= 200 and h >= 200):
            score = (1000000 if port_tag in title else 0) + (w * h)
            main_candidates.append((score, hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
    main_candidates.sort(reverse=True)
    best_main = main_candidates[0][1] if main_candidates else 0
    return EmulatorWindows(
        main_hwnd=best_main,
        tool_hwnds=tool_hwnds,
        qemu_pids=pids,
    )


def find_stock_toolbars_for_pids(pids: Set[int], exclude_hwnd: int = 0) -> List[int]:
    """Lightweight scan for stray stock floating toolbars without snapshotting all OS processes."""
    if not pids:
        return []
    tool_hwnds: List[int] = []

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if hwnd == exclude_hwnd or not user32.IsWindowVisible(hwnd):
            return True
        proc_id = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value not in pids:
            return True
        _left, _top, w, h = get_window_rect(hwnd)
        title = get_window_title(hwnd)
        cls = get_window_class(hwnd)
        if "Extended controls" in title or "Warnings" in title or "Dialog" in cls:
            return True
        if title == "Emulator" or "Tool" in cls or (0 < w < 120 and h > 150):
            tool_hwnds.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
    return tool_hwnds


def hide_stock_toolbars(tool_hwnds: List[int]) -> None:
    """Hide the stock floating Qt toolbar with plain ShowWindow(SW_HIDE).

    IMPORTANT: Never move it off-screen / force WS_EX_LAYERED on it. A *visible* toolbar is
    continuously re-docked by Qt next to the (now embedded) main window, which makes Qt
    re-layout the main window + its modal dialogs every frame -> screen flicker and a
    'Compatibility Warnings' popup that keeps jumping around the desktop. Forcing
    WS_EX_LAYERED on Qt's own translucent popups also spams UpdateLayeredWindowIndirect errors.
    """
    for hwnd in tool_hwnds:
        if user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, SW_HIDE)


_EMU_POPUP_TITLES = ("Compatibility Warnings",)


def dismiss_emulator_popups(pids: Set[int]) -> int:
    """Auto-close blocking stock emulator info popups (e.g. 16GB RAM 'Compatibility Warnings')."""
    if not pids:
        return 0
    targets: List[int] = []

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        proc_id = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value in pids and get_window_title(hwnd) in _EMU_POPUP_TITLES:
            targets.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
    for hwnd in targets:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE -> QMessageBox closes like pressing OK
    return len(targets)


def make_window_frameless_owned(emu_hwnd: int, owner_hwnd: int) -> None:
    """Strip borders/taskbar icon from emulator HWND."""
    style = GetWindowLongPtrW(emu_hwnd, GWL_STYLE)
    style &= ~(
        WS_CAPTION
        | WS_THICKFRAME
        | WS_MINIMIZEBOX
        | WS_MAXIMIZEBOX
        | WS_SYSMENU
        | WS_BORDER
        | WS_DLGFRAME
    )
    SetWindowLongPtrW(emu_hwnd, GWL_STYLE, style)

    ex_style = GetWindowLongPtrW(emu_hwnd, GWL_EXSTYLE)
    ex_style &= ~WS_EX_APPWINDOW
    ex_style |= WS_EX_TOOLWINDOW
    SetWindowLongPtrW(emu_hwnd, GWL_EXSTYLE, ex_style)

    SetWindowLongPtrW(emu_hwnd, -8, owner_hwnd)
    user32.SetWindowPos(
        emu_hwnd,
        0,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


def embed_window_as_child(emu_hwnd: int, container_hwnd: int, width: int, height: int) -> None:
    """Embed emulator HWND inside container_hwnd with WS_CLIPCHILDREN to prevent background flicker."""
    # Ensure container & top-level root clip children so Qt never blits over Vulkan/OpenGL frames
    for target_hwnd in (container_hwnd, user32.GetAncestor(container_hwnd, 2)):
        if target_hwnd and user32.IsWindow(target_hwnd):
            c_style = GetWindowLongPtrW(target_hwnd, GWL_STYLE)
            if not (c_style & WS_CLIPCHILDREN):
                SetWindowLongPtrW(target_hwnd, GWL_STYLE, c_style | WS_CLIPCHILDREN | WS_CLIPSIBLINGS)

    user32.ShowWindow(emu_hwnd, SW_RESTORE)
    style = GetWindowLongPtrW(emu_hwnd, GWL_STYLE)
    style &= ~(
        WS_POPUP
        | WS_CAPTION
        | WS_THICKFRAME
        | WS_MINIMIZEBOX
        | WS_MAXIMIZEBOX
        | WS_SYSMENU
        | WS_BORDER
        | WS_DLGFRAME
    )
    style |= WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS | WS_CLIPCHILDREN
    SetWindowLongPtrW(emu_hwnd, GWL_STYLE, style)

    ex_style = GetWindowLongPtrW(emu_hwnd, GWL_EXSTYLE)
    ex_style &= ~WS_EX_APPWINDOW
    ex_style |= WS_EX_TOOLWINDOW
    SetWindowLongPtrW(emu_hwnd, GWL_EXSTYLE, ex_style)

    user32.SetParent(emu_hwnd, container_hwnd)
    emu_tid = user32.GetWindowThreadProcessId(emu_hwnd, None)
    host_tid = kernel32.GetCurrentThreadId()
    if emu_tid and host_tid and emu_tid != host_tid:
        user32.AttachThreadInput(host_tid, emu_tid, True)

    cw, ch = get_client_size(container_hwnd)
    w = max(64, cw if cw > 0 else int(width))
    h = max(64, ch if ch > 0 else int(height))
    user32.SetWindowPos(
        emu_hwnd,
        0,
        0,
        0,
        w,
        h,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
    )


def detach_embedded_window(emu_hwnd: int, send_close: bool = False) -> bool:
    """Detach embedded child window before parent closes; optionally post WM_CLOSE for clean Quickboot save."""
    if not emu_hwnd or not user32.IsWindow(emu_hwnd):
        return False
    emu_tid = user32.GetWindowThreadProcessId(emu_hwnd, None)
    host_tid = kernel32.GetCurrentThreadId()
    if emu_tid and host_tid and emu_tid != host_tid:
        user32.AttachThreadInput(host_tid, emu_tid, False)
    # Hide first so the GPU surface never flashes on the desktop during Quickboot save
    user32.ShowWindow(emu_hwnd, SW_HIDE)
    user32.SetParent(emu_hwnd, 0)
    style = GetWindowLongPtrW(emu_hwnd, GWL_STYLE)
    style &= ~WS_CHILD
    style |= WS_POPUP
    SetWindowLongPtrW(emu_hwnd, GWL_STYLE, style)
    user32.SetWindowPos(
        emu_hwnd,
        0,
        -32000,
        -32000,
        0,
        0,
        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )
    if send_close:
        WM_CLOSE = 0x0010
        return bool(user32.PostMessageW(emu_hwnd, WM_CLOSE, 0, 0))
    return True


def resize_embedded_window(
    emu_hwnd: int,
    width: int,
    height: int,
    container_hwnd: int = 0,
) -> None:
    """Resize embedded emulator window using physical Win32 client dimensions (zero SWP_FRAMECHANGED spam)."""
    if not emu_hwnd or not user32.IsWindow(emu_hwnd):
        return
    parent = container_hwnd or user32.GetParent(emu_hwnd)
    cw, ch = get_client_size(parent) if parent else (0, 0)
    w = max(64, cw if cw > 0 else int(width))
    h = max(64, ch if ch > 0 else int(height))
    _, _, cur_w, cur_h = get_window_rect(emu_hwnd)
    if abs(cur_w - w) <= 1 and abs(cur_h - h) <= 1:
        return
    user32.SetWindowPos(
        emu_hwnd,
        0,
        0,
        0,
        w,
        h,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOCOPYBITS,
    )


def ensure_embedded_geometry(emu_hwnd: int, container_hwnd: int, width: int, height: int) -> None:
    """Keep embedded QEMU window locked to exact physical client rect of container_hwnd."""
    if not emu_hwnd or not user32.IsWindow(emu_hwnd):
        return
    if user32.GetParent(emu_hwnd) != container_hwnd:
        embed_window_as_child(emu_hwnd, container_hwnd, width, height)
        return
    cw, ch = get_client_size(container_hwnd)
    w = max(64, cw if cw > 0 else int(width))
    h = max(64, ch if ch > 0 else int(height))
    p_left, p_top, _, _ = get_window_rect(container_hwnd)
    c_left, c_top, c_w, c_h = get_window_rect(emu_hwnd)
    if abs(c_w - w) > 2 or abs(c_h - h) > 2 or abs(c_left - p_left) > 3 or abs(c_top - p_top) > 3:
        user32.SetWindowPos(
            emu_hwnd,
            0,
            0,
            0,
            w,
            h,
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOCOPYBITS,
        )


def set_overlay_click_through(overlay_hwnd: int, click_through: bool) -> None:
    """Toggle WS_EX_TRANSPARENT | WS_EX_LAYERED on the HUD overlay window."""
    if not overlay_hwnd or not user32.IsWindow(overlay_hwnd):
        return
    ex = GetWindowLongPtrW(overlay_hwnd, GWL_EXSTYLE)
    ex |= WS_EX_LAYERED | WS_EX_TOOLWINDOW
    if click_through:
        ex |= WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
    else:
        ex &= ~(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
    SetWindowLongPtrW(overlay_hwnd, GWL_EXSTYLE, ex)
    user32.SetWindowPos(
        overlay_hwnd,
        0,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


def is_our_window_foreground(allowed_hwnds: Set[int], allowed_pids: Set[int]) -> bool:
    """Return True if the active Windows foreground window belongs to Chill Emu or its embedded QEMU."""
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    if fg in allowed_hwnds:
        return True
    GA_ROOT = 2
    root = user32.GetAncestor(fg, GA_ROOT)
    if root and root in allowed_hwnds:
        return True
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    return pid.value in allowed_pids


def set_process_tree_priority(pids: Set[int], low: bool) -> None:
    """Switch emulator process tree priority between BELOW_NORMAL (hidden Eco) and NORMAL."""
    priority = BELOW_NORMAL_PRIORITY_CLASS if low else NORMAL_PRIORITY_CLASS
    for pid in pids:
        hproc = kernel32.OpenProcess(PROCESS_SET_INFORMATION, False, int(pid))
        if hproc:
            try:
                kernel32.SetPriorityClass(hproc, priority)
            finally:
                kernel32.CloseHandle(hproc)


class ProcessMetricsSampler:
    """Zero-dependency Win32 sampler for emulator CPU% and RAM (Working Set MB)."""

    def __init__(self) -> None:
        self._last_wall: float = 0.0
        self._last_cpu_sec: float = 0.0
        self._cpu_count: int = max(1, os.cpu_count() or 1)

    def reset(self) -> None:
        self._last_wall = 0.0
        self._last_cpu_sec = 0.0

    @staticmethod
    def _filetime_to_sec(ft: wintypes.FILETIME) -> float:
        raw = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
        return raw * 1e-7

    def sample(self, pids: Set[int]) -> Tuple[float, float]:
        """Return (cpu_percent, ram_mb) aggregated across the emulator process tree."""
        if not pids:
            return 0.0, 0.0

        total_mem_bytes = 0
        total_cpu_sec = 0.0
        access = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ

        for pid in pids:
            hproc = kernel32.OpenProcess(access, False, int(pid))
            if not hproc:
                continue
            try:
                pmc = PROCESS_MEMORY_COUNTERS()
                pmc.cb = ctypes.sizeof(pmc)
                if psapi.GetProcessMemoryInfo(hproc, ctypes.byref(pmc), pmc.cb):
                    total_mem_bytes += int(pmc.WorkingSetSize)

                c_t = wintypes.FILETIME()
                e_t = wintypes.FILETIME()
                k_t = wintypes.FILETIME()
                u_t = wintypes.FILETIME()
                if kernel32.GetProcessTimes(
                    hproc,
                    ctypes.byref(c_t),
                    ctypes.byref(e_t),
                    ctypes.byref(k_t),
                    ctypes.byref(u_t),
                ):
                    total_cpu_sec += self._filetime_to_sec(k_t) + self._filetime_to_sec(u_t)
            finally:
                kernel32.CloseHandle(hproc)

        now = time.monotonic()
        cpu_pct = 0.0
        if self._last_wall > 0.0:
            dt = now - self._last_wall
            dcpu = total_cpu_sec - self._last_cpu_sec
            if dt > 0.05 and dcpu >= 0.0:
                cpu_pct = min(100.0, (dcpu / (dt * self._cpu_count)) * 100.0)
        self._last_wall = now
        self._last_cpu_sec = total_cpu_sec
        return cpu_pct, total_mem_bytes / (1024.0 * 1024.0)
