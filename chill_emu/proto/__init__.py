"""Compiled Android Emulator gRPC protobuf bindings."""

from pathlib import Path
import sys

_PROTO_DIR = str(Path(__file__).resolve().parent)
if _PROTO_DIR not in sys.path:
    sys.path.insert(0, _PROTO_DIR)

# Register top-level module aliases so generated *_pb2_grpc imports work in frozen PyInstaller .exe
from chill_emu.proto import emulator_controller_pb2 as _emu_pb2
from chill_emu.proto import ui_controller_service_pb2 as _ui_pb2

sys.modules.setdefault("emulator_controller_pb2", _emu_pb2)
sys.modules.setdefault("ui_controller_service_pb2", _ui_pb2)
