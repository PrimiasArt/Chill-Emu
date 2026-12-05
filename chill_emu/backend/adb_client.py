"""Zero-process-spawn ADB TCP protocol client.

Communicates directly with the local ADB server (127.0.0.1:5037) using stateless
`shell:<cmd>` streams (no interactive PTY echo, zero stream desynchronization,
and zero adb.exe subprocess spawns per poll).
"""

from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import time
from typing import Optional


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _encode_adb_packet(payload: str) -> bytes:
    raw = payload.encode("utf-8")
    return f"{len(raw):04x}".encode("ascii") + raw


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("ADB socket closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


def _send_and_check_okay(sock: socket.socket, payload: str) -> None:
    sock.sendall(_encode_adb_packet(payload))
    status = _recv_exact(sock, 4)
    if status == b"OKAY":
        return
    if status == b"FAIL":
        err_len = int(_recv_exact(sock, 4).decode("ascii"), 16)
        err_msg = _recv_exact(sock, err_len).decode("utf-8", errors="replace")
        raise RuntimeError(f"ADB FAIL: {err_msg}")
    raise RuntimeError(f"Unexpected ADB status: {status!r}")


class AdbClient:
    """Deterministic, zero-spawn ADB TCP client using non-PTY `shell:<command>`."""

    def __init__(self, adb_exe: Optional[Path] = None, host: str = "127.0.0.1", port: int = 5037) -> None:
        self.adb_exe = adb_exe
        self.host = host
        self.port = port
        self._last_server_start: float = 0.0

    def ensure_server(self) -> bool:
        """Ensure ADB daemon is listening on 127.0.0.1:5037."""
        try:
            with socket.create_connection((self.host, self.port), timeout=0.5):
                return True
        except OSError:
            pass

        now = time.monotonic()
        if now - self._last_server_start < 5.0:
            return False
        self._last_server_start = now
        if self.adb_exe and self.adb_exe.exists():
            try:
                subprocess.run(
                    [str(self.adb_exe), "start-server"],
                    capture_output=True,
                    timeout=5.0,
                    creationflags=CREATE_NO_WINDOW,
                )
                return True
            except Exception:
                return False
        return False

    def shell_oneshot(self, serial: str, command: str, timeout: float = 2.0) -> Optional[str]:
        """Run a non-interactive ADB shell command over loopback TCP (<1ms overhead, no PTY echo)."""
        for attempt in range(2):
            sock: Optional[socket.socket] = None
            try:
                sock = socket.create_connection((self.host, self.port), timeout=timeout)
                sock.settimeout(timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                _send_and_check_okay(sock, f"host:transport:{serial}")
                _send_and_check_okay(sock, f"shell:{command}")
                chunks = []
                while True:
                    data = sock.recv(16384)
                    if not data:
                        break
                    chunks.append(data)
                return b"".join(chunks).decode("utf-8", errors="replace")
            except ConnectionRefusedError:
                if attempt == 0 and self.ensure_server():
                    continue
                return None
            except Exception:
                return None
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
        return None

    def shell_persistent(self, serial: str, command: str, timeout: float = 2.0) -> Optional[str]:
        """Alias to deterministic non-PTY TCP shell_oneshot (avoids Android TTY echo desync)."""
        return self.shell_oneshot(serial, command, timeout=timeout)

    def close_serial(self, _serial: str) -> None:
        pass

    def close_all(self) -> None:
        pass
