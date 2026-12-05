"""Entry point for Chill Emu — Lightweight Android Gaming Emulator for PC."""

from __future__ import annotations

import argparse
import ctypes
import faulthandler
import logging
import sys
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from chill_emu.backend.sdk_manager import SdkManager
from chill_emu.config import LOGS_DIR, AppSettings, ensure_dirs, find_android_sdk, find_avd_home
from chill_emu.ui.main_window import MainWindow

_log = logging.getLogger("chill_emu")
_native_crash_file = None


def _setup_diagnostics() -> None:
    """Persistent app log + native crash dump so unexpected exits can always be diagnosed."""
    global _native_crash_file
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / "chill_emu_app.log"
    try:
        if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
            log_path.replace(LOGS_DIR / "chill_emu_app.old.log")
    except OSError:
        pass
    logging.basicConfig(
        filename=str(log_path),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(threadName)s] %(message)s",
        encoding="utf-8",
    )
    try:
        _native_crash_file = open(LOGS_DIR / "chill_emu_native_crash.log", "a", encoding="utf-8")
        faulthandler.enable(_native_crash_file, all_threads=True)
    except OSError:
        pass

    def _excepthook(exc_type, exc, tb) -> None:
        _log.error("Unhandled exception:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))

    def _thread_excepthook(args) -> None:
        _log.error(
            "Unhandled exception in thread %s:\n%s",
            getattr(args.thread, "name", "?"),
            "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)),
        )

    def _qt_handler(mode, _ctx, message) -> None:
        if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            _log.warning("Qt: %s", message)

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    qInstallMessageHandler(_qt_handler)
    _log.info("===== Chill Emu start (pid=%s, argv=%s) =====", __import__("os").getpid(), sys.argv)


def _set_windows_app_id() -> None:
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SJ.ChillEmu.Gaming.1")
    except Exception:
        pass


def main() -> int:
    if sys.stdout is None:
        sys.stdout = open(__import__("os").devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(__import__("os").devnull, "w", encoding="utf-8")

    parser = argparse.ArgumentParser(description="Chill Emu - Lightweight Android Gaming Emulator")
    parser.add_argument("--avd", type=str, default="", help="AVD instance name to select")
    parser.add_argument("--autostart", action="store_true", help="Automatically boot the AVD on launch")
    parser.add_argument(
        "--readonly",
        action="store_true",
        help="Boot AVD in shared read-only multi-session mode (0GB extra disk, preserves base login)",
    )
    args = parser.parse_args()

    _set_windows_app_id()
    ensure_dirs()
    _setup_diagnostics()

    app = QApplication(sys.argv)
    app.setApplicationName("Chill Emu")
    app.aboutToQuit.connect(
        lambda: _log.info("QApplication.aboutToQuit\n%s", "".join(traceback.format_stack(limit=8)))
    )
    app.lastWindowClosed.connect(lambda: _log.info("QApplication.lastWindowClosed"))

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

    sdk = SdkManager(sdk_path, avd_home=find_avd_home(settings.avd_home_path))
    win = MainWindow(
        sdk=sdk,
        settings=settings,
        initial_avd=args.avd or None,
        autostart=args.autostart,
        force_read_only=args.readonly,
    )
    win.show()
    rc = app.exec()
    _log.info("app.exec() returned rc=%s", rc)
    del win
    del app
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
