"""Entry point for Chill Emu — Lightweight Android Gaming Emulator for PC."""

from __future__ import annotations

import argparse
import ctypes
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from chill_emu.backend.sdk_manager import SdkManager
from chill_emu.config import AppSettings, ensure_dirs, find_android_sdk
from chill_emu.ui.main_window import MainWindow


def _set_windows_app_id() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SJ.ChillEmu.Gaming.1")
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Chill Emu - Lightweight Android Gaming Emulator")
    parser.add_argument("--avd", type=str, default="", help="AVD instance name to select")
    parser.add_argument("--autostart", action="store_true", help="Automatically boot the AVD on launch")
    args = parser.parse_args()

    _set_windows_app_id()
    ensure_dirs()

    app = QApplication(sys.argv)
    app.setApplicationName("Chill Emu")

    settings = AppSettings.load()
    sdk_path = Path(settings.sdk_path) if settings.sdk_path else find_android_sdk()

    if not sdk_path or not (sdk_path / "emulator" / "emulator.exe").exists():
        chosen = QFileDialog.getExistingDirectory(
            None,
            "Chọn thư mục Android SDK (chứa emulator/emulator.exe)",
            str(Path.home() / "AppData" / "Local" / "Android"),
        )
        if not chosen or not (Path(chosen) / "emulator" / "emulator.exe").exists():
            QMessageBox.critical(
                None,
                "Không tìm thấy Android SDK",
                "Không tìm thấy emulator.exe trong thư mục đã chọn.",
            )
            return 1
        sdk_path = Path(chosen)
        settings.sdk_path = str(sdk_path)
        settings.save()

    sdk = SdkManager(sdk_path)
    win = MainWindow(
        sdk=sdk,
        settings=settings,
        initial_avd=args.avd or None,
        autostart=args.autostart,
    )
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
