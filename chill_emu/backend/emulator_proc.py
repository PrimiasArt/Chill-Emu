"""Android QEMU Emulator process launcher and multi-instance port allocator."""

from __future__ import annotations

import os
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from chill_emu.backend.sdk_manager import AvdInfo
from chill_emu.config import InstanceOverrides


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _is_tcp_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def allocate_emulator_ports() -> Tuple[int, int]:
    """Find a free (console_port, grpc_port) pair for Multi-Instance execution.

    Android Emulator console ports must be even integers in [5554..5680],
    with console_port + 1 reserved for ADB.
    """
    for idx in range(32):
        console_port = 5554 + idx * 2
        adb_port = console_port + 1
        grpc_port = 8554 + idx * 2
        if (
            _is_tcp_port_free(console_port)
            and _is_tcp_port_free(adb_port)
            and _is_tcp_port_free(grpc_port)
        ):
            return console_port, grpc_port
    raise RuntimeError("Không tìm thấy cổng trống cho máy ảo (5554..5618).")


@dataclass
class RunningEmulator:
    """Metadata and process handle for an active emulator session."""

    avd: AvdInfo
    process: subprocess.Popen
    console_port: int
    grpc_port: int

    @property
    def adb_serial(self) -> str:
        return f"emulator-{self.console_port}"

    def is_alive(self) -> bool:
        return self.process.poll() is None


class EmulatorLauncher:
    """Starts and stops the Android Emulator engine with gaming-tuned flags."""

    def __init__(self, sdk_path: Path) -> None:
        self.sdk_path = sdk_path
        self.emulator_exe = sdk_path / "emulator" / "emulator.exe"

    def start(
        self,
        avd: AvdInfo,
        overrides: InstanceOverrides,
        cold_boot: bool = False,
    ) -> RunningEmulator:
        """Spawn emulator.exe configured for frameless widescreen GPU gaming."""
        if not self.emulator_exe.exists():
            raise FileNotFoundError(f"Không tìm thấy {self.emulator_exe}")

        # Remove stale lock files if no emulator is holding them
        for lock_file in avd.avd_dir.glob("*.lock"):
            if lock_file.is_dir():
                for child in lock_file.glob("*"):
                    try:
                        child.unlink()
                    except OSError:
                        pass
                try:
                    lock_file.rmdir()
                except OSError:
                    pass

        console_port, grpc_port = allocate_emulator_ports()
        # Keep exact AVD panel dimensions (short x long for rotatable Phone panel)
        skin_dim = f"{avd.width}x{avd.height}"

        cmd: List[str] = [
            str(self.emulator_exe),
            "-avd",
            avd.name,
            "-port",
            str(console_port),
            "-grpc",
            str(grpc_port),
            "-gpu",
            overrides.gpu_mode or "host",
            "-vsync-rate",
            str(overrides.vsync_fps or 60),
            "-skin",
            skin_dim,
            "-no-boot-anim",
            "-no-sim",
            "-no-location-ui",
        ]
        if overrides.read_only:
            cmd.append("-read-only")
        if cold_boot:
            cmd.append("-no-snapshot-load")

        env = os.environ.copy()
        env["ANDROID_SDK_ROOT"] = str(self.sdk_path)
        env["ANDROID_HOME"] = str(self.sdk_path)
        # Prevent Emulator Qt from applying awkward DPI double-scaling
        env["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"

        proc = subprocess.Popen(
            cmd,
            cwd=str(self.emulator_exe.parent),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        return RunningEmulator(
            avd=avd,
            process=proc,
            console_port=console_port,
            grpc_port=grpc_port,
        )
