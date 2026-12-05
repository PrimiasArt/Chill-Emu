"""Configuration, path discovery, and persistent user settings for Chill Emu."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


def _resolve_project_root() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if exe_dir.parent.name.lower() == "dist" and (exe_dir.parent.parent / "data").is_dir():
            return exe_dir.parent.parent
        return exe_dir
    return Path(__file__).resolve().parent.parent


def build_self_command(*extra_args: str) -> List[str]:
    """Return command list to spawn another Chill Emu window in both script and frozen .exe modes."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *extra_args]
    return [sys.executable, str(PROJECT_ROOT / "main.py"), *extra_args]


PROJECT_ROOT = _resolve_project_root()
DATA_DIR = PROJECT_ROOT / "data"
KEYMAPS_DIR = DATA_DIR / "keymaps"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
LOGS_DIR = DATA_DIR / "logs"
SETTINGS_FILE = DATA_DIR / "settings.json"
VAULT_FILE = DATA_DIR / "vault.dpapi.json"


def ensure_dirs() -> None:
    """Ensure local data directories exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    KEYMAPS_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def find_android_sdk() -> Optional[Path]:
    """Locate the Android SDK installation on Windows."""
    candidates = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"),
        str(Path.home() / "AppData" / "Local" / "Android" / "Sdk"),
        r"C:\Android\Sdk",
    ]
    for raw in candidates:
        if not raw:
            continue
        path = Path(raw)
        if (path / "emulator" / "emulator.exe").exists():
            return path
    return None


def find_avd_home(custom_path: str = "") -> Path:
    """Locate the directory storing AVD .ini and .avd folders (supports Portable Vault)."""
    if custom_path and custom_path.strip():
        p = Path(custom_path.strip())
        p.mkdir(parents=True, exist_ok=True)
        return p
    env_avd = os.environ.get("ANDROID_AVD_HOME")
    if env_avd and Path(env_avd).exists():
        return Path(env_avd)
    env_sdk_home = os.environ.get("ANDROID_EMULATOR_HOME")
    if env_sdk_home and (Path(env_sdk_home) / "avd").exists():
        return Path(env_sdk_home) / "avd"
    return Path.home() / ".android" / "avd"


@dataclass
class InstanceOverrides:
    """Per-AVD launch settings managed by Chill Emu."""

    gpu_mode: str = "host"              # host, vulkan, angle_indirect, swiftshader_indirect
    vsync_fps: int = 60                 # 30 (Eco grinding), 60 (Balanced), 120 (High FPS)
    read_only: bool = False
    no_audio: bool = False              # Eco AFK mode: mute/disable QEMU audio backend
    low_ram_mode: bool = False          # Android -lowram mode (trims ~500MB guest background services)
    no_snapshot_save: bool = False      # Skip RAM/disk spike on exit for weak PCs
    auto_ram_clamp: bool = True         # Dynamically clamp guest RAM if host free RAM is tight
    throttle_when_hidden: bool = True   # Lower QEMU priority when minimized/hidden to tray
    keymap_profile: str = "default_landscape"
    orientation_lock: str = "auto"      # "auto" | "landscape" | "portrait"


@dataclass
class AppSettings:
    """Global user preferences for Chill Emu."""

    sdk_path: str = ""
    avd_home_path: str = ""
    last_avd: str = ""
    keymap_enabled: bool = True
    show_keymap_hints: bool = True
    hint_opacity: float = 0.45
    sidebar_visible: bool = True
    auto_resize_window: bool = True
    show_perf_hud: bool = False
    close_to_tray: bool = False
    screenshots_dir: str = ""
    hotkey_fullscreen: str = "F11"
    hotkey_hints: str = "F12"
    boss_key: str = "F10"
    multi_sync_enabled: bool = False
    instance_overrides: Dict[str, Dict] = field(default_factory=dict)
    package_profiles: Dict[str, str] = field(default_factory=dict)

    def resolved_screenshots_dir(self) -> Path:
        if self.screenshots_dir:
            p = Path(self.screenshots_dir)
            p.mkdir(parents=True, exist_ok=True)
            return p
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        return SCREENSHOTS_DIR

    @classmethod
    def load(cls) -> "AppSettings":
        ensure_dirs()
        sdk = find_android_sdk()
        default_sdk = str(sdk) if sdk else ""
        if not SETTINGS_FILE.exists():
            settings = cls(sdk_path=default_sdk)
            settings.save()
            return settings
        try:
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            # Backward-compatible migration for legacy typo 'sidebar_Visible'
            if "sidebar_Visible" in raw and "sidebar_visible" not in raw:
                raw["sidebar_visible"] = bool(raw.pop("sidebar_Visible"))
            if not raw.get("sdk_path") and default_sdk:
                raw["sdk_path"] = default_sdk
            valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
            filtered = {k: v for k, v in raw.items() if k in valid_keys}
            return cls(**filtered)
        except Exception:
            return cls(sdk_path=default_sdk)

    def save(self) -> None:
        ensure_dirs()
        SETTINGS_FILE.write_text(
            json.dumps(asdict(self), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def get_overrides(self, avd_name: str) -> InstanceOverrides:
        data = self.instance_overrides.get(avd_name, {})
        valid = {f.name for f in InstanceOverrides.__dataclass_fields__.values()}
        return InstanceOverrides(**{k: v for k, v in data.items() if k in valid})

    def set_overrides(self, avd_name: str, overrides: InstanceOverrides) -> None:
        self.instance_overrides[avd_name] = asdict(overrides)
        self.save()
