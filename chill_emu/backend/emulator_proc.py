"""Android QEMU Emulator process launcher, log ring-buffer, and multi-instance port allocator."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import socket
import subprocess
import threading
from typing import Deque, List, Optional, Tuple

from chill_emu.backend.sdk_manager import AvdInfo
from chill_emu.backend.win32_embed import get_host_memory_mb
from chill_emu.config import InstanceOverrides, LOGS_DIR, ensure_dirs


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


def _is_pid_alive(pid: int) -> bool:
    if os.name != "nt":
        return False
    import ctypes

    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong(0)
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def find_running_avd_pids(avd_name: str) -> List[int]:
    """Return PIDs of live QEMU instances already running avd_name (from %TEMP%/avd/running/pid_*.ini)."""
    running_dir = Path(os.environ.get("TEMP", "")) / "avd" / "running"
    pids: List[int] = []
    if not running_dir.is_dir():
        return pids
    for ini in running_dir.glob("pid_*.ini"):
        try:
            pid = int(ini.stem.split("_", 1)[1])
            content = ini.read_text(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            continue
        if f"avd.id={avd_name}\n" in content.replace("\r\n", "\n") + "\n" and _is_pid_alive(pid):
            if "-read-only" not in content:
                pids.append(pid)
    return pids


@dataclass
class RunningEmulator:
    """Metadata, process handle, and ring-buffer log capture for an active emulator session."""

    avd: AvdInfo
    process: subprocess.Popen
    console_port: int
    grpc_port: int
    gpu_mode: str = "host"
    effective_ram_mb: int = 0
    log_path: Optional[Path] = None
    _log_lines: Deque[str] = field(default_factory=lambda: deque(maxlen=300), repr=False)
    _log_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def adb_serial(self) -> str:
        return f"emulator-{self.console_port}"

    def is_alive(self) -> bool:
        return self.process.poll() is None

    def exit_code(self) -> Optional[int]:
        return self.process.poll()

    def append_log(self, line: str) -> None:
        with self._log_lock:
            self._log_lines.append(line)

    def get_recent_logs(self, limit: int = 40) -> List[str]:
        with self._log_lock:
            return list(self._log_lines)[-limit:]

    def diagnose_failure(self) -> Tuple[str, Optional[str]]:
        """Analyze recent QEMU logs to return (user_friendly_reason, suggested_gpu_fallback)."""
        raw_lines = self.get_recent_logs(80)
        logs = "\n".join(raw_lines).lower()
        if "running multiple emulators with the same avd" in logs:
            return (
                f"Máy ảo '{self.avd.name}' đang được mở ở một cửa sổ Chill Emu khác.\n\n"
                "Hãy dùng cửa sổ đang chạy, tắt nó trước, hoặc mở 'Tab phụ chỉ đọc' (read-only).",
                "AVD_ALREADY_RUNNING",
            )
        # Only treat WHPX as the culprit on real hypervisor errors, NOT the normal
        # 'WHPX on Windows ... detected' / 'accelerator is operational' banner lines.
        hv_error_lines = [
            ln.lower()
            for ln in raw_lines
            if any(k in ln.lower() for k in ("whpx", "hypervisor", "haxm", "aehd", "virtualization"))
            and not any(ok in ln.lower() for ok in ("detected", "is operational", "ok: hypervisor", "checking:"))
        ]
        fatal_lines = [ln for ln in raw_lines if ln.startswith("FATAL")]
        # Normal startup banners mention gfxstream/Vulkan/GPU/snapshot: only scan real error lines.
        err_logs = "\n".join(
            ln.lower()
            for ln in raw_lines
            if any(k in ln.lower() for k in ("error", "fail", "fatal", "critical", "cannot", "unable", "corrupt"))
            and "failed to load snapshot" not in ln.lower()
            and "error -1 from the snapshot callback" not in ln.lower()
        )
        if "loaded snapshot" in logs and (
            "unexpected vp exit code" in logs or "saving snapshot" in logs
        ):
            return (
                "Snapshot Quickboot cũ bị kẹt trạng thái tắt máy (corrupt snapshot).",
                "CORRUPT_SNAPSHOT_FALLBACK",
            )
        if any(k in logs for k in ("not enough memory", "cannot allocate memory", "out of memory", "ram_size", "failed to allocate")):
            return (
                "Máy tính không đủ RAM trống để cấp phát cho máy ảo hiện tại. "
                "Hãy chuyển sang chế độ 'Máy Yếu (1.5GB RAM • 540p • Low-RAM)' để chạy mượt!",
                "LOW_RAM_FALLBACK",
            )
        if hv_error_lines and not any("unexpected vp exit code" in ln for ln in hv_error_lines):
            return (
                "Lỗi ảo hóa phần cứng (WHPX / Hyper-V chưa bật hoặc bị xung đột). "
                "Hãy bật Windows Hypervisor Platform trong Windows Features.",
                None,
            )
        if fatal_lines:
            return ("Emulator báo lỗi nghiêm trọng:\n\n" + "\n".join(fatal_lines[-3:]), None)
        if any(k in err_logs for k in ("vulkan", "opengl", "egl", "gpu", "graphics", "gfxstream", "angle")):
            fallback = "angle_indirect" if self.gpu_mode != "angle_indirect" else "swiftshader_indirect"
            return (
                f"Lỗi driver đồ họa GPU ở chế độ '{self.gpu_mode}'. "
                f"Đề xuất chuyển sang '{fallback}' để tương thích ổn định hơn.",
                fallback,
            )
        if any(k in err_logs for k in ("snapshot", "qcow2", "corrupt")):
            return (
                "Snapshot Quickboot có dấu hiệu lỗi. Hãy thử khởi động sạch (Cold Boot).",
                None,
            )
        if any(k in err_logs for k in ("running multiple emulators", "lock", "in use")):
            return (
                "Máy ảo này đang được mở ở một cửa sổ khác hoặc còn khóa file cũ.",
                None,
            )
        rc = self.exit_code()
        tail = "\n".join(self.get_recent_logs(6))
        msg = f"Emulator đã dừng đột ngột (mã thoát: {rc})."
        if tail:
            msg += f"\n\nLog gần nhất:\n{tail}"
        return msg, None

    def wait_and_reap(self, graceful: bool = True, timeout: float = 4.5) -> None:
        """Wait cleanly for QEMU to flush Quickboot snapshot, then terminate if stuck."""
        if not self.is_alive():
            return
        wait_s = timeout if graceful else min(1.5, timeout)
        try:
            self.process.wait(timeout=wait_s)
        except Exception:
            try:
                self.process.terminate()
                self.process.wait(timeout=2.0)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass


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
        force_read_only: bool = False,
        avd_home: Optional[Path] = None,
    ) -> RunningEmulator:
        """Spawn emulator.exe configured for frameless widescreen GPU gaming."""
        if not self.emulator_exe.exists():
            raise FileNotFoundError(f"Không tìm thấy {self.emulator_exe}")

        ensure_dirs()
        effective_read_only = overrides.read_only or force_read_only

        # Only remove stale lock files & silence Qt warning dialogs when NOT in shared -read-only mode!
        if not effective_read_only:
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
            self._silence_avd_qt_warnings(avd.avd_dir)

        console_port, grpc_port = allocate_emulator_ports()
        skin_dim = f"{avd.width}x{avd.height}"
        gpu_mode = overrides.gpu_mode or "host"

        # Smart Host RAM Guard: prevent OOM / WHPX allocation failure when host free RAM is low
        total_host_mb, avail_host_mb = get_host_memory_mb()
        effective_ram = avd.ram_mb
        if overrides.auto_ram_clamp:
            # Never let a single AVD claim more than 55% of total host RAM on <=12GB machines,
            # or exceed (avail_host_mb - 650MB) headroom (minimum 1024 MB so Android still boots)
            max_by_total = int(total_host_mb * 0.55) if total_host_mb <= 12288 else avd.ram_mb
            max_by_avail = max(1024, avail_host_mb - 650)
            safe_cap = max(1024, min(max_by_total, max_by_avail))
            if safe_cap < effective_ram:
                effective_ram = safe_cap

        cmd: List[str] = [
            str(self.emulator_exe),
            "-avd",
            avd.name,
            "-port",
            str(console_port),
            "-grpc",
            str(grpc_port),
            "-memory",
            str(effective_ram),
            "-gpu",
            gpu_mode,
            "-vsync-rate",
            str(overrides.vsync_fps or 60),
            "-skin",
            skin_dim,
            "-no-boot-anim",
            "-no-sim",
            "-no-location-ui",
            "-no-metrics",
            "-skip-adb-auth",
            "-no-nested-warnings",
        ]
        if overrides.low_ram_mode or effective_ram <= 2048:
            cmd.append("-lowram")
        if overrides.no_audio:
            cmd.append("-no-audio")
        if overrides.no_snapshot_save:
            cmd.append("-no-snapshot-save")
        if effective_read_only:
            cmd.append("-read-only")
        if cold_boot:
            cmd.append("-no-snapshot-load")

        env = os.environ.copy()
        env["ANDROID_SDK_ROOT"] = str(self.sdk_path)
        env["ANDROID_HOME"] = str(self.sdk_path)
        env["ANDROID_AVD_HOME"] = str(avd_home or avd.ini_path.parent)
        # Prevent Emulator Qt from applying awkward DPI double-scaling
        env["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"

        log_path = LOGS_DIR / f"{avd.name}_{console_port}.log"
        proc = subprocess.Popen(
            cmd,
            cwd=str(self.emulator_exe.parent),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        running = RunningEmulator(
            avd=avd,
            process=proc,
            console_port=console_port,
            grpc_port=grpc_port,
            gpu_mode=gpu_mode,
            effective_ram_mb=effective_ram,
            log_path=log_path,
        )

        # Drain stdout/stderr asynchronously into ring buffer + bounded log file
        threading.Thread(
            target=self._drain_logs,
            args=(running, cmd),
            name=f"ChillEmu-Log-{console_port}",
            daemon=True,
        ).start()

        return running

    @staticmethod
    def _silence_avd_qt_warnings(avd_dir: Path) -> None:
        """Pre-populate AVD.conf & HKCU QSettings so 'Compatibility Warnings' modal never blocks boot."""
        try:
            import configparser

            conf_path = avd_dir / "AVD.conf"
            cp = configparser.ConfigParser(interpolation=None)
            cp.optionxform = str  # Preserve exact camelCase keys required by Qt QSettings!
            if conf_path.exists():
                cp.read(conf_path, encoding="utf-8")
            for sec in ("General", "perAvd"):
                if not cp.has_section(sec):
                    cp.add_section(sec)
                cp.set(sec, "showCompatibilityWarning", "false")
                cp.set(sec, "showNestedWarning", "false")
                cp.set(sec, "showGpuWarning", "false")
                cp.set(sec, "showAdbWarning", "false")
                if sec == "perAvd":
                    cp.set(sec, r"set\showCompatibilityWarning", "false")
                    cp.set(sec, r"set\showNestedWarning", "false")
            with conf_path.open("w", encoding="utf-8") as f:
                cp.write(f, space_around_delimiters=False)
        except Exception:
            pass

        if os.name == "nt":
            try:
                import winreg

                for subkey in (
                    r"Software\Android Open Source Project\Emulator",
                    r"Software\Android Open Source Project\Emulator\set",
                    r"Software\Android Open Source Project\Android Emulator",
                ):
                    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as rk:
                        winreg.SetValueEx(rk, "showCompatibilityWarning", 0, winreg.REG_SZ, "false")
                        winreg.SetValueEx(rk, "showNestedWarning", 0, winreg.REG_SZ, "false")
            except Exception:
                pass

    @staticmethod
    def _drain_logs(running: RunningEmulator, cmd: List[str]) -> None:
        log_file = None
        try:
            if running.log_path:
                log_file = running.log_path.open("w", encoding="utf-8", errors="replace")
                log_file.write(f"=== Chill Emu Launch {datetime.now().isoformat()} ===\n")
                log_file.write("CMD: " + " ".join(cmd) + "\n\n")
                log_file.flush()
            stdout = running.process.stdout
            if stdout is not None:
                written_bytes = 0
                max_file_bytes = 512 * 1024  # Cap log file to 512 KB
                for raw_line in stdout:
                    line = raw_line.rstrip("\r\n")
                    if not line:
                        continue
                    running.append_log(line)
                    if log_file and written_bytes < max_file_bytes:
                        log_file.write(line + "\n")
                        written_bytes += len(line) + 1
                        if written_bytes % 4096 < len(line) + 2:
                            log_file.flush()
        except Exception:
            pass
        finally:
            if log_file:
                try:
                    log_file.close()
                except Exception:
                    pass
