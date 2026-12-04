"""Win32 window discovery, stock toolbar hiding, and borderless viewport embedding."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from typing import List, Optional, Set


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Win32 Constants
GWL_STYLE = -16
GWL_EXSTYLE = -20

WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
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

TH32CS_SNAPPROCESS = 0x00000002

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


@dataclass
class EmulatorWindows:
    """Discovered Win32 handles for a running QEMU Android Emulator."""

    main_hwnd: int
    tool_hwnds: List[int]
    qemu_pids: Set[int]


def get_process_tree_pids(root_pid: int) -> Set[int]:
    """Return root_pid and all descendant PIDs (e.g. qemu-system-x86_64.exe)."""
    pids: Set[int] = {root_pid}
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value:
        return pids
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        children_map = {}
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


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def find_emulator_windows(root_pid: int, console_port: int) -> Optional[EmulatorWindows]:
    """Find the main Android Emulator render window and any stock floating Qt toolbars."""
    pids = get_process_tree_pids(root_pid)
    port_tag = f":{console_port}"

    main_candidates: List[tuple[int, int]] = []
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

        _, _, w, h = get_window_rect(hwnd)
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


def hide_stock_toolbars(tool_hwnds: List[int]) -> None:
    """Hide Android Studio/Emulator's stock grey side toolbar window."""
    for hwnd in tool_hwnds:
        if user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, SW_HIDE)


def make_window_frameless_owned(emu_hwnd: int, owner_hwnd: int) -> None:
    """Strip borders/taskbar icon from emulator HWND so it docks seamlessly inside Chill Emu.

    Wait: Why support BOTH native SetParent(WS_CHILD) and frameless owned docking?
    Let's provide embed_as_child() as primary and keep clean style helpers!
    """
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

    # Set GWLP_HWNDPARENT (-8) for owned top-level z-order without breaking Qt global mouse coords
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
    """Embed emulator HWND directly inside a Chill Emu container HWND."""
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
    style |= WS_CHILD | WS_VISIBLE
    SetWindowLongPtrW(emu_hwnd, GWL_STYLE, style)

    ex_style = GetWindowLongPtrW(emu_hwnd, GWL_EXSTYLE)
    ex_style &= ~WS_EX_APPWINDOW
    ex_style |= WS_EX_TOOLWINDOW
    SetWindowLongPtrW(emu_hwnd, GWL_EXSTYLE, ex_style)

    user32.SetParent(emu_hwnd, container_hwnd)
    # Attach input threads so clicking inside embedded QEMU gives it native Win32 keyboard focus (for Play Store typing!)
    emu_tid = user32.GetWindowThreadProcessId(emu_hwnd, None)
    host_tid = kernel32.GetCurrentThreadId()
    if emu_tid and host_tid and emu_tid != host_tid:
        user32.AttachThreadInput(host_tid, emu_tid, True)
    resize_embedded_window(emu_hwnd, width, height)


def detach_embedded_window(emu_hwnd: int) -> None:
    """Detach embedded child window before parent closes so QEMU can shut down cleanly."""
    if not emu_hwnd or not user32.IsWindow(emu_hwnd):
        return
    emu_tid = user32.GetWindowThreadProcessId(emu_hwnd, None)
    host_tid = kernel32.GetCurrentThreadId()
    if emu_tid and host_tid and emu_tid != host_tid:
        user32.AttachThreadInput(host_tid, emu_tid, False)
    user32.ShowWindow(emu_hwnd, SW_HIDE)
    user32.SetParent(emu_hwnd, 0)


def resize_embedded_window(emu_hwnd: int, width: int, height: int) -> None:
    """Resize embedded emulator window to exact container dimensions."""
    if not emu_hwnd or not user32.IsWindow(emu_hwnd):
        return
    w = max(64, int(width))
    h = max(64, int(height))
    user32.MoveWindow(emu_hwnd, 0, 0, w, h, True)
    user32.SetWindowPos(
        emu_hwnd,
        0,
        0,
        0,
        w,
        h,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
    )


def ensure_embedded_geometry(emu_hwnd: int, container_hwnd: int, width: int, height: int) -> None:
    """Keep embedded QEMU window locked to (0, 0, width, height) even if QEMU resizes itself on boot."""
    if not emu_hwnd or not user32.IsWindow(emu_hwnd):
        return
    if user32.GetParent(emu_hwnd) != container_hwnd:
        embed_window_as_child(emu_hwnd, container_hwnd, width, height)
        return
    p_left, p_top, _, _ = get_window_rect(container_hwnd)
    c_left, c_top, c_w, c_h = get_window_rect(emu_hwnd)
    w = max(64, int(width))
    h = max(64, int(height))
    if abs(c_w - w) > 1 or abs(c_h - h) > 1 or abs(c_left - p_left) > 2 or abs(c_top - p_top) > 2:
        user32.MoveWindow(emu_hwnd, 0, 0, w, h, True)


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
    # Check ancestor root window
    GA_ROOT = 2
    root = user32.GetAncestor(fg, GA_ROOT)
    if root and root in allowed_hwnds:
        return True
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
    return pid.value in allowed_pids
