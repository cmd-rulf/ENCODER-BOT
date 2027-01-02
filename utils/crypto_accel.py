"""
MTProto crypto acceleration shim.
Uses native `tgcrypto` when available; if missing (for example on Python builds without
prebuilt tgcrypto wheels such as Python 3.15 on Windows), provides a drop-in C/Rust-backed
`tgcrypto` module powered by `cryptg` (AES-IGE) and `cryptography` (AES-CTR) so Pyrofork
avoids its pure-Python `pyaes` fallback (~400x faster encryption/decryption).
"""

from __future__ import annotations

import sys
import types
from typing import Optional


def _increment_be_128(iv: bytearray, blocks: int) -> None:
    """Adds `blocks` to a 16-byte big-endian unsigned counter in place."""
    if blocks <= 0:
        return
    val = int.from_bytes(iv, "big")
    val = (val + blocks) & ((1 << 128) - 1)
    iv[:] = val.to_bytes(16, "big")


def _install_cryptg_shim() -> Optional[str]:
    try:
        import cryptg  # type: ignore
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # type: ignore
    except ImportError:
        return None

    def ige256_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
        return cryptg.encrypt_ige(bytes(data), bytes(key), bytes(iv))

    def ige256_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
        return cryptg.decrypt_ige(bytes(data), bytes(key), bytes(iv))

    def _ctr256_transform(
        data: bytes,
        key: bytes,
        iv: bytearray,
        state: Optional[bytearray] = None,
    ) -> bytes:
        if state is None:
            state = bytearray(1)
        if not data:
            return b""

        key_bytes = bytes(key)
        offset = state[0] & 0x0F
        out = bytearray()
        pos = 0
        total = len(data)

        # Finish any partially consumed 16-byte keystream block first
        if offset:
            ecb = Cipher(algorithms.AES(key_bytes), modes.ECB()).encryptor()
            keystream = ecb.update(bytes(iv)) + ecb.finalize()
            take = min(16 - offset, total)
            for i in range(take):
                out.append(data[i] ^ keystream[offset + i])
            pos += take
            new_offset = (offset + take) & 0x0F
            state[0] = new_offset
            if new_offset == 0:
                _increment_be_128(iv, 1)
            if pos >= total:
                return bytes(out)

        rem = total - pos
        ctr = Cipher(algorithms.AES(key_bytes), modes.CTR(bytes(iv))).encryptor()
        bulk = ctr.update(data[pos:]) + ctr.finalize()
        if out:
            out.extend(bulk)
            result = bytes(out)
        else:
            result = bulk

        _increment_be_128(iv, rem // 16)
        state[0] = rem % 16
        return result

    mod = types.ModuleType("tgcrypto")
    mod.ige256_encrypt = ige256_encrypt  # type: ignore[attr-defined]
    mod.ige256_decrypt = ige256_decrypt  # type: ignore[attr-defined]
    mod.ctr256_encrypt = _ctr256_transform  # type: ignore[attr-defined]
    mod.ctr256_decrypt = _ctr256_transform  # type: ignore[attr-defined]
    sys.modules["tgcrypto"] = mod
    return "cryptg+cryptography"


def ensure_tgcrypto_accelerated() -> str:
    """
    Ensures MTProto crypto runs at native C/Rust speed before importing `pyrogram`.
    Checks `kuricrypt` (Kurigram's native extension), then `tgcrypto`, then falls back
    to the `cryptg+cryptography` in-process `tgcrypto` shim, or finally `pyaes`.
    """
    existing = sys.modules.get("tgcrypto")
    if existing is not None:
        return "cryptg+cryptography" if getattr(existing, "__file__", None) is None else "tgcrypto"

    try:
        import kuricrypt  # type: ignore
        sys.modules.setdefault("tgcrypto", kuricrypt)
        return "kuricrypt"
    except ImportError:
        pass

    try:
        import tgcrypto  # type: ignore  # noqa: F401
        return "tgcrypto"
    except ImportError:
        pass

    backend = _install_cryptg_shim()
    if backend:
        return backend
    return "pyaes"
