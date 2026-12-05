"""Automated verification tests for Phase 3 Pro Gaming Features & Full Integration."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from chill_emu.backend.multi_sync import MultiInstanceSyncBus
from chill_emu.backend.sdk_manager import AvdInfo, SdkManager
from chill_emu.input.keymapper import (
    AimSkillMapping,
    FIRE_SLOT,
    FreeLookMapping,
    KeymapProfile,
    KeymapperEngine,
    LOOK_SLOT,
    MacroMapping,
    MacroStep,
    PINCH_SLOT_A,
    PINCH_SLOT_B,
    SwipeMapping,
    TapMapping,
)
from chill_emu.ui.overlay_widget import KeymapOverlayWindow


class _MockGrpc:
    def __init__(self) -> None:
        self.is_connected = True
        self.text_input_focused = False
        self.display_width = 1600
        self.display_height = 900
        self.touches = []
        self._lock = threading.Lock()

    def send_touches(self, pts) -> None:
        with self._lock:
            self.touches.append(list(pts))


class TestPhase3ProGaming(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_profile_serialization_and_duplicate_detection(self) -> None:
        prof = KeymapProfile.create_default("landscape")
        prof.swipes.append(SwipeMapping(label="Dodge", x1=0.3, y1=0.6, x2=0.5, y2=0.6, key="C", duration_ms=120))
        prof.aims.append(AimSkillMapping(label="Q Aim", nx=0.75, ny=0.75, radius=0.14, key="1"))
        prof.macros.append(
            MacroMapping(
                label="Combo",
                nx=0.6,
                ny=0.7,
                key="V",
                steps=[MacroStep(0.7, 0.7, 40, 20), MacroStep(0.8, 0.6, 40, 20)],
            )
        )
        prof.free_look = FreeLookMapping(enabled=True, toggle_key="ALT", sensitivity=1.4)

        reloaded = KeymapProfile.from_dict(prof.to_dict())
        self.assertEqual(len(reloaded.swipes), 1)
        self.assertEqual(len(reloaded.aims), 1)
        self.assertEqual(len(reloaded.macros), 1)
        self.assertEqual(len(reloaded.macros[0].steps), 2)
        self.assertTrue(reloaded.free_look.enabled)
        self.assertAlmostEqual(reloaded.free_look.sensitivity, 1.4)
        self.assertEqual(reloaded.find_duplicate_keys(), set())

        # Introduce duplicate key 'Q'
        reloaded.taps.append(TapMapping(label="Dup", nx=0.4, ny=0.4, key="Q"))
        self.assertEqual(reloaded.find_duplicate_keys(), {"Q"})

    def test_swipe_pinch_macro_aim_and_freelook_engine(self) -> None:
        grpc = _MockGrpc()
        broadcasts = []
        prof = KeymapProfile.create_default("landscape")
        prof.swipes.append(SwipeMapping(label="Dodge", x1=0.2, y1=0.5, x2=0.6, y2=0.5, key="C", duration_ms=60, steps=4))
        prof.aims.append(AimSkillMapping(label="Aim1", nx=0.8, ny=0.8, radius=0.12, key="1"))
        prof.macros.append(
            MacroMapping(
                label="Combo",
                nx=0.5,
                ny=0.5,
                key="V",
                steps=[MacroStep(0.7, 0.7, 25, 20), MacroStep(0.8, 0.8, 25, 20)],
            )
        )
        prof.free_look = FreeLookMapping(enabled=True, toggle_key="ALT", anchor_nx=0.65, anchor_ny=0.45, sensitivity=1.5)

        engine = KeymapperEngine(
            grpc_client=grpc,
            on_touches_sent=lambda pts: broadcasts.append(pts),
            viewport_rect_provider=lambda: (100, 100, 1280, 720),
        )
        engine.set_profile(prof)
        engine._running = True
        engine._scheduler.start()
        try:
            # 1. Swipe gesture
            engine._handle_key_down(ord("C"))
            time.sleep(0.12)
            engine._handle_key_up(ord("C"))
            # Verify monotonic X progression along swipe
            xs = [pt[1] for batch in grpc.touches for pt in batch if pt[3]]
            self.assertGreaterEqual(len(xs), 4)
            self.assertAlmostEqual(xs[0], 0.2, places=2)
            self.assertAlmostEqual(xs[-1], 0.6, places=2)

            # 2. Pinch Zoom
            grpc.touches.clear()
            engine.trigger_pinch_zoom(zoom_in=True)
            time.sleep(0.16)
            pinch_slots = {pt[0] for batch in grpc.touches for pt in batch}
            self.assertIn(PINCH_SLOT_A, pinch_slots)
            self.assertIn(PINCH_SLOT_B, pinch_slots)

            # 3. Macro Combo
            grpc.touches.clear()
            engine._handle_key_down(ord("V"))
            time.sleep(0.15)
            engine._handle_key_up(ord("V"))
            down_pts = [(round(pt[1], 1), round(pt[2], 1)) for batch in grpc.touches for pt in batch if pt[3]]
            self.assertEqual(down_pts, [(0.7, 0.7), (0.8, 0.8)])

            # 4. MOBA Aim down + track + release
            grpc.touches.clear()
            engine._handle_key_down(ord("1"))
            time.sleep(0.05)
            engine._handle_key_up(ord("1"))
            self.assertTrue(any(not pt[3] for batch in grpc.touches for pt in batch))

            # 5. FPS Free-Look delta & wrap & fire
            grpc.touches.clear()
            engine.free_look_active = True
            engine._handle_free_look_delta(120, -40)
            engine._handle_free_look_delta(600, 0)  # triggers boundary wrap cleanly
            engine._handle_free_look_fire(True)
            engine._handle_free_look_fire(False)
            slots_seen = {pt[0] for batch in grpc.touches for pt in batch}
            self.assertIn(LOOK_SLOT, slots_seen)
            self.assertIn(FIRE_SLOT, slots_seen)
            self.assertGreater(len(broadcasts), 0)
        finally:
            engine.free_look_active = False
            engine._running = False
            engine._scheduler.stop()

    def test_overlay_editor_cancel_opacity_and_paint(self) -> None:
        prof = KeymapProfile.create_default("landscape")
        prof.swipes.append(SwipeMapping(key="C"))
        prof.aims.append(AimSkillMapping(key="1"))
        prof.macros.append(MacroMapping(key="V", steps=[MacroStep(0.7, 0.7)]))
        prof.free_look.enabled = True

        ov = KeymapOverlayWindow(prof)
        ov.sync_to_viewport(QPoint(20, 20), 960, 540, visible=True)
        ov.set_edit_mode(True)
        self.app.processEvents()

        # Modify profile inside edit mode, then Cancel -> must restore original tap count!
        orig_taps = len(ov.profile.taps)
        ov.profile.taps.append(TapMapping(label="Temp", nx=0.5, ny=0.5, key="Q"))
        ov._refresh_editor_indicators()
        self.assertTrue(ov._lbl_dup_warn.isVisible())

        # Live opacity slider
        ov._sld_opacity.setValue(70)
        self.assertAlmostEqual(ov.hint_opacity, 0.70)

        # Render canvas in edit mode & play mode with pressed glow + free-look banner
        ov.grab()
        ov._cancel_editing()
        self.assertEqual(len(ov.profile.taps), orig_taps)
        ov.set_pressed_keys({"W", "SPACE"})
        ov.set_free_look_active(True)
        ov.grab()
        ov.close()

    def test_clone_avd_skips_snapshots_and_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sdk = SdkManager(tmp_path)
            sdk.avd_home = tmp_path / "avd"
            sdk.avd_home.mkdir(parents=True)

            src_dir = sdk.avd_home / "ChillEmu_1.avd"
            src_dir.mkdir()
            (src_dir / "config.ini").write_text(
                "AvdId=ChillEmu_1\navd.ini.displayname=Chill 1\nhw.lcd.width=900\nhw.lcd.height=1600\n",
                encoding="utf-8",
            )
            (src_dir / "userdata-qemu.img").write_bytes(b"FAKE_GAME_DATA")
            (src_dir / "hardware-qemu.ini.lock").mkdir()
            (src_dir / "snapshots").mkdir()
            (src_dir / "snapshots" / "default_boot").write_bytes(b"OLD_SNAP")
            src_ini = sdk.avd_home / "ChillEmu_1.ini"
            src_ini.write_text(f"path={src_dir}\ntarget=android-34\n", encoding="utf-8")

            src_avd = sdk.list_avds()[0]
            cloned = sdk.clone_avd(src_avd, "ChillEmu_2", "Chill 2 Clone")

            self.assertEqual(cloned.name, "ChillEmu_2")
            self.assertEqual(cloned.display_name, "Chill 2 Clone")
            self.assertTrue((cloned.avd_dir / "userdata-qemu.img").exists())
            self.assertFalse((cloned.avd_dir / "snapshots").exists())
            self.assertFalse((cloned.avd_dir / "hardware-qemu.ini.lock").exists())

    def test_multi_instance_sync_master_to_slave_udp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            reg_file = Path(tmp) / "active_instances.json"
            received_touches = []
            received_keys = []
            ev = threading.Event()

            slave = MultiInstanceSyncBus(
                avd_name="ChillEmu_2",
                console_port=5556,
                on_remote_touches=lambda pts: (received_touches.append(pts), ev.set()),
                on_remote_key=lambda k: received_keys.append(k),
                registry_path=reg_file,
            )
            master = MultiInstanceSyncBus(
                avd_name="ChillEmu_1",
                console_port=5554,
                registry_path=reg_file,
            )
            slave.start()
            master.start()
            try:
                slave.set_mode("slave")
                master.set_mode("master")
                self.assertEqual(master.active_peer_count(), 1)

                master.broadcast_touches([(1, 0.85, 0.75, True)])
                master.broadcast_hw_key("GoBack")
                self.assertTrue(ev.wait(timeout=1.5))
                time.sleep(0.05)

                self.assertEqual(received_touches[0], [(1, 0.85, 0.75, True)])
                self.assertEqual(received_keys, ["GoBack"])
            finally:
                master.stop()
                slave.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
