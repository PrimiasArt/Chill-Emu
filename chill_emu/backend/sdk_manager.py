"""Android SDK, Gaming AVD Instance Manager, and ADB helper utilities."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from chill_emu.backend.adb_client import AdbClient
from chill_emu.backend.win32_embed import get_host_memory_mb
from chill_emu.config import find_avd_home


@dataclass
class SystemImageInfo:
    """Installed Android system image metadata."""

    rel_path: str          # e.g. system-images\android-34\google_apis_playstore\x86_64\
    api_level: str         # e.g. "34" or "37.0"
    tag_id: str            # e.g. "google_apis_playstore"
    abi: str               # e.g. "x86_64"
    display_name: str      # Human-readable label
    has_playstore: bool
    is_16k_page: bool


@dataclass
class AvdInfo:
    """Configured Android Virtual Device (instance) metadata."""

    name: str
    display_name: str
    ini_path: Path
    avd_dir: Path
    width: int
    height: int
    dpi: int
    cpu_cores: int
    ram_mb: int
    orientation: str
    has_playstore: bool
    sysdir: str
    target: str


@dataclass
class AndroidRuntimeState:
    """Live state of the running Android guest (foreground app, requested orientation, IME keyboard)."""

    foreground_package: str = ""
    last_orientation: int = -1
    cur_width: int = 0
    cur_height: int = 0
    ime_visible: bool = False

    @property
    def desired_orientation(self) -> str:
        """Return 'portrait', 'landscape', or 'unspecified' based on foreground app request."""
        # ActivityInfo.SCREEN_ORIENTATION_* constants:
        # Portrait family: 1 (PORTRAIT), 5 (NOSENSOR - native portrait panel), 7 (SENSOR_PORTRAIT), 9 (REVERSE_PORTRAIT), 12 (USER_PORTRAIT)
        if self.last_orientation in (1, 5, 7, 9, 12):
            return "portrait"
        # Landscape family: 0 (LANDSCAPE), 6 (SENSOR_LANDSCAPE), 8 (REVERSE_LANDSCAPE), 11 (USER_LANDSCAPE)
        if self.last_orientation in (0, 6, 8, 11):
            return "landscape"
        return "unspecified"

    @property
    def is_system_or_store(self) -> bool:
        """Return True when user is in Play Store, Google Sign-In, Browser, Settings, or Launcher."""
        pkg = self.foreground_package.lower()
        if not pkg:
            return False
        non_game_prefixes = (
            "com.android.vending",
            "com.google.android.gms",
            "com.google.android.gsf",
            "com.google.android.apps.nexuslauncher",
            "com.android.launcher",
            "com.android.settings",
            "com.android.chrome",
            "com.google.android.webview",
            "com.google.android.packageinstaller",
            "com.android.permissioncontroller",
            "com.google.android.permissioncontroller",
            "com.google.android.inputmethod",
            "com.google.android.googlequicksearchbox",
        )
        return pkg.startswith(non_game_prefixes)


@dataclass(frozen=True)
class PerformancePreset:
    """Hardware profile preset for creating or tuning gaming instances."""

    key: str
    label: str
    description: str
    cpu_cores: int
    ram_mb: int
    width: int
    height: int
    dpi: int
    vsync_fps: int


PRESETS: Dict[str, PerformancePreset] = {
    "potato": PerformancePreset(
        key="potato",
        label="Máy Yếu / RAM 4–8GB (540p • Siêu Nhẹ)",
        description="2 nhân CPU • 1536 MB RAM • 960x540 • 30 FPS • Android Low-RAM — Dành riêng cho máy yếu / iGPU",
        cpu_cores=2,
        ram_mb=1536,
        width=960,
        height=540,
        dpi=213,
        vsync_fps=30,
    ),
    "eco": PerformancePreset(
        key="eco",
        label="Treo máy / Nhiều Acc (Eco 720p • 2GB)",
        description="2 nhân CPU • 2048 MB RAM • 1280x720 • 30 FPS — Nhẹ nhàng để chạy nhiều tab cày cuốc",
        cpu_cores=2,
        ram_mb=2048,
        width=1280,
        height=720,
        dpi=240,
        vsync_fps=30,
    ),
    "balanced": PerformancePreset(
        key="balanced",
        label="Cân bằng / Chơi Mượt (900p • 4GB)",
        description="4 nhân CPU • 4096 MB RAM • 1600x900 • 60 FPS — Tối ưu cho máy >= 12GB RAM",
        cpu_cores=4,
        ram_mb=4096,
        width=1600,
        height=900,
        dpi=280,
        vsync_fps=60,
    ),
    "ultra": PerformancePreset(
        key="ultra",
        label="Cấu hình Cao / 120 FPS (Full HD • 6GB)",
        description="6 nhân CPU • 6144 MB RAM • 1920x1080 • 120 FPS — Dành cho PC >= 16GB RAM + GPU rời",
        cpu_cores=6,
        ram_mb=6144,
        width=1920,
        height=1080,
        dpi=320,
        vsync_fps=120,
    ),
}


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _parse_kv_file(path: Path) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if not path.exists():
        return result
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        result[k.strip()] = v.strip()
    return result


class SdkManager:
    """Discovers system images, creates/clones gaming AVDs, and runs ADB actions."""

    def __init__(self, sdk_path: Path, avd_home: Optional[Path] = None) -> None:
        self.sdk_path = sdk_path
        self.avd_home = avd_home if avd_home is not None else find_avd_home()
        self.adb = AdbClient(adb_exe=self.adb_exe)

    def set_avd_home(self, custom_path: str = "") -> Path:
        """Switch active AVD storage directory (Portable Vault support)."""
        self.avd_home = find_avd_home(custom_path)
        self.avd_home.mkdir(parents=True, exist_ok=True)
        return self.avd_home

    def close_adb(self, serial: Optional[str] = None) -> None:
        """Close persistent ADB shell connection(s)."""
        if serial:
            self.adb.close_serial(serial)
        else:
            self.adb.close_all()

    def clear_avd_snapshots(self, avd_name: str) -> bool:
        """Remove Quickboot snapshots of an AVD to recover from corrupt snapshot states."""
        snap_dir = self.avd_home / f"{avd_name}.avd" / "snapshots"
        if snap_dir.exists():
            shutil.rmtree(snap_dir, ignore_errors=True)
            return True
        return False

    def get_avd_disk_usage_mb(self, avd: AvdInfo) -> float:
        """Return total size of an AVD folder in MB."""
        total = 0
        try:
            for root, _dirs, files in os.walk(avd.avd_dir):
                for fn in files:
                    try:
                        total += os.path.getsize(os.path.join(root, fn))
                    except OSError:
                        pass
        except OSError:
            pass
        return total / (1024.0 * 1024.0)

    @property
    def emulator_exe(self) -> Path:
        return self.sdk_path / "emulator" / "emulator.exe"

    @property
    def adb_exe(self) -> Path:
        return self.sdk_path / "platform-tools" / "adb.exe"

    @property
    def sdkmanager_bat(self) -> Optional[Path]:
        direct = self.sdk_path / "cmdline-tools" / "latest" / "bin" / "sdkmanager.bat"
        if direct.exists():
            return direct
        matches = list((self.sdk_path / "cmdline-tools").rglob("sdkmanager.bat"))
        return matches[0] if matches else None

    def list_system_images(self) -> List[SystemImageInfo]:
        """Scan installed system-images in the Android SDK."""
        sys_root = self.sdk_path / "system-images"
        images: List[SystemImageInfo] = []
        if not sys_root.exists():
            return images

        for prop_file in sys_root.rglob("source.properties"):
            img_dir = prop_file.parent
            if not (img_dir / "system.img").exists():
                continue
            props = _parse_kv_file(prop_file)
            api = props.get("AndroidVersion.ApiLevel", img_dir.parent.parent.name.replace("android-", ""))
            tag_id = props.get("SystemImage.TagId", img_dir.parent.name)
            abi = props.get("SystemImage.Abi", img_dir.name)
            tag_disp = props.get("SystemImage.TagDisplay", tag_id)
            has_play = "playstore" in tag_id.lower() or "playstore" in img_dir.parent.name.lower()
            is_16k = "16k" in tag_id.lower() or "ps16k" in img_dir.parent.name.lower()

            rel = str(img_dir.relative_to(self.sdk_path)).replace("/", "\\")
            if not rel.endswith("\\"):
                rel += "\\"

            badge = "Google Play" if has_play else "AOSP/Google APIs"
            page_note = " [16KB Page]" if is_16k else " [4KB Chuẩn Game]"
            disp = f"Android API {api} ({abi}) - {badge}{page_note} ({tag_disp})"
            images.append(
                SystemImageInfo(
                    rel_path=rel,
                    api_level=api,
                    tag_id=tag_id,
                    abi=abi,
                    display_name=disp,
                    has_playstore=has_play,
                    is_16k_page=is_16k,
                )
            )

        # Prefer Play Store + 4KB page size + lightweight stable API (31..34) ahead of heavy preview APIs (36+)
        def _img_sort_key(x: SystemImageInfo) -> tuple:
            try:
                api_num = float(x.api_level)
            except ValueError:
                api_num = 99.0
            is_heavy_preview = api_num >= 36.0
            return (not x.has_playstore, x.is_16k_page, is_heavy_preview, api_num)

        images.sort(key=_img_sort_key)
        return images

    def list_avds(self) -> List[AvdInfo]:
        """List all configured AVD instances and their hardware parameters."""
        self.avd_home.mkdir(parents=True, exist_ok=True)
        avds: List[AvdInfo] = []
        for ini_file in sorted(self.avd_home.glob("*.ini")):
            ini_kv = _parse_kv_file(ini_file)
            name = ini_file.stem
            avd_dir = Path(ini_kv.get("path", str(self.avd_home / f"{name}.avd")))
            cfg_file = avd_dir / "config.ini"
            if not cfg_file.exists():
                continue
            cfg = _parse_kv_file(cfg_file)
            width = int(cfg.get("hw.lcd.width", "1600") or 1600)
            height = int(cfg.get("hw.lcd.height", "900") or 900)
            dpi = int(cfg.get("hw.lcd.density", "280") or 280)
            cores = int(cfg.get("hw.cpu.ncore", "4") or 4)
            ram = int(cfg.get("hw.ramSize", "4096") or 4096)
            orient = cfg.get("hw.initialOrientation", "landscape")
            play = cfg.get("PlayStore.enabled", "false").lower() in ("true", "yes", "1")
            avds.append(
                AvdInfo(
                    name=name,
                    display_name=cfg.get("avd.ini.displayname", name),
                    ini_path=ini_file,
                    avd_dir=avd_dir,
                    width=width,
                    height=height,
                    dpi=dpi,
                    cpu_cores=cores,
                    ram_mb=ram,
                    orientation=orient,
                    has_playstore=play,
                    sysdir=cfg.get("image.sysdir.1", ""),
                    target=cfg.get("target", ini_kv.get("target", "android-34")),
                )
            )
        # Put ChillEmu_* instances first
        avds.sort(key=lambda a: (not a.name.startswith("ChillEmu"), a.name))
        return avds

    def create_gaming_avd(
        self,
        name: str,
        display_name: str,
        image: SystemImageInfo,
        cpu_cores: int = 4,
        ram_mb: int = 4096,
        width: int = 1600,
        height: int = 900,
        dpi: int = 280,
        data_gb: int = 16,
    ) -> AvdInfo:
        """Create a frameless, landscape-ready Gaming AVD with Google Play enabled."""
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", name.strip())
        if not safe_name:
            raise ValueError("Tên máy ảo không hợp lệ.")

        self.avd_home.mkdir(parents=True, exist_ok=True)
        ini_path = self.avd_home / f"{safe_name}.ini"
        avd_dir = self.avd_home / f"{safe_name}.avd"
        avd_dir.mkdir(parents=True, exist_ok=True)

        target_str = f"android-{image.api_level}"
        ini_content = (
            "avd.ini.encoding=UTF-8\n"
            f"path={avd_dir}\n"
            f"path.rel=avd\\{safe_name}.avd\n"
            f"target={target_str}\n"
        )
        ini_path.write_text(ini_content, encoding="utf-8")

        # Configure native Phone portrait panel (min_dim x max_dim) with cutout-free device
        # so BOTH Portrait (9:16) and Landscape (16:9) Google Play games render 100% fullscreen without letterboxing!
        short_side, long_side = (min(width, height), max(width, height))
        play_str = "true" if image.has_playstore else "false"
        tag_id = "google_apis_playstore" if image.has_playstore else "google_apis"
        tag_display = "Google APIs PlayStore" if image.has_playstore else "Google APIs"
        heap_mb = max(192, min(768, ram_mb // 8))

        config_lines = [
            f"AvdId={safe_name}",
            f"PlayStore.enabled={play_str}",
            f"abi.type={image.abi}",
            f"avd.ini.displayname={display_name}",
            "avd.ini.encoding=UTF-8",
            f"disk.dataPartition.size={data_gb}G",
            "fastboot.chosenSnapshotFile=",
            "fastboot.forceChosenSnapshotBoot=no",
            "fastboot.forceColdBoot=no",
            "fastboot.forceFastBoot=yes",
            "hw.accelerometer=yes",
            "hw.arc=false",
            "hw.audioInput=yes",
            "hw.battery=yes",
            "hw.camera.back=none",
            "hw.camera.front=none",
            f"hw.cpu.arch={image.abi}",
            f"hw.cpu.ncore={cpu_cores}",
            "hw.dPad=no",
            "hw.device.manufacturer=Google",
            "hw.device.name=Nexus 5X",
            "hw.gps=yes",
            "hw.gpu.enabled=yes",
            "hw.gpu.mode=host",
            "hw.gyroscope=yes",
            "hw.initialOrientation=portrait",
            "hw.keyboard=yes",
            f"hw.lcd.density={dpi}",
            f"hw.lcd.height={long_side}",
            f"hw.lcd.width={short_side}",
            "hw.mainKeys=no",
            f"hw.ramSize={ram_mb}",
            "hw.sdCard=yes",
            "hw.sensors.light=no",
            "hw.sensors.magnetic_field=no",
            "hw.sensors.orientation=yes",
            "hw.sensors.pressure=no",
            "hw.sensors.proximity=no",
            "hw.trackBall=no",
            f"image.sysdir.1={image.rel_path}",
            "runtime.network.latency=none",
            "runtime.network.speed=full",
            "sdcard.size=1024M",
            "showDeviceFrame=no",
            "skin.dynamic=no",
            f"skin.name={short_side}x{long_side}",
            "skin.path=_no_skin",
            f"tag.display={tag_display}",
            f"tag.id={tag_id}",
            f"target={target_str}",
            f"vm.heapSize={heap_mb}",
        ]
        (avd_dir / "config.ini").write_text("\n".join(config_lines) + "\n", encoding="utf-8")

        return AvdInfo(
            name=safe_name,
            display_name=display_name,
            ini_path=ini_path,
            avd_dir=avd_dir,
            width=short_side,
            height=long_side,
            dpi=dpi,
            cpu_cores=cpu_cores,
            ram_mb=ram_mb,
            orientation="portrait",
            has_playstore=image.has_playstore,
            sysdir=image.rel_path,
            target=target_str,
        )

    def update_avd_hardware(
        self,
        avd_name: str,
        cpu_cores: int,
        ram_mb: int,
        width: int,
        height: int,
        dpi: int,
    ) -> None:
        """Update CPU, RAM, Resolution, and DPI of an existing AVD."""
        avd_dir = self.avd_home / f"{avd_name}.avd"
        cfg_file = avd_dir / "config.ini"
        if not cfg_file.exists():
            raise FileNotFoundError(f"Không tìm thấy cấu hình máy ảo {avd_name}")

        cfg = _parse_kv_file(cfg_file)
        short_side, long_side = (min(width, height), max(width, height))
        cfg["hw.cpu.ncore"] = str(cpu_cores)
        cfg["hw.ramSize"] = str(ram_mb)
        cfg["hw.lcd.width"] = str(short_side)
        cfg["hw.lcd.height"] = str(long_side)
        cfg["hw.lcd.density"] = str(dpi)
        cfg["hw.initialOrientation"] = "portrait"
        # Preserve existing device fingerprint so Google Play Services never invalidates login tokens!
        cur_dev = cfg.get("hw.device.name", "")
        if not cur_dev or cur_dev in ("pixel_tablet", "galaxy_tab_gaming"):
            cfg["hw.device.manufacturer"] = "Google"
            cfg["hw.device.name"] = "Nexus 5X"
        cfg["showDeviceFrame"] = "no"
        cfg["skin.dynamic"] = "no"
        cfg["skin.name"] = f"{short_side}x{long_side}"
        cfg["skin.path"] = "_no_skin"
        cfg["hw.gpu.enabled"] = "yes"
        cfg["hw.gpu.mode"] = "host"
        cfg["vm.heapSize"] = str(max(192, min(768, ram_mb // 8)))

        lines = [f"{k}={v}" for k, v in sorted(cfg.items())]
        cfg_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Remove cached hardware-qemu.ini / multi-display overrides if stopped so new res applies cleanly
        emu_user_ini = avd_dir / "emulator-user.ini"
        if emu_user_ini.exists():
            try:
                emu_user_ini.unlink()
            except OSError:
                pass

    def delete_avd(self, avd_name: str) -> None:
        """Delete an AVD .ini and .avd folder."""
        ini_path = self.avd_home / f"{avd_name}.ini"
        avd_dir = self.avd_home / f"{avd_name}.avd"
        if ini_path.exists():
            ini_path.unlink()
        if avd_dir.exists():
            shutil.rmtree(avd_dir, ignore_errors=True)

    def clone_avd(
        self,
        source_avd: AvdInfo,
        new_name: str,
        display_name: Optional[str] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> AvdInfo:
        """Clone an existing AVD (preserving installed games & Play Store data, skipping locks/snapshots)."""
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", new_name.strip())
        if not safe_name:
            raise ValueError("Tên máy ảo bản sao không hợp lệ.")
        dst_ini = self.avd_home / f"{safe_name}.ini"
        dst_dir = self.avd_home / f"{safe_name}.avd"
        if dst_dir.exists() or dst_ini.exists():
            raise FileExistsError(f"Máy ảo '{safe_name}' đã tồn tại.")

        if on_progress:
            on_progress(f"Đang nhân bản dữ liệu từ {source_avd.name} -> {safe_name}...")

        def _ignore_ephemeral(_dirpath: str, names: List[str]) -> List[str]:
            skip = []
            for n in names:
                low = n.lower()
                if low == "snapshots" or low.endswith(".lock") or low == "emulator-user.ini":
                    skip.append(n)
            return skip

        shutil.copytree(source_avd.avd_dir, dst_dir, ignore=_ignore_ephemeral)

        # Update config.ini identity fields
        cfg_file = dst_dir / "config.ini"
        disp = (display_name or f"{safe_name} (Clone)").strip()
        if cfg_file.exists():
            cfg = _parse_kv_file(cfg_file)
            cfg["AvdId"] = safe_name
            cfg["avd.ini.displayname"] = disp
            lines = [f"{k}={v}" for k, v in sorted(cfg.items())]
            cfg_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Write matching .ini pointer
        ini_content = (
            "avd.ini.encoding=UTF-8\n"
            f"path={dst_dir}\n"
            f"path.rel=avd\\{safe_name}.avd\n"
            f"target={source_avd.target}\n"
        )
        dst_ini.write_text(ini_content, encoding="utf-8")

        if on_progress:
            on_progress(f"Đã nhân bản xong máy ảo {safe_name}!")

        for avd in self.list_avds():
            if avd.name == safe_name:
                return avd
        return AvdInfo(
            name=safe_name,
            display_name=disp,
            ini_path=dst_ini,
            avd_dir=dst_dir,
            width=source_avd.width,
            height=source_avd.height,
            dpi=source_avd.dpi,
            cpu_cores=source_avd.cpu_cores,
            ram_mb=source_avd.ram_mb,
            orientation=source_avd.orientation,
            has_playstore=source_avd.has_playstore,
            sysdir=source_avd.sysdir,
            target=source_avd.target,
        )

    def upgrade_avd_system_image(self, avd_name: str, image: SystemImageInfo) -> AvdInfo:
        """In-place Android OS upgrade preserving userdata (Google login, 2FA trust, installed games)."""
        ini_path = self.avd_home / f"{avd_name}.ini"
        avd_dir = self.avd_home / f"{avd_name}.avd"
        cfg_file = avd_dir / "config.ini"
        if not cfg_file.exists():
            raise FileNotFoundError(f"Không tìm thấy cấu hình máy ảo '{avd_name}'.")

        target_str = f"android-{image.api_level}"
        play_str = "true" if image.has_playstore else "false"
        tag_id = "google_apis_playstore" if image.has_playstore else "google_apis"
        tag_display = "Google APIs PlayStore" if image.has_playstore else "Google APIs"

        cfg = _parse_kv_file(cfg_file)
        cfg["image.sysdir.1"] = image.rel_path
        cfg["target"] = target_str
        cfg["abi.type"] = image.abi
        cfg["hw.cpu.arch"] = image.abi
        cfg["PlayStore.enabled"] = play_str
        cfg["tag.id"] = tag_id
        cfg["tag.display"] = tag_display
        cfg_file.write_text("\n".join(f"{k}={v}" for k, v in sorted(cfg.items())) + "\n", encoding="utf-8")

        if ini_path.exists():
            ini_kv = _parse_kv_file(ini_path)
            ini_kv["target"] = target_str
            ini_kv.setdefault("path", str(avd_dir))
            ini_path.write_text("\n".join(f"{k}={v}" for k, v in ini_kv.items()) + "\n", encoding="utf-8")

        # Clear old OS snapshots so next boot performs clean Android /data upgrade migration
        self.clear_avd_snapshots(avd_name)
        emu_user = avd_dir / "emulator-user.ini"
        if emu_user.exists():
            try:
                emu_user.unlink()
            except OSError:
                pass

        for refreshed in self.list_avds():
            if refreshed.name == avd_name:
                return refreshed
        raise RuntimeError(f"Không thể đọc lại máy ảo '{avd_name}' sau khi nâng cấp.")

    def export_avd_backup(
        self,
        avd: AvdInfo,
        archive_path: Path,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> Path:
        """Export an AVD (including Google sign-in & game userdata, excluding heavy snapshots) to .zip."""
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        meta = {
            "format": "chillemu_avd_backup_v1",
            "name": avd.name,
            "display_name": avd.display_name,
            "target": avd.target,
        }
        files_to_pack: List[Tuple[Path, str]] = []
        for root, dirs, files in os.walk(avd.avd_dir):
            # Prune snapshots and lock directories
            dirs[:] = [d for d in dirs if d.lower() != "snapshots" and not d.lower().endswith(".lock")]
            for fn in files:
                low = fn.lower()
                if low.endswith((".lock", ".tmp")) or low == "emulator-user.ini":
                    continue
                full_p = Path(root) / fn
                rel_arc = "avd/" + full_p.relative_to(avd.avd_dir).as_posix()
                files_to_pack.append((full_p, rel_arc))

        total = max(1, len(files_to_pack))
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            zf.writestr("chillemu_backup.json", json.dumps(meta, indent=2, ensure_ascii=False))
            for idx, (full_p, rel_arc) in enumerate(files_to_pack, start=1):
                if on_progress:
                    on_progress(f"Đang đóng gói ({idx}/{total}): {full_p.name}...")
                zf.write(full_p, rel_arc)
        return archive_path

    def import_avd_backup(
        self,
        archive_path: Path,
        target_name: Optional[str] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> AvdInfo:
        """Import a .zip AVD backup into current Portable/Default AVD Vault, preserving Google session."""
        if not archive_path.exists():
            raise FileNotFoundError(f"Không tìm thấy file backup: {archive_path}")

        with zipfile.ZipFile(archive_path, "r") as zf:
            names = zf.namelist()
            meta = {}
            if "chillemu_backup.json" in names:
                meta = json.loads(zf.read("chillemu_backup.json").decode("utf-8"))

            raw_name = (target_name or meta.get("name") or archive_path.stem).strip()
            safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", raw_name)
            if not safe_name:
                raise ValueError("Tên máy ảo khôi phục không hợp lệ.")

            self.avd_home.mkdir(parents=True, exist_ok=True)
            dst_ini = self.avd_home / f"{safe_name}.ini"
            dst_dir = self.avd_home / f"{safe_name}.avd"
            if dst_dir.exists() or dst_ini.exists():
                raise FileExistsError(f"Máy ảo '{safe_name}' đã tồn tại trong thư mục lưu trữ.")

            dst_dir.mkdir(parents=True, exist_ok=True)
            avd_members = [m for m in names if m.startswith("avd/") and not m.endswith("/")]
            if not avd_members:
                shutil.rmtree(dst_dir, ignore_errors=True)
                raise ValueError("Gói backup không hợp lệ (thiếu dữ liệu avd/).")

            total = len(avd_members)
            for idx, member in enumerate(avd_members, start=1):
                rel = Path(member[4:])
                if ".." in rel.parts:
                    continue
                out_file = dst_dir / rel
                out_file.parent.mkdir(parents=True, exist_ok=True)
                if on_progress:
                    on_progress(f"Đang khôi phục ({idx}/{total}): {out_file.name}...")
                with zf.open(member, "r") as src_f, out_file.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f, length=1024 * 1024)

        cfg_file = dst_dir / "config.ini"
        target_str = meta.get("target", "android-34")
        if cfg_file.exists():
            cfg = _parse_kv_file(cfg_file)
            target_str = cfg.get("target", target_str)
            orig_name = meta.get("name", safe_name)
            if safe_name != orig_name:
                cfg["AvdId"] = safe_name
                cfg["avd.ini.displayname"] = f"{safe_name} (Restored)"
                cfg_file.write_text("\n".join(f"{k}={v}" for k, v in sorted(cfg.items())) + "\n", encoding="utf-8")

        ini_content = (
            "avd.ini.encoding=UTF-8\n"
            f"path={dst_dir}\n"
            f"path.rel=avd\\{safe_name}.avd\n"
            f"target={target_str}\n"
        )
        dst_ini.write_text(ini_content, encoding="utf-8")

        for avd in self.list_avds():
            if avd.name == safe_name:
                return avd
        raise RuntimeError(f"Không thể nạp máy ảo '{safe_name}' sau khi khôi phục.")

    def ensure_default_gaming_avd(self) -> Optional[AvdInfo]:
        """Ensure at least one ChillEmu_1 AVD exists, automatically sized to Host PC RAM!"""
        avds = self.list_avds()
        for avd in avds:
            if avd.name.startswith("ChillEmu"):
                return avd
        images = self.list_system_images()
        if not images:
            return avds[0] if avds else None

        total_mb, _avail_mb = get_host_memory_mb()
        if total_mb <= 9000:
            preset = PRESETS["potato"]
        elif total_mb <= 13000:
            preset = PRESETS["eco"]
        else:
            preset = PRESETS["balanced"]

        return self.create_gaming_avd(
            name="ChillEmu_1",
            display_name="Chill Emu #1 (Gaming)",
            image=images[0],
            cpu_cores=preset.cpu_cores,
            ram_mb=preset.ram_mb,
            width=preset.width,
            height=preset.height,
            dpi=preset.dpi,
        )

    def install_recommended_gaming_image(
        self,
        package_id: str = "system-images;android-34;google_apis_playstore;x86_64",
        on_output: Optional[Callable[[str], None]] = None,
    ) -> Tuple[bool, str]:
        """Download & install the 4KB-page Android 14 Google Play x86_64 image via sdkmanager."""
        sdkmgr = self.sdkmanager_bat
        if not sdkmgr:
            return False, "Không tìm thấy sdkmanager.bat trong Android SDK."

        cmd = [str(sdkmgr), package_id]
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            # Auto-accept SDK licenses
            if proc.stdin:
                proc.stdin.write("y\ny\ny\ny\n")
                proc.stdin.flush()
                proc.stdin.close()

            tail_lines: List[str] = []
            if proc.stdout:
                for line in proc.stdout:
                    clean = line.strip()
                    if clean:
                        tail_lines.append(clean)
                        tail_lines = tail_lines[-20:]
                        if on_output:
                            on_output(clean)
            rc = proc.wait()
            if rc == 0:
                return True, "Đã tải và cài đặt thành công System Image chuẩn chơi game!"
            return False, "\n".join(tail_lines[-6:]) or f"sdkmanager thoát với mã lỗi {rc}"
        except Exception as exc:
            return False, str(exc)

    def install_package(self, adb_serial: str, package_path: Path) -> Tuple[bool, str]:
        """Install an .apk or .xapk/.apks bundle onto the running emulator via ADB."""
        if not self.adb_exe.exists():
            return False, "Không tìm thấy adb.exe trong platform-tools."

        suffix = package_path.suffix.lower()
        if suffix in (".xapk", ".apks", ".apkm"):
            return self._install_split_bundle(adb_serial, package_path)

        cmd = [str(self.adb_exe), "-s", adb_serial, "install", "-r", "-g", str(package_path)]
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        output = (res.stdout + "\n" + res.stderr).strip()
        if res.returncode == 0 and "Success" in output:
            return True, f"Đã cài đặt thành công {package_path.name}"
        return False, output or "Cài đặt APK thất bại."

    def _install_split_bundle(self, adb_serial: str, archive_path: Path) -> Tuple[bool, str]:
        """Extract .xapk/.apks split APKs + OBBs to a temp dir and run install-multiple."""
        import tempfile

        with tempfile.TemporaryDirectory(prefix="chillemu_xapk_") as tmp:
            tmp_path = Path(tmp)
            try:
                with zipfile.ZipFile(archive_path, "r") as zf:
                    zf.extractall(tmp_path)
            except zipfile.BadZipFile:
                return False, f"File {archive_path.name} không phải định dạng XAPK/ZIP hợp lệ."

            apks = sorted(tmp_path.rglob("*.apk"))
            if not apks:
                return False, f"Không tìm thấy file .apk nào bên trong {archive_path.name}."

            cmd = [str(self.adb_exe), "-s", adb_serial, "install-multiple", "-r", "-g"] + [
                str(p) for p in apks
            ]
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            output = (res.stdout + "\n" + res.stderr).strip()
            if res.returncode != 0 or "Success" not in output:
                return False, output or "Cài đặt gói XAPK thất bại."

            # Push OBB files if bundled under Android/obb/<pkg>/
            obb_root = tmp_path / "Android" / "obb"
            if obb_root.exists():
                subprocess.run(
                    [str(self.adb_exe), "-s", adb_serial, "push", str(obb_root), "/sdcard/Android/"],
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW,
                )
            return True, f"Đã cài đặt gói XAPK thành công ({len(apks)} split APKs)!"

    def get_foreground_package(self, adb_serial: str) -> Optional[str]:
        """Detect the currently active Android app package name via zero-spawn ADB TCP."""
        out = self.adb.shell_persistent(
            adb_serial,
            "dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity'",
            timeout=2.0,
        )
        if not out:
            return None
        for line in out.splitlines():
            if "topResumedActivity" in line or "mResumedActivity" in line:
                m = re.search(r"([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/", line)
                if m:
                    return m.group(1)
        return None

    def ensure_rotatable_phone_panel(self, avd: AvdInfo) -> AvdInfo:
        """Ensure ChillEmu_* AVDs use a rotatable portrait phone panel (short x long) so both 9:16 & 16:9 games work."""
        if not avd.name.startswith("ChillEmu"):
            return avd
        cfg_file = avd.avd_dir / "config.ini"
        if not cfg_file.exists():
            return avd
        cfg = _parse_kv_file(cfg_file)
        w = int(cfg.get("hw.lcd.width", str(avd.width)) or avd.width)
        h = int(cfg.get("hw.lcd.height", str(avd.height)) or avd.height)
        dev_name = cfg.get("hw.device.name", "")
        if w > h or dev_name in ("pixel_tablet", "galaxy_tab_gaming"):
            short_side, long_side = min(w, h), max(w, h)
            self.update_avd_hardware(
                avd_name=avd.name,
                cpu_cores=avd.cpu_cores,
                ram_mb=avd.ram_mb,
                width=short_side,
                height=long_side,
                dpi=avd.dpi,
            )
            # Clear stale snapshot from old tablet geometry so new phone geometry boots cleanly
            snap_dir = avd.avd_dir / "snapshots"
            if snap_dir.exists():
                shutil.rmtree(snap_dir, ignore_errors=True)
            for refreshed in self.list_avds():
                if refreshed.name == avd.name:
                    return refreshed
        return avd

    def configure_guest_auto_rotation(self, adb_serial: str) -> None:
        """Unlock Android WindowManager auto-rotation so apps switch freely between Portrait and Landscape."""
        self.adb.shell_oneshot(
            adb_serial,
            "wm fixed-to-user-rotation disabled; settings put system accelerometer_rotation 1",
            timeout=3.0,
        )

    @staticmethod
    def _parse_runtime_output(output: str) -> AndroidRuntimeState:
        state = AndroidRuntimeState()
        found_orient = False
        for line in output.splitlines():
            s = line.strip()
            if "cur=" in s and "init=" in s and state.cur_width == 0:
                m_cur = re.search(r"cur=(\d+)x(\d+)", s)
                if m_cur:
                    state.cur_width = int(m_cur.group(1))
                    state.cur_height = int(m_cur.group(2))
            elif s.startswith("mLastOrientation=") and not found_orient:
                try:
                    state.last_orientation = int(s.split("=", 1)[1].strip())
                    found_orient = True
                except ValueError:
                    pass
            elif ("mCurrentFocus=Window{" in s or "mFocusedApp=ActivityRecord{" in s) and not state.foreground_package:
                m_pkg = re.search(r"([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/", s)
                if m_pkg:
                    state.foreground_package = m_pkg.group(1)
            elif "mInputShown=true" in s:
                state.ime_visible = True
        return state

    def poll_runtime_state(self, adb_serial: str) -> Optional[AndroidRuntimeState]:
        """Query foreground package, requested orientation, live resolution, and IME via non-PTY ADB TCP."""
        filtered_cmd = (
            "dumpsys window displays | grep -E 'cur=|mLastOrientation=|mCurrentFocus=|mFocusedApp='; "
            "dumpsys input_method | grep -m1 'mInputShown='"
        )
        out = self.adb.shell_oneshot(adb_serial, filtered_cmd, timeout=2.0)
        if out is None:
            return None
        state = self._parse_runtime_output(out)
        if state.cur_width == 0 and not state.foreground_package:
            raw = self.adb.shell_oneshot(
                adb_serial,
                "dumpsys window displays; dumpsys input_method",
                timeout=2.5,
            )
            if not raw:
                return None
            return self._parse_runtime_output(raw)
        return state

    def open_play_store(self, adb_serial: str) -> None:
        """Launch Google Play Store directly inside the emulator."""
        self.adb.shell_oneshot(
            adb_serial,
            "monkey -p com.android.vending -c android.intent.category.LAUNCHER 1",
            timeout=2.0,
        )
