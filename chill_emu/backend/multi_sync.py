"""Zero-dependency Localhost Multi-Instance Touch & Hardware-Key Synchronizer."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import socket
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from chill_emu.config import DATA_DIR, ensure_dirs


REGISTRY_FILE = DATA_DIR / "active_instances.json"
_SYNC_BASE_PORT = 19554
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = ctypes.c_ulong(0)
            if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == _STILL_ACTIVE
            return True
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class MultiInstanceSyncBus:
    """Broadcasts/receives normalized multi-touch and HW-key events across local Chill Emu windows.

    Modes:
        - "off":    no broadcasting, ignores incoming packets
        - "master": broadcasts local touch & HW-key inputs to all listening peer instances
        - "slave":  listens on localhost UDP and replays touches/keys onto local gRPC client
    """

    def __init__(
        self,
        avd_name: str,
        console_port: int,
        on_remote_touches: Optional[Callable[[List[Tuple[int, float, float, bool]]], None]] = None,
        on_remote_key: Optional[Callable[[str], None]] = None,
        registry_path: Optional[Path] = None,
    ) -> None:
        self.avd_name = avd_name
        self.console_port = console_port
        self.pid = os.getpid()
        self._on_remote_touches = on_remote_touches
        self._on_remote_key = on_remote_key
        self._registry_path = registry_path or REGISTRY_FILE

        self.mode: str = "off"  # "off" | "master" | "slave"
        self.sync_port: int = 0
        self._sock: Optional[socket.socket] = None
        self._running = False
        self._recv_thread: Optional[threading.Thread] = None
        self._peer_cache: List[int] = []
        self._peer_cache_ts: float = 0.0
        self._lock = threading.Lock()

    def start(self) -> int:
        if self._running:
            return self.sync_port
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Try deterministic port from console_port first, fall back to OS ephemeral port
        preferred = _SYNC_BASE_PORT + max(0, (self.console_port - 5554) // 2)
        try:
            sock.bind(("127.0.0.1", preferred))
        except OSError:
            sock.bind(("127.0.0.1", 0))
        sock.settimeout(0.25)
        self._sock = sock
        self.sync_port = sock.getsockname()[1]
        self._running = True
        self._register_self()

        self._recv_thread = threading.Thread(
            target=self._recv_loop, name=f"ChillEmu-Sync-{self.sync_port}", daemon=True
        )
        self._recv_thread.start()
        return self.sync_port

    def stop(self) -> None:
        self._running = False
        self.mode = "off"
        self._unregister_self()
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def set_mode(self, mode: str) -> None:
        if mode not in ("off", "master", "slave"):
            return
        self.mode = mode
        if self._running:
            self._register_self()
            self._peer_cache_ts = 0.0  # Force immediate peer refresh

    def active_peer_count(self) -> int:
        return len(self._get_slave_ports(force=True))

    def broadcast_touches(self, touches: List[Tuple[int, float, float, bool]]) -> None:
        if self.mode != "master" or not self._running or self._sock is None or not touches:
            return
        ports = self._get_slave_ports()
        if not ports:
            return
        payload = json.dumps(
            {"t": "touch", "src": self._entry_key(), "pts": touches},
            separators=(",", ":"),
        ).encode("utf-8")
        for port in ports:
            try:
                self._sock.sendto(payload, ("127.0.0.1", port))
            except OSError:
                pass

    def broadcast_hw_key(self, w3c_key: str) -> None:
        if self.mode != "master" or not self._running or self._sock is None or not w3c_key:
            return
        ports = self._get_slave_ports()
        if not ports:
            return
        payload = json.dumps(
            {"t": "key", "src": self._entry_key(), "k": w3c_key},
            separators=(",", ":"),
        ).encode("utf-8")
        for port in ports:
            try:
                self._sock.sendto(payload, ("127.0.0.1", port))
            except OSError:
                pass

    def _recv_loop(self) -> None:
        while self._running and self._sock is not None:
            try:
                data, _addr = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if self.mode != "slave":
                continue
            try:
                msg = json.loads(data.decode("utf-8"))
                if msg.get("src") == self._entry_key():
                    continue
                kind = msg.get("t")
                if kind == "touch" and self._on_remote_touches:
                    raw_pts = msg.get("pts", [])
                    pts = [(int(s), float(x), float(y), bool(d)) for s, x, y, d in raw_pts]
                    if pts:
                        self._on_remote_touches(pts)
                elif kind == "key" and self._on_remote_key:
                    k = str(msg.get("k", ""))
                    if k:
                        self._on_remote_key(k)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Shared Local Peer Registry
    # ------------------------------------------------------------------

    def _read_registry(self) -> Dict[str, Dict]:
        if not self._registry_path.exists():
            return {}
        try:
            raw = json.loads(self._registry_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return {}
            # Prune stale/dead PIDs automatically
            alive: Dict[str, Dict] = {}
            for key, entry in raw.items():
                if isinstance(entry, dict) and _is_pid_alive(int(entry.get("pid", 0))):
                    alive[key] = entry
            return alive
        except Exception:
            return {}

    def _write_registry(self, data: Dict[str, Dict]) -> None:
        try:
            ensure_dirs()
            self._registry_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._registry_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(self._registry_path)
        except OSError:
            pass

    def _entry_key(self) -> str:
        return f"{self.pid}:{self.sync_port}"

    def _register_self(self) -> None:
        with self._lock:
            reg = self._read_registry()
            reg[self._entry_key()] = {
                "pid": self.pid,
                "avd": self.avd_name,
                "console_port": self.console_port,
                "sync_port": self.sync_port,
                "mode": self.mode,
                "ts": time.time(),
            }
            self._write_registry(reg)

    def _unregister_self(self) -> None:
        with self._lock:
            reg = self._read_registry()
            if reg.pop(self._entry_key(), None) is not None:
                self._write_registry(reg)

    def _get_slave_ports(self, force: bool = False) -> List[int]:
        now = time.monotonic()
        if not force and (now - self._peer_cache_ts) < 1.5:
            return self._peer_cache
        reg = self._read_registry()
        ports = [
            int(e["sync_port"])
            for k, e in reg.items()
            if k != self._entry_key() and e.get("mode") == "slave" and int(e.get("sync_port", 0)) > 0
        ]
        self._peer_cache = ports
        self._peer_cache_ts = now
        return ports
