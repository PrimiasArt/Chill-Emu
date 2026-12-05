"""Automated tests for Phase 4: DPAPI Vault, RFC 6238 TOTP, Fingerprint, OTA Upgrade & Portable Backup."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from chill_emu import config as cfg_mod
from chill_emu.backend.credential_vault import CredentialVault, VaultAccount, generate_totp
from chill_emu.backend.emulator_proc import EmulatorLauncher
from chill_emu.backend.sdk_manager import SdkManager, SystemImageInfo, _parse_kv_file
from chill_emu.config import InstanceOverrides
from chill_emu.ui.main_window import MainWindow
from chill_emu.ui.vault_dialog import CredentialVaultDialog


class TestPhase4PersistenceVault(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.app is not None:
            cls.app.processEvents()
            cls.app = None

    def test_dpapi_vault_zero_plaintext_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vpath = Path(tmp) / "vault.dpapi.json"
            vault = CredentialVault(vault_path=vpath)
            acc = VaultAccount(
                label="Google Main",
                username="secret_gamer@gmail.com",
                password="SuperSecretPassword!99",
                totp_secret="JBSWY3DPEHPK3PXP",
            )
            vault.upsert(acc)

            raw_disk = vpath.read_text(encoding="utf-8")
            self.assertNotIn("secret_gamer@gmail.com", raw_disk)
            self.assertNotIn("SuperSecretPassword!99", raw_disk)
            self.assertNotIn("JBSWY3DPEHPK3PXP", raw_disk)

            # Reload in fresh instance -> decrypts cleanly via Windows DPAPI
            vault2 = CredentialVault(vault_path=vpath)
            self.assertEqual(len(vault2.accounts), 1)
            loaded = vault2.accounts[0]
            self.assertEqual(loaded.username, "secret_gamer@gmail.com")
            self.assertEqual(loaded.password, "SuperSecretPassword!99")
            self.assertEqual(loaded.totp_secret, "JBSWY3DPEHPK3PXP")

    def test_rfc6238_totp_standard_vector(self) -> None:
        # RFC 6238 SHA-1 seed "12345678901234567890" -> Base32 GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ
        # At T = 59s, 8-digit RFC code is 94287082 -> 6-digit is 287082, remaining = 1s
        secret = "gezd gnbv gy3t qojq gezd gnbv gy3t qojq"
        code, rem = generate_totp(secret, timestamp=59.0)
        self.assertEqual(code, "287082")
        self.assertEqual(rem, 1)

    def test_fingerprint_preserved_and_inplace_ota_upgrade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = SdkManager(root, avd_home=root / "avd")
            sdk.avd_home.mkdir(parents=True)

            avd_dir = sdk.avd_home / "ChillEmu_1.avd"
            avd_dir.mkdir()
            (avd_dir / "config.ini").write_text(
                "AvdId=ChillEmu_1\n"
                "avd.ini.displayname=My Phone\n"
                "hw.device.manufacturer=Samsung\n"
                "hw.device.name=SM-S928B\n"
                "hw.lcd.width=900\n"
                "hw.lcd.height=1600\n"
                "image.sysdir.1=system-images\\android-33\\google_apis_playstore\\x86_64\\\n"
                "target=android-33\n",
                encoding="utf-8",
            )
            (avd_dir / "userdata-qemu.img.qcow2").write_bytes(b"GOOGLE_AUTH_TOKEN_DATA")
            (avd_dir / "snapshots").mkdir()
            (avd_dir / "snapshots" / "snap1").write_bytes(b"OLD")
            (sdk.avd_home / "ChillEmu_1.ini").write_text(
                f"path={avd_dir}\ntarget=android-33\n", encoding="utf-8"
            )

            # 1. Tuning hardware must NOT clobber Samsung / SM-S928B fingerprint!
            sdk.update_avd_hardware("ChillEmu_1", cpu_cores=6, ram_mb=6144, width=1920, height=1080, dpi=320)
            cfg1 = _parse_kv_file(avd_dir / "config.ini")
            self.assertEqual(cfg1["hw.device.manufacturer"], "Samsung")
            self.assertEqual(cfg1["hw.device.name"], "SM-S928B")
            self.assertEqual(cfg1["hw.cpu.ncore"], "6")

            # 2. In-place OTA upgrade to Android 34 keeps userdata & fingerprint, clears snapshots
            new_img = SystemImageInfo(
                rel_path="system-images\\android-34\\google_apis_playstore\\x86_64\\",
                api_level="34",
                tag_id="google_apis_playstore",
                abi="x86_64",
                display_name="Android 14 Play",
                has_playstore=True,
                is_16k_page=False,
            )
            upgraded = sdk.upgrade_avd_system_image("ChillEmu_1", new_img)
            self.assertEqual(upgraded.target, "android-34")
            self.assertEqual((avd_dir / "userdata-qemu.img.qcow2").read_bytes(), b"GOOGLE_AUTH_TOKEN_DATA")
            self.assertFalse((avd_dir / "snapshots").exists())
            cfg2 = _parse_kv_file(avd_dir / "config.ini")
            self.assertEqual(cfg2["hw.device.name"], "SM-S928B")

    def test_portable_vault_export_and_import_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pc1_vault = root / "pc1_avd"
            pc2_vault = root / "pc2_portable_vault"
            sdk = SdkManager(root, avd_home=pc1_vault)
            pc1_vault.mkdir(parents=True)

            src_dir = pc1_vault / "TrustedPhone.avd"
            src_dir.mkdir()
            (src_dir / "config.ini").write_text(
                "AvdId=TrustedPhone\navd.ini.displayname=Trusted\nhw.lcd.width=900\nhw.lcd.height=1600\ntarget=android-34\n",
                encoding="utf-8",
            )
            (src_dir / "userdata-qemu.img.qcow2").write_bytes(b"TRUSTED_2FA_GOOGLE_SESSION")
            (src_dir / "snapshots").mkdir()
            (src_dir / "snapshots" / "heavy.bin").write_bytes(b"SKIP_ME")
            (src_dir / "multiinstance.lock").mkdir()
            (pc1_vault / "TrustedPhone.ini").write_text(f"path={src_dir}\ntarget=android-34\n", encoding="utf-8")

            src_avd = sdk.list_avds()[0]
            zip_out = root / "TrustedPhone_backup.zip"
            sdk.export_avd_backup(src_avd, zip_out)

            with zipfile.ZipFile(zip_out, "r") as zf:
                names = zf.namelist()
                self.assertTrue(any("userdata-qemu.img.qcow2" in n for n in names))
                self.assertFalse(any("snapshots" in n for n in names))
                self.assertFalse(any(".lock" in n for n in names))

            # Switch to PC2 Portable Vault on a different directory & import
            sdk.set_avd_home(str(pc2_vault))
            restored = sdk.import_avd_backup(zip_out)
            self.assertEqual(restored.name, "TrustedPhone")
            self.assertEqual(restored.avd_dir, pc2_vault / "TrustedPhone.avd")
            self.assertEqual(
                (restored.avd_dir / "userdata-qemu.img.qcow2").read_bytes(),
                b"TRUSTED_2FA_GOOGLE_SESSION",
            )
            ini_kv = _parse_kv_file(pc2_vault / "TrustedPhone.ini")
            self.assertEqual(Path(ini_kv["path"]), restored.avd_dir)

    def test_shared_readonly_preserves_active_locks_and_ui_dialogs(self) -> None:
        orig_settings = cfg_mod.SETTINGS_FILE
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_mod.SETTINGS_FILE = root / "settings.json"
            try:
                # Fake emulator.exe so start() reaches Popen check
                emu_dir = root / "emulator"
                emu_dir.mkdir()
                (emu_dir / "emulator.exe").write_bytes(b"MZ")

                avd_home = root / "portable_avd"
                avd_dir = avd_home / "ChillEmu_1.avd"
                avd_dir.mkdir(parents=True)
                active_lock = avd_dir / "hardware-qemu.ini.lock"
                active_lock.mkdir()
                (active_lock / "pid").write_text("1234", encoding="utf-8")
                (avd_dir / "config.ini").write_text("AvdId=ChillEmu_1\n", encoding="utf-8")
                ini_p = avd_home / "ChillEmu_1.ini"
                ini_p.write_text(f"path={avd_dir}\ntarget=android-34\n", encoding="utf-8")

                sdk = SdkManager(root, avd_home=avd_home)
                avd = sdk.list_avds()[0]
                launcher = EmulatorLauncher(root)

                with patch("chill_emu.backend.emulator_proc.LOGS_DIR", root), patch("subprocess.Popen") as mock_popen:
                    mock_popen.return_value.stdout = iter([])
                    mock_popen.return_value.poll.return_value = None
                    launcher.start(avd, InstanceOverrides(), force_read_only=True, avd_home=avd_home)

                    # Active lock of primary instance MUST still exist!
                    self.assertTrue(active_lock.exists())
                    called_cmd = mock_popen.call_args[0][0]
                    called_env = mock_popen.call_args[1]["env"]
                    self.assertIn("-read-only", called_cmd)
                    self.assertEqual(called_env["ANDROID_AVD_HOME"], str(avd_home))

                # UI smoke test for CredentialVaultDialog + Read-Only MainWindow
                vault = CredentialVault(vault_path=root / "v.dpapi.json")
                vdlg = CredentialVaultDialog(vault)
                vdlg.inp_label.setText("Acc 1")
                vdlg.inp_user.setText("a@b.com")
                vdlg.inp_pass.setText("pw123")
                vdlg.inp_totp.setText("JBSWY3DPEHPK3PXP")
                vdlg._save_current()
                self.assertIn("còn", vdlg.lbl_totp_live.text())
                vdlg.close()

                s = cfg_mod.AppSettings.load()
                win = MainWindow(sdk=sdk, settings=s, force_read_only=True)
                self.app.processEvents()
                win._force_quit = True
                win.close()
                del win
                del vdlg
                self.app.processEvents()
            finally:
                cfg_mod.SETTINGS_FILE = orig_settings


if __name__ == "__main__":
    unittest.main(verbosity=2)
