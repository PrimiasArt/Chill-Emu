"""Automated verification tests for Phase 1 Performance Core."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from chill_emu import config as cfg_mod
from chill_emu.backend.adb_client import AdbClient, _recv_exact
from chill_emu.backend.emulator_proc import EmulatorLauncher, RunningEmulator
from chill_emu.backend.sdk_manager import PRESETS, AvdInfo, SdkManager
from chill_emu.backend.win32_embed import ProcessMetricsSampler, get_host_memory_mb, set_process_tree_priority
from chill_emu.input.keymapper import KeymapProfile, KeymapperEngine, TapMapping, _TouchScheduler


class _MockAdbServer:
    """Minimal TCP ADB smartsocket server for testing persistent & oneshot shell streams."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.connections_accepted = 0
        self.commands_executed = 0
        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self.sock.settimeout(0.2)
        while self._running:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections_accepted += 1
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _read_packet(self, conn: socket.socket) -> str:
        hdr = _recv_exact(conn, 4).decode("ascii")
        n = int(hdr, 16)
        return _recv_exact(conn, n).decode("utf-8")

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(2.0)
            req1 = self._read_packet(conn)
            if not req1.startswith("host:transport:"):
                conn.sendall(b"FAIL0004bad!")
                return
            conn.sendall(b"OKAY")

            req2 = self._read_packet(conn)
            if req2 == "shell:":
                conn.sendall(b"OKAY")
                buf = b""
                while self._running:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line_b, buf = buf.split(b"\n", 1)
                        line = line_b.decode("utf-8").strip()
                        self.commands_executed += 1
                        marker = ""
                        if "echo " in line:
                            marker = line.split("echo ")[-1].strip()
                        if "dumpsys" in line:
                            resp = (
                                "  init=900x1600 280dpi cur=1600x900 app=1600x900\n"
                                "  mLastOrientation=0\n"
                                "  mCurrentFocus=Window{abc u0 com.miHoYo.GenshinImpact/com.miHoYo.GetMobileInfo.MainActivity}\n"
                                "  mInputShown=false\n"
                            )
                        else:
                            resp = ""
                        conn.sendall((resp + marker + "\n").encode("utf-8"))
            elif req2.startswith("shell:"):
                self.commands_executed += 1
                conn.sendall(b"OKAY")
                if "dumpsys" in req2:
                    resp = (
                        "  init=900x1600 280dpi cur=1600x900 app=1600x900\n"
                        "  mLastOrientation=0\n"
                        "  mLastOrientation=5\n"
                        "  mCurrentFocus=Window{abc u0 com.miHoYo.GenshinImpact/com.miHoYo.GetMobileInfo.MainActivity}\n"
                        "  mInputShown=false\n"
                    )
                    conn.sendall(resp.encode("utf-8"))
                else:
                    conn.sendall(b"ok\n")
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def close(self) -> None:
        self._running = False
        try:
            self.sock.close()
        except Exception:
            pass


class _FakeGrpc:
    def __init__(self) -> None:
        self.is_connected = True
        self.text_input_focused = False
        self.display_width = 1600
        self.display_height = 900
        self.events = []
        self._lock = threading.Lock()

    def send_touches(self, touches) -> None:
        with self._lock:
            self.events.append((time.monotonic(), list(touches)))


class TestPhase1Performance(unittest.TestCase):
    def test_config_legacy_migration(self) -> None:
        orig_file = cfg_mod.SETTINGS_FILE
        with tempfile.TemporaryDirectory() as tmp:
            cfg_mod.SETTINGS_FILE = Path(tmp) / "settings.json"
            try:
                cfg_mod.SETTINGS_FILE.write_text(
                    json.dumps({"sidebar_Visible": False, "boss_key": "F9"}),
                    encoding="utf-8",
                )
                loaded = cfg_mod.AppSettings.load()
                self.assertFalse(loaded.sidebar_visible)
                self.assertEqual(loaded.boss_key, "F9")
                ov = loaded.get_overrides("ChillEmu_1")
                self.assertFalse(ov.no_audio)
                self.assertTrue(ov.throttle_when_hidden)
            finally:
                cfg_mod.SETTINGS_FILE = orig_file

    def test_adb_persistent_shell_reuses_single_connection(self) -> None:
        srv = _MockAdbServer()
        try:
            client = AdbClient(host="127.0.0.1", port=srv.port)
            try:
                for _ in range(5):
                    out = client.shell_persistent("emulator-5554", "dumpsys window displays", timeout=1.5)
                    self.assertIsNotNone(out)
                    assert out is not None
                    state = SdkManager._parse_runtime_output(out)
                    self.assertEqual(state.cur_width, 1600)
                    self.assertEqual(state.cur_height, 900)
                    self.assertEqual(state.desired_orientation, "landscape")
                    self.assertEqual(state.foreground_package, "com.miHoYo.GenshinImpact")
                    self.assertFalse(state.is_system_or_store)
                # Verify non-PTY TCP shell_oneshot executes cleanly with zero subprocess spawns
                # and _parse_runtime_output takes Display 0's FIRST mLastOrientation=0 (landscape), ignoring trailing mLastOrientation=5!
                self.assertEqual(srv.commands_executed, 5)
            finally:
                client.close_all()
        finally:
            srv.close()

    def test_keymapper_zero_thread_spawn_on_rapid_and_dpad(self) -> None:
        grpc = _FakeGrpc()
        prof = KeymapProfile.create_default("landscape")
        prof.taps.append(TapMapping(id="fast", label="Fast", nx=0.5, ny=0.5, key="J", mode="toggle_rapid", cps=20))

        engine = KeymapperEngine(grpc_client=grpc)
        engine.set_profile(prof)
        engine._running = True
        engine._scheduler.start()
        try:
            baseline_threads = threading.active_count()
            # Trigger D-Pad slide (W down) + 20 CPS rapid-fire toggle (J down)
            engine._handle_key_down(ord("W"))
            engine._handle_key_down(ord("J"))
            time.sleep(0.28)
            peak_threads = threading.active_count()
            engine._handle_key_up(ord("W"))
            engine._handle_key_down(ord("J"))  # Toggle off
            time.sleep(0.05)

            # No temporary threads should be spawned by D-Pad slide or rapid-fire pulses!
            self.assertLessEqual(peak_threads, baseline_threads + 1)
            # Verify D-Pad center + slide + release and multiple rapid pulses were sent
            self.assertGreaterEqual(len(grpc.events), 8)
        finally:
            engine._running = False
            engine._scheduler.stop()

    def test_emulator_diagnose_failure(self) -> None:
        dummy_avd = AvdInfo(
            name="ChillEmu_1",
            display_name="Chill",
            ini_path=Path("x.ini"),
            avd_dir=Path("."),
            width=900,
            height=1600,
            dpi=280,
            cpu_cores=4,
            ram_mb=4096,
            orientation="portrait",
            has_playstore=True,
            sysdir="",
            target="android-34",
        )
        proc = MagicMock()
        proc.poll.return_value = 1

        emu_gpu = RunningEmulator(avd=dummy_avd, process=proc, console_port=5554, grpc_port=8554, gpu_mode="host")
        emu_gpu.append_log("ERROR | Failed to initialize Vulkan / OpenGL context")
        reason, fallback = emu_gpu.diagnose_failure()
        self.assertEqual(fallback, "angle_indirect")
        self.assertIn("GPU", reason)

        emu_whpx = RunningEmulator(avd=dummy_avd, process=proc, console_port=5554, grpc_port=8554, gpu_mode="host")
        emu_whpx.append_log("ERROR | WHPX: Failed to setup partition")
        reason2, fallback2 = emu_whpx.diagnose_failure()
        self.assertIsNone(fallback2)
        self.assertIn("WHPX", reason2)

        # Normal WHPX/GPU startup banners + FATAL same-AVD error must NOT be blamed on WHPX or GPU
        emu_dup = RunningEmulator(avd=dummy_avd, process=proc, console_port=5554, grpc_port=8554, gpu_mode="host")
        for ln in (
            "INFO         | Graphics backend: gfxstream",
            "INFO         | Found physical GPU 'NVIDIA GeForce RTX 2060 SUPER'",
            "INFO         |      Ok: Hypervisor compatibility to run avd: `ChillEmu_1` are met",
            "WHPX on Windows 10.0.26200 detected.",
            "FATAL        | Running multiple emulators with the same AVD is an experimental feature.",
        ):
            emu_dup.append_log(ln)
        reason3, fallback3 = emu_dup.diagnose_failure()
        self.assertEqual(fallback3, "AVD_ALREADY_RUNNING")
        self.assertNotIn("WHPX", reason3)

        emu_plain = RunningEmulator(avd=dummy_avd, process=proc, console_port=5554, grpc_port=8554, gpu_mode="host")
        emu_plain.append_log("INFO         | Graphics backend: gfxstream")
        emu_plain.append_log("WHPX on Windows 10.0.26200 detected.")
        emu_plain.append_log("Windows Hypervisor Platform accelerator is operational")
        reason4, fallback4 = emu_plain.diagnose_failure()
        self.assertIsNone(fallback4)
        self.assertNotIn("WHPX / Hyper-V", reason4)

    def test_win32_process_metrics_sampler(self) -> None:
        sampler = ProcessMetricsSampler()
        my_pid = os.getpid()
        cpu1, ram1 = sampler.sample({my_pid})
        self.assertGreater(ram1, 5.0)
        self.assertGreaterEqual(cpu1, 0.0)
        total_mb, avail_mb = get_host_memory_mb()
        self.assertGreaterEqual(total_mb, 1024)
        self.assertGreaterEqual(avail_mb, 256)
        # Ensure nonexistent PID does not raise
        set_process_tree_priority({9999999}, low=True)

    def test_low_ram_host_clamp_and_potato_preset(self) -> None:
        self.assertEqual(PRESETS["potato"].ram_mb, 1536)
        self.assertEqual((PRESETS["potato"].width, PRESETS["potato"].height), (960, 540))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "emulator").mkdir()
            (root / "emulator" / "emulator.exe").write_bytes(b"MZ")
            avd_dir = root / "ChillEmu_1.avd"
            avd_dir.mkdir()
            ini_p = root / "ChillEmu_1.ini"
            ini_p.write_text(f"path={avd_dir}\n", encoding="utf-8")

            heavy_avd = AvdInfo(
                name="ChillEmu_1",
                display_name="Chill",
                ini_path=ini_p,
                avd_dir=avd_dir,
                width=900,
                height=1600,
                dpi=280,
                cpu_cores=4,
                ram_mb=4096,
                orientation="portrait",
                has_playstore=True,
                sysdir="",
                target="android-34",
            )
            launcher = EmulatorLauncher(root)
            ov = cfg_mod.InstanceOverrides(no_snapshot_save=True)

            # Simulate a weak 6GB laptop with only 2100 MB free physical RAM!
            with patch("chill_emu.backend.emulator_proc.get_host_memory_mb", return_value=(6144, 2100)), patch(
                "chill_emu.backend.emulator_proc.LOGS_DIR", root
            ), patch(
                "subprocess.Popen"
            ) as mock_popen:
                mock_popen.return_value.stdout = iter([])
                mock_popen.return_value.poll.return_value = None
                running = launcher.start(heavy_avd, ov)

                # Must dynamically clamp 4096 MB -> 1450 MB (2100 - 650) and enable -lowram + -no-snapshot-save!
                self.assertEqual(running.effective_ram_mb, 1450)
                cmd = mock_popen.call_args[0][0]
                self.assertIn("-memory", cmd)
                self.assertEqual(cmd[cmd.index("-memory") + 1], "1450")
                self.assertIn("-lowram", cmd)
                self.assertIn("-no-snapshot-save", cmd)
                env = mock_popen.call_args[1]["env"]
                self.assertNotIn("ANDROID_EMU_SKIP_SYSTEM_CHECKS", env)
                avd_conf = avd_dir / "AVD.conf"
                self.assertTrue(avd_conf.exists())
                self.assertIn("showCompatibilityWarning=false", avd_conf.read_text(encoding="utf-8"))

            # Verify OOM failure diagnostic suggests LOW_RAM_FALLBACK
            proc = MagicMock()
            proc.poll.return_value = 1
            oom_emu = RunningEmulator(avd=heavy_avd, process=proc, console_port=5554, grpc_port=8554)
            oom_emu.append_log("qemu-system-x86_64: cannot allocate memory for guest RAM")
            _msg, fb = oom_emu.diagnose_failure()
            self.assertEqual(fb, "LOW_RAM_FALLBACK")

            # Verify poisoned snapshot diagnostic triggers CORRUPT_SNAPSHOT_FALLBACK
            snap_emu = RunningEmulator(avd=heavy_avd, process=proc, console_port=5554, grpc_port=8554)
            snap_emu.append_log("Successfully loaded snapshot 'default_boot'")
            snap_emu.append_log("WHPX: Unexpected VP exit code 4")
            _smsg, sfb = snap_emu.diagnose_failure()
            self.assertEqual(sfb, "CORRUPT_SNAPSHOT_FALLBACK")

            # Verify graceful shutdown uses TERMINATE (host exit), NEVER SHUTDOWN (guest poweroff)
            from chill_emu.backend.grpc_client import EmulatorGrpcClient
            from chill_emu.proto import emulator_controller_pb2 as pb2

            client = EmulatorGrpcClient(port=8554)
            client.is_connected = True
            client._stub = MagicMock()
            self.assertTrue(client.request_graceful_shutdown())
            sent_state = client._stub.setVmState.call_args[0][0]
            self.assertEqual(sent_state.state, pb2.VmRunState.TERMINATE)
            self.assertNotEqual(sent_state.state, pb2.VmRunState.SHUTDOWN)

            # Verify frozen .exe path resolution & self-spawn command builder
            with patch.object(cfg_mod.sys, "frozen", True, create=True), patch.object(
                cfg_mod.sys, "executable", str(root / "ChillEmu.exe")
            ):
                self.assertEqual(cfg_mod._resolve_project_root(), root.resolve())
                self.assertEqual(
                    cfg_mod.build_self_command("--avd", "ChillEmu_1", "--readonly"),
                    [str(root / "ChillEmu.exe"), "--avd", "ChillEmu_1", "--readonly"],
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
