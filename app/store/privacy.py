"""Owner-private filesystem permissions and path-containment guards (L1 / D2).

Every library directory, database file, WAL/SHM sidecar, backup snapshot, and
restore staging directory must restrict OS access to the owning local user.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _windows_owner_sid() -> Optional[str]:
    """Return the current Windows user's SID (e.g. ``S-1-5-21-...``), or None."""
    if os.name != "nt":
        return None
    try:
        out = subprocess.check_output(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).strip()
        # CSV format: "DOMAIN\User","S-1-5-21-..."
        parts = [p.strip().strip('"') for p in out.split(",")]
        if len(parts) >= 2 and parts[-1].startswith("S-"):
            return parts[-1]
    except (OSError, subprocess.SubprocessError):
        log.debug("privacy: could not resolve Windows owner SID")
    return None


def _apply_windows_acl(path: Path, *, is_dir: bool) -> None:
    """Restrict Windows ACL on ``path`` to the owning user SID only."""
    import ctypes
    from ctypes import wintypes

    sid = _windows_owner_sid()
    if not sid:
        raise OSError("Windows owner identity unavailable; private storage access refused")

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.c_void_p
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(pointer), pointer]
    convert.restype = wintypes.BOOL
    get_dacl = advapi.GetSecurityDescriptorDacl
    get_dacl.argtypes = [
        pointer,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(pointer),
        ctypes.POINTER(wintypes.BOOL),
    ]
    get_dacl.restype = wintypes.BOOL
    set_dacl = advapi.SetNamedSecurityInfoW
    set_dacl.argtypes = [
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        pointer,
        pointer,
        pointer,
        pointer,
    ]
    set_dacl.restype = wintypes.DWORD
    kernel.LocalFree.argtypes = [pointer]
    kernel.LocalFree.restype = pointer

    descriptor = pointer()
    inheritance = "OICI" if is_dir else ""
    if not convert(f"D:P(A;{inheritance};FA;;;{sid})", 1, ctypes.byref(descriptor), None):
        raise OSError(
            None, "Private Windows permissions could not be prepared", None, ctypes.get_last_error()
        )
    try:
        present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), pointer()
        if not get_dacl(
            descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
        ):
            raise OSError(
                None,
                "Private Windows permissions could not be read",
                None,
                ctypes.get_last_error(),
            )
        if not present.value or not dacl.value:
            raise OSError("Private Windows permissions are missing; storage access refused")
        # Replace the entire protected DACL: updating one principal leaves other explicit grants.
        result = set_dacl(str(path), 1, 0x80000004, None, None, dacl, None)
        if result:
            raise OSError(None, "Private Windows permissions could not be applied", None, result)
    finally:
        kernel.LocalFree(descriptor)


def harden_private_dir(path: str | Path) -> Path:
    """Create ``path`` if needed and enforce owner-only permissions.

    Must be called BEFORE ``sqlite3.connect()`` so newly created DB, WAL, and
    SHM files inherit owner-only ACLs from the directory.
    """
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        _apply_windows_acl(target, is_dir=True)
    else:
        os.chmod(target, 0o700)
    return target


def harden_private_file(path: str | Path) -> Path:
    """Enforce owner-only permissions on an existing private file."""
    target = Path(path)
    if target.is_dir():
        raise IsADirectoryError("Expected a file path, got a directory")
    if not target.exists():
        return target
    if os.name == "nt":
        _apply_windows_acl(target, is_dir=False)
    else:
        os.chmod(target, 0o600)
    return target


def _harden_sidecar_group(base: Path) -> None:
    harden_private_dir(base.parent)
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{base}{suffix}")
        if candidate.exists():
            harden_private_file(candidate)


def harden_library_sidecars(db_path: str | Path) -> None:
    """Protect the containing directory, DB file, and any SQLite sidecars."""
    base = Path(db_path)
    if base.is_dir():
        raise IsADirectoryError("Expected a library database file path, got a directory")
    resolved = base.resolve()
    if resolved.is_dir():
        raise IsADirectoryError("Expected a library database file path, got a directory")
    _harden_sidecar_group(base)
    if resolved != base:
        _harden_sidecar_group(resolved)


def private_temp_dir(parent_dir: str | Path, prefix: str = ".staging_") -> Path:
    """Create a fresh owner-private staging directory inside ``parent_dir``."""
    parent = harden_private_dir(parent_dir)
    staging = Path(tempfile.mkdtemp(prefix=prefix, dir=str(parent)))
    return harden_private_dir(staging)


def validate_containment(base_dir: str | Path, relative_path: str | Path) -> Path:
    """Resolve ``relative_path`` under ``base_dir`` and require strict containment.

    Rejects empty paths, absolute paths, ``..`` traversal, and symlink escapes.
    Never echoes the rejected path in the exception message (L3).
    """
    raw = str(relative_path or "").strip()
    if not raw:
        raise ValueError("Attachment path is empty")
    rel = Path(raw)
    if rel.is_absolute():
        raise ValueError("Attachment path escapes source directory")
    base_resolved = Path(base_dir).resolve()
    full_resolved = (base_resolved / rel).resolve()
    if not full_resolved.is_relative_to(base_resolved):
        raise ValueError("Attachment path escapes source directory")
    return full_resolved
