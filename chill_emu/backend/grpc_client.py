"""Low-latency gRPC client for Android EmulatorController (Multi-Touch, Keys, Notifications)."""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import grpc
from google.protobuf import empty_pb2

from chill_emu.proto import emulator_controller_pb2 as pb2
from chill_emu.proto import emulator_controller_pb2_grpc as pb2_grpc


class EmulatorGrpcClient:
    """Persistent, thread-safe gRPC client connected to a single running Android Emulator."""

    def __init__(
        self,
        port: int = 8554,
        on_text_focus_changed: Optional[Callable[[bool], None]] = None,
        on_boot_completed: Optional[Callable[[], None]] = None,
    ) -> None:
        self.port = port
        self._on_text_focus_changed = on_text_focus_changed
        self._on_boot_completed = on_boot_completed

        self._channel: Optional[grpc.Channel] = None
        self._stub: Optional[pb2_grpc.EmulatorControllerStub] = None
        self._running = False

        # Queue of InputEvent messages streamed continuously over HTTP/2
        self._input_queue: "queue.SimpleQueue[Optional[pb2.InputEvent]]" = queue.SimpleQueue()
        self._input_thread: Optional[threading.Thread] = None
        self._notif_thread: Optional[threading.Thread] = None

        # Cached guest display resolution (updated on connect & rotation)
        self.display_width: int = 1600
        self.display_height: int = 900
        self.is_connected: bool = False
        self.is_booted: bool = False
        self.text_input_focused: bool = False

    def connect(self) -> None:
        """Open gRPC channel and start background input + notification streams."""
        if self._running:
            return
        self._running = True
        options = [
            ("grpc.max_receive_message_length", 32 * 1024 * 1024),
            ("grpc.keepalive_time_ms", 10000),
            ("grpc.keepalive_permit_without_calls", 1),
        ]
        self._channel = grpc.insecure_channel(f"127.0.0.1:{self.port}", options=options)
        self._stub = pb2_grpc.EmulatorControllerStub(self._channel)

        self._input_thread = threading.Thread(
            target=self._input_stream_loop, name="ChillEmu-gRPC-Input", daemon=True
        )
        self._notif_thread = threading.Thread(
            target=self._notification_loop, name="ChillEmu-gRPC-Notif", daemon=True
        )
        self._input_thread.start()
        self._notif_thread.start()

    def close(self) -> None:
        """Stop background streams and close channel."""
        self._running = False
        self.is_connected = False
        self._input_queue.put(None)
        if self._channel is not None:
            try:
                self._channel.close()
            except Exception:
                pass
            self._channel = None
        self._stub = None

    # ------------------------------------------------------------------
    # Real-time Input Streaming (<1-2ms latency)
    # ------------------------------------------------------------------

    def _event_iterator(self) -> Iterable[pb2.InputEvent]:
        while self._running:
            item = self._input_queue.get()
            if item is None or not self._running:
                break
            yield item

    def _input_stream_loop(self) -> None:
        while self._running:
            if self._stub is None:
                time.sleep(0.2)
                continue
            try:
                # Wait until gRPC endpoint responds to getStatus first
                status = self._stub.getStatus(empty_pb2.Empty(), timeout=2.0)
                self.is_connected = True
                if status.booted and not self.is_booted:
                    self.is_booted = True
                    if self._on_boot_completed:
                        self._on_boot_completed()
                self._refresh_display_size_from_hw(status)

                # Drain stale queued events before opening fresh stream
                while not self._input_queue.empty():
                    try:
                        evt = self._input_queue.get_nowait()
                        if evt is None:
                            return
                    except queue.Empty:
                        break

                self._stub.streamInputEvent(self._event_iterator())
            except grpc.RpcError:
                self.is_connected = False
                time.sleep(0.5)
            except Exception:
                self.is_connected = False
                time.sleep(0.5)

    def _notification_loop(self) -> None:
        while self._running:
            if self._stub is None:
                time.sleep(0.3)
                continue
            try:
                stream = self._stub.streamNotification(empty_pb2.Empty())
                for notif in stream:
                    if not self._running:
                        break
                    self.is_connected = True
                    if notif.HasField("booted"):
                        if not self.is_booted:
                            self.is_booted = True
                            if self._on_boot_completed:
                                self._on_boot_completed()
                    elif notif.HasField("textViewFocus"):
                        focused = bool(notif.textViewFocus.textViewHasFocus)
                        if focused != self.text_input_focused:
                            self.text_input_focused = focused
                            if self._on_text_focus_changed:
                                self._on_text_focus_changed(focused)
                    elif notif.HasField("displayConfigurationsChangedNotification"):
                        cfgs = notif.displayConfigurationsChangedNotification.displayConfigurations
                        if cfgs.displays:
                            d0 = cfgs.displays[0]
                            if d0.width > 0 and d0.height > 0:
                                self.display_width = int(d0.width)
                                self.display_height = int(d0.height)
            except grpc.RpcError:
                time.sleep(0.8)
            except Exception:
                time.sleep(0.8)

    def _refresh_display_size_from_hw(self, status: pb2.EmulatorStatus) -> None:
        hw: Dict[str, str] = {e.key: e.value for e in status.hardwareConfig.entry}
        try:
            w = int(hw.get("hw.lcd.width", "0"))
            h = int(hw.get("hw.lcd.height", "0"))
            if w > 0 and h > 0:
                self.display_width, self.display_height = w, h
        except ValueError:
            pass

    def set_physical_orientation(self, mode: str, base_short: int, base_long: int) -> None:
        """Rotate the emulated device's physical sensor to 'portrait' (0°) or 'landscape' (90°)."""
        if self._stub is None or not self.is_connected:
            return
        z_angle = 90.0 if mode == "landscape" else 0.0
        try:
            self._stub.setPhysicalModel(
                pb2.PhysicalModelValue(
                    target=pb2.PhysicalModelValue.ROTATION,
                    value=pb2.ParameterValue(data=[0.0, 0.0, z_angle]),
                ),
                timeout=1.0,
            )
            if mode == "landscape":
                self.display_width, self.display_height = base_long, base_short
            else:
                self.display_width, self.display_height = base_short, base_long
        except Exception:
            pass

    def set_clipboard(self, text: str) -> None:
        """Sync host clipboard string into Android guest clipboard for instant Paste."""
        if self._stub is None or not self.is_connected or not text:
            return
        try:
            self._stub.setClipboard(pb2.ClipData(text=text), timeout=1.0)
        except Exception:
            pass

    def send_text(self, text: str) -> None:
        """Type UTF-8/ASCII text directly into focused Android field (useful for email/password paste)."""
        if not self._running or not text:
            return
        evt = pb2.InputEvent(key_event=pb2.KeyboardEvent(text=text))
        self._input_queue.put(evt)

    def refresh_live_orientation_size(self) -> Tuple[int, int]:
        """Query current oriented display width/height (handles portrait games inside landscape AVD)."""
        if self._stub is None or not self.is_connected:
            return self.display_width, self.display_height
        try:
            # Tiny 64px header check or DisplayConfigurations gives live rotation
            img = self._stub.getScreenshot(
                pb2.ImageFormat(format=pb2.ImageFormat.PNG, width=64, height=64),
                timeout=0.5,
            )
            rot = img.format.rotation.rotation
            base_max = max(self.display_width, self.display_height)
            base_min = min(self.display_width, self.display_height)
            if rot in (pb2.Rotation.LANDSCAPE, pb2.Rotation.REVERSE_LANDSCAPE):
                self.display_width, self.display_height = base_max, base_min
            elif rot in (pb2.Rotation.PORTRAIT, pb2.Rotation.REVERSE_PORTRAIT):
                # Check actual aspect ratio of returned scaled image
                if img.format.width >= img.format.height:
                    self.display_width, self.display_height = base_max, base_min
                else:
                    self.display_width, self.display_height = base_min, base_max
        except Exception:
            pass
        return self.display_width, self.display_height

    # ------------------------------------------------------------------
    # Multi-Touch & Key Primitives
    # ------------------------------------------------------------------

    def send_touches(self, touches: List[Tuple[int, float, float, bool]]) -> None:
        """Send one or more concurrent multi-touch points.

        Args:
            touches: List of (slot_id, norm_x [0..1], norm_y [0..1], is_down).
        """
        if not self._running:
            return
        w = max(1, self.display_width)
        h = max(1, self.display_height)
        proto_touches = []
        for slot_id, nx, ny, is_down in touches:
            px = max(0, min(w - 1, int(round(nx * w))))
            py = max(0, min(h - 1, int(round(ny * h))))
            proto_touches.append(
                pb2.Touch(
                    x=px,
                    y=py,
                    identifier=slot_id,
                    pressure=1024 if is_down else 0,
                    touch_major=12 if is_down else 0,
                    touch_minor=12 if is_down else 0,
                    expiration=pb2.Touch.NEVER_EXPIRE,
                )
            )
        evt = pb2.InputEvent(touch_event=pb2.TouchEvent(touches=proto_touches, display=0))
        self._input_queue.put(evt)

    def send_android_key(self, w3c_key: str) -> None:
        """Send a hardware Android key such as GoHome, GoBack, AppSwitch, AudioVolumeUp, AudioVolumeDown."""
        if not self._running:
            return
        evt = pb2.InputEvent(
            key_event=pb2.KeyboardEvent(
                eventType=pb2.KeyboardEvent.keypress,
                key=w3c_key,
            )
        )
        self._input_queue.put(evt)

    def take_screenshot(self, out_path: Path) -> bool:
        """Capture full-resolution lossless PNG directly from GPU framebuffer via gRPC."""
        if self._stub is None or not self.is_connected:
            return False
        try:
            reply = self._stub.getScreenshot(
                pb2.ImageFormat(format=pb2.ImageFormat.PNG),
                timeout=3.0,
            )
            if reply.image:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(reply.image)
                return True
        except Exception:
            pass
        return False

    def trigger_shake(self) -> None:
        """Simulate shaking the phone (useful for games with shake events)."""
        if self._stub is None or not self.is_connected:
            return

        def _shake_worker() -> None:
            try:
                for accel_x in (22.0, -22.0, 18.0, -18.0, 0.0):
                    val = pb2.SensorValue(
                        target=pb2.SensorValue.ACCELERATION,
                        value=pb2.ParameterValue(data=[accel_x, 9.81, 0.0]),
                    )
                    self._stub.setSensor(val, timeout=0.5)
                    time.sleep(0.07)
            except Exception:
                pass

        threading.Thread(target=_shake_worker, daemon=True).start()

    def request_graceful_shutdown(self) -> bool:
        """Ask QEMU host to save quickboot snapshot and terminate cleanly.

        IMPORTANT: Must use TERMINATE (host exit), NEVER SHUTDOWN (guest OS poweroff)!
        Using VmRunState.SHUTDOWN triggers Android guest 'reboot -p' while QEMU saves
        'default_boot', poisoning the snapshot so subsequent boots immediately power off!
        """
        if self._stub is None or not self.is_connected:
            return False
        try:
            self._stub.setVmState(
                pb2.VmRunState(state=pb2.VmRunState.TERMINATE),
                timeout=2.0,
            )
            return True
        except Exception:
            return False
