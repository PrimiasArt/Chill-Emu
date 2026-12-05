"""Build standalone Windows executable (ChillEmu.exe) using PyInstaller.

Usage:
    .venv\\Scripts\\python.exe build_exe.py            # Fast --onedir build -> dist/ChillEmu/ChillEmu.exe
    .venv\\Scripts\\python.exe build_exe.py --onefile  # Single-file build   -> dist/ChillEmu.exe
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import struct
import sys


ROOT = Path(__file__).resolve().parent
ASSETS_DIR = ROOT / "assets"
ICO_PATH = ASSETS_DIR / "chill_emu.ico"


def generate_app_ico(out_path: Path = ICO_PATH) -> Path:
    """Render crisp multi-size Chill Emu gaming icon (.ico) via PySide6 QPainter (zero extra deps)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QBuffer, QIODevice, QPoint, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPen

    _app = QGuiApplication.instance() or QGuiApplication([])
    out_path.parent.mkdir(parents=True, exist_ok=True)

    sizes = (16, 32, 48, 64, 128, 256)
    png_blobs: list[tuple[int, bytes]] = []

    for sz in sizes:
        img = QImage(sz, sz, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)

        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pad = max(1.0, sz * 0.06)
        rect_sz = sz - 2.0 * pad
        radius = sz * 0.22

        grad = QLinearGradient(pad, pad, sz - pad, sz - pad)
        grad.setColorAt(0.0, QColor("#0284c7"))
        grad.setColorAt(1.0, QColor("#0f172a"))
        p.setBrush(grad)
        pen = QPen(QColor("#38bdf8"))
        pen.setWidthF(max(1.0, sz * 0.04))
        p.setPen(pen)
        p.drawRoundedRect(int(pad), int(pad), int(rect_sz), int(rect_sz), radius, radius)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#38bdf8"))
        tri = [
            QPoint(int(sz * 0.37), int(sz * 0.28)),
            QPoint(int(sz * 0.72), int(sz * 0.50)),
            QPoint(int(sz * 0.37), int(sz * 0.72)),
        ]
        p.drawPolygon(tri)
        p.end()

        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        png_blobs.append((sz, bytes(buf.data())))

    header = struct.pack("<HHH", 0, 1, len(png_blobs))
    offset = 6 + 16 * len(png_blobs)
    entries = bytearray()
    payload = bytearray()

    for sz, blob in png_blobs:
        dim = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset))
        payload.extend(blob)
        offset += len(blob)

    out_path.write_bytes(bytes(header) + bytes(entries) + bytes(payload))
    return out_path


def build(onefile: bool = False) -> Path:
    import PyInstaller.__main__

    ico = generate_app_ico()
    dist_dir = ROOT / "dist"
    build_dir = ROOT / "build"

    pyi_args = [
        str(ROOT / "main.py"),
        "--name=ChillEmu",
        "--noconsole",
        "--noconfirm",
        "--clean",
        f"--icon={ico}",
        f"--distpath={dist_dir}",
        f"--workpath={build_dir / 'work'}",
        f"--specpath={build_dir}",
        "--onedir" if not onefile else "--onefile",
        "--hidden-import=PySide6.QtSvg",
        "--hidden-import=grpc._cython.cygrpc",
        "--collect-submodules=chill_emu.proto",
        # Keep bundle lean & fast by excluding unused heavy modules
        "--exclude-module=tkinter",
        "--exclude-module=unittest",
        "--exclude-module=PySide6.QtNetwork",
        "--exclude-module=PySide6.QtQml",
        "--exclude-module=PySide6.QtQuick",
        "--exclude-module=PySide6.QtOpenGL",
        "--exclude-module=PySide6.QtSql",
        "--exclude-module=PySide6.QtTest",
    ]
    PyInstaller.__main__.run(pyi_args)

    exe_path = (dist_dir / "ChillEmu.exe") if onefile else (dist_dir / "ChillEmu" / "ChillEmu.exe")
    if not exe_path.exists():
        raise FileNotFoundError(f"Build failed — missing {exe_path}")
    print(f"Built executable: {exe_path} ({exe_path.stat().st_size / (1024 * 1024):.1f} MB)")
    return exe_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build ChillEmu.exe standalone Windows binary")
    parser.add_argument("--onefile", action="store_true", help="Package into a single ChillEmu.exe file")
    args = parser.parse_args()
    build(onefile=args.onefile)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
