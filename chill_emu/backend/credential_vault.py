"""Windows DPAPI-encrypted Quick-Fill Credential Vault with RFC 6238 TOTP 2FA generator."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
import struct
import time
from typing import List, Optional, Tuple
import uuid

from chill_emu.config import VAULT_FILE, ensure_dirs


# ----------------------------------------------------------------------
# Windows Native DPAPI Encryption (CryptProtectData / CryptUnprotectData)
# ----------------------------------------------------------------------

CRYPTPROTECT_UI_FORBIDDEN = 0x01
_ENTROPY_BYTES = b"ChillEmu::CredentialVault::v1"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.c_void_p),
    ]


if os.name == "nt":
    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _kernel32.LocalFree.restype = wintypes.HLOCAL


def _make_blob(data: bytes) -> Tuple[_DATA_BLOB, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.c_void_p))
    return blob, buf


def dpapi_encrypt(plaintext: bytes) -> bytes:
    """Encrypt bytes bound to the current logged-in Windows user account via CryptProtectData."""
    if os.name != "nt":
        raise RuntimeError("DPAPI requires Windows")

    in_blob, _in_buf = _make_blob(plaintext)
    ent_blob, _ent_buf = _make_blob(_ENTROPY_BYTES)
    out_blob = _DATA_BLOB()

    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ChillEmuVault",
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Windows CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(ciphertext: bytes) -> bytes:
    """Decrypt bytes previously protected by dpapi_encrypt under the same Windows user."""
    if os.name != "nt":
        raise RuntimeError("DPAPI requires Windows")

    in_blob, _in_buf = _make_blob(ciphertext)
    ent_blob, _ent_buf = _make_blob(_ENTROPY_BYTES)
    out_blob = _DATA_BLOB()

    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise ValueError("Cannot decrypt Vault (wrong Windows user or corrupted data)")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


# ----------------------------------------------------------------------
# RFC 6238 TOTP (Google Authenticator 6-digit 2FA)
# ----------------------------------------------------------------------

def normalize_totp_secret(secret: str) -> str:
    """Clean Base32 TOTP secret (strip spaces, hyphens, otpauth URI params)."""
    clean = "".join(ch for ch in secret.strip().upper() if ch.isalnum())
    return clean


def generate_totp(secret: str, timestamp: Optional[float] = None, period: int = 30, digits: int = 6) -> Tuple[str, int]:
    """Generate a 6-digit TOTP code and remaining validity seconds.

    Raises ValueError if the Base32 secret is invalid or empty.
    """
    norm = normalize_totp_secret(secret)
    if not norm:
        raise ValueError("Empty TOTP secret")
    pad_len = (-len(norm)) % 8
    key = base64.b32decode(norm + ("=" * pad_len), casefold=True)

    now = time.time() if timestamp is None else float(timestamp)
    counter = int(now // period)
    rem_sec = period - (int(now) % period)

    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    code_str = str(code_int % (10 ** digits)).zfill(digits)
    return code_str, rem_sec


# ----------------------------------------------------------------------
# Encrypted Credential Vault Store
# ----------------------------------------------------------------------

@dataclass
class VaultAccount:
    """Single saved Google / Game credential entry."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    label: str = "Tài khoản Chính"
    username: str = ""
    password: str = ""
    totp_secret: str = ""

    @property
    def has_totp(self) -> bool:
        return bool(normalize_totp_secret(self.totp_secret))


class CredentialVault:
    """Manages DPAPI-encrypted account entries stored in vault.dpapi.json."""

    def __init__(self, vault_path: Optional[Path] = None) -> None:
        self.vault_path = vault_path or VAULT_FILE
        self.accounts: List[VaultAccount] = []
        self.load()

    def load(self) -> List[VaultAccount]:
        self.accounts = []
        if not self.vault_path.exists():
            return self.accounts
        try:
            wrapper = json.loads(self.vault_path.read_text(encoding="utf-8"))
            enc_b64 = wrapper.get("dpapi_payload", "")
            if not enc_b64:
                return self.accounts
            raw_bytes = dpapi_decrypt(base64.b64decode(enc_b64))
            items = json.loads(raw_bytes.decode("utf-8"))
            valid = set(VaultAccount.__dataclass_fields__.keys())
            self.accounts = [
                VaultAccount(**{k: v for k, v in it.items() if k in valid})
                for it in items
                if isinstance(it, dict)
            ]
        except Exception:
            self.accounts = []
        return self.accounts

    def save(self) -> None:
        ensure_dirs()
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        plain_bytes = json.dumps([asdict(a) for a in self.accounts], ensure_ascii=False).encode("utf-8")
        enc_b64 = base64.b64encode(dpapi_encrypt(plain_bytes)).decode("ascii")
        wrapper = {
            "version": 1,
            "protection": "Windows-DPAPI-CurrentUser",
            "dpapi_payload": enc_b64,
        }
        tmp = self.vault_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(wrapper, indent=2), encoding="utf-8")
        tmp.replace(self.vault_path)

    def upsert(self, account: VaultAccount) -> None:
        account.totp_secret = normalize_totp_secret(account.totp_secret)
        for idx, existing in enumerate(self.accounts):
            if existing.id == account.id:
                self.accounts[idx] = account
                self.save()
                return
        self.accounts.append(account)
        self.save()

    def delete(self, account_id: str) -> None:
        self.accounts = [a for a in self.accounts if a.id != account_id]
        self.save()
