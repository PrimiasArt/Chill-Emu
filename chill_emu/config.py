"""Configuration, path discovery, and persistent user settings for Chill Emu."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, Optional


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
KEYMAPS_DIR = DATA_DIR / "keymaps"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
SETTINGS_FILE = DATA_DIR / "settings.json"


def ensure_dirs() -> None:
    """Ensure local data directories exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    KEYMAPS_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)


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


def find_avd_home() -> Path:
    """Locate the directory storing AVD .ini and .avd folders."""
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

    gpu_mode: str = "host"        # host, vulkan, angle_indirect, swiftshader_indirect
    vsync_fps: int = 60           # 30 (Eco grinding), 60 (Balanced), 120 (High FPS)
    read_only: bool = False
    keymap_profile: str = "default_landscape"
    orientation_lock: str = "auto"  # "auto" | "landscape" | "portrait"


@dataclass
class AppSettings:
    """Global user preferences for Chill Emu."""

    sdk_path: str = ""
    last_avd: str = ""
    keymap_enabled: bool = True
    show_keymap_hints: bool = True
    hint_opacity: float = 0.45
    sidebar_Visible: bool = True
    auto_resize_window: bool = True
    boss_key: str = "F10"
    instance_overrides: Dict[str, Dict] = field(default_factory=dict)
    package_profiles: Dict[str, str] = field(default_factory=dict)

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
