# -*- coding: utf-8 -*-
"""
Qt-free hardware introspection and persistent JSON settings for headless workflows.

Provides cross-platform physical RAM probing using only the Python standard
library and derives conservative resource limits for low-end wet-lab PCs
(4-8 GB RAM, 2-core CPUs) without importing PySide6.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import copy
import ctypes
import json
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

_INITIAL_HEADLESS_SETTINGS_FILE: Path = Path.home() / ".synaptipy" / "headless_settings.json"
HEADLESS_SETTINGS_FILE: Path = _INITIAL_HEADLESS_SETTINGS_FILE

_SETTINGS_LOCK = threading.RLock()
_BYTES_PER_GB = float(1024**3)
_FALLBACK_RAM_GB = 4.0


class _MemoryStatusEx(ctypes.Structure):
    """Win32 MEMORYSTATUSEX structure for GlobalMemoryStatusEx."""

    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _probe_posix_memory_bytes() -> Optional[int]:
    """Probe physical memory in bytes via os.sysconf on POSIX platforms."""
    if not hasattr(os, "sysconf"):
        return None
    try:
        names = getattr(os, "sysconf_names", {})
        page_key = "SC_PAGE_SIZE" if "SC_PAGE_SIZE" in names else "SC_PAGESIZE"
        if page_key not in names or "SC_PHYS_PAGES" not in names:
            return None
        page_size = int(os.sysconf(page_key))
        phys_pages = int(os.sysconf("SC_PHYS_PAGES"))
        if page_size > 0 and phys_pages > 0:
            return page_size * phys_pages
    except (OSError, ValueError, TypeError):
        return None
    return None


def _probe_darwin_sysctl_bytes() -> Optional[int]:
    """Fallback physical RAM probe on macOS via libc sysctlbyname('hw.memsize')."""
    if sys.platform != "darwin":
        return None
    try:
        libc = ctypes.CDLL("libc.dylib")
        memsize = ctypes.c_uint64(0)
        size = ctypes.c_size_t(ctypes.sizeof(memsize))
        rc = libc.sysctlbyname(b"hw.memsize", ctypes.byref(memsize), ctypes.byref(size), None, 0)
        if rc == 0 and memsize.value > 0:
            return int(memsize.value)
    except (OSError, AttributeError, TypeError, ValueError):
        return None
    return None


def _probe_windows_memory_bytes() -> Optional[int]:
    """Probe physical memory in bytes via Win32 GlobalMemoryStatusEx."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    try:
        stat = _MemoryStatusEx()
        stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)) and stat.ullTotalPhys > 0:
            return int(stat.ullTotalPhys)
    except (OSError, AttributeError, TypeError, ValueError):
        return None
    return None


def get_system_memory_gb() -> float:
    """Return total physical system RAM in GiB using stdlib probes (fallback 4.0)."""
    for probe in (_probe_posix_memory_bytes, _probe_windows_memory_bytes, _probe_darwin_sysctl_bytes):
        total_bytes = probe()
        if total_bytes is not None and total_bytes > 0:
            return round(float(total_bytes) / _BYTES_PER_GB, 2)
    return _FALLBACK_RAM_GB


def recommended_low_end_limits(
    total_ram_gb: Optional[float] = None,
    cpu_count: Optional[int] = None,
) -> Dict[str, Any]:
    """Derive conservative cache, lazy-loading, and worker limits for the host hardware."""
    ram_gb = float(total_ram_gb) if (total_ram_gb is not None and total_ram_gb > 0) else get_system_memory_gb()
    ram_gb = round(ram_gb, 2)
    cores = int(cpu_count) if (cpu_count is not None and cpu_count > 0) else int(os.cpu_count() or 2)
    cores = max(1, cores)

    if ram_gb <= 8.0:
        return {
            "total_ram_gb": ram_gb,
            "cpu_count": cores,
            "is_low_end": True,
            "lazy_threshold_bytes": 128 * 1024 * 1024,
            "max_cached_recordings": 3,
            "default_max_ram_gb": max(0.5, round(min(2.0, ram_gb * 0.4), 2)),
            "default_max_workers": max(1, min(2, cores)),
        }

    return {
        "total_ram_gb": ram_gb,
        "cpu_count": cores,
        "is_low_end": False,
        "lazy_threshold_bytes": 500 * 1024 * 1024,
        "max_cached_recordings": 8,
        "default_max_ram_gb": max(1.0, round(min(4.0, ram_gb * 0.4), 2)),
        "default_max_workers": max(1, min(4, cores)),
    }


def _resolve_settings_path(path: Optional[Path] = None) -> Path:
    """Resolve explicit settings path, environment override, or default user path."""
    if path is not None:
        return Path(path)
    env_override = os.environ.get("SYNAPTIPY_HEADLESS_SETTINGS")
    if env_override:
        return Path(env_override)
    if HEADLESS_SETTINGS_FILE != _INITIAL_HEADLESS_SETTINGS_FILE:
        return HEADLESS_SETTINGS_FILE
    return Path.home() / ".synaptipy" / "headless_settings.json"


def _deep_merge_dicts(base: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge *updates* into a copy of *base* for nested dictionary subkeys."""
    merged = copy.deepcopy(base)
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dicts(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def read_headless_settings(path: Optional[Path] = None) -> Dict[str, Any]:
    """Read persisted headless JSON settings, returning an empty dict if absent or invalid."""
    target = _resolve_settings_path(path)
    with _SETTINGS_LOCK:
        if not target.exists() or not target.is_file():
            return {}
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            log.debug("Could not read headless settings at %s: %s", target, exc)
            return {}
        return payload if isinstance(payload, dict) else {}


def write_headless_settings(updates: Dict[str, Any], path: Optional[Path] = None) -> Dict[str, Any]:
    """Atomically deep-merge and persist *updates* into the headless JSON settings file."""
    if not isinstance(updates, dict):
        raise TypeError("updates must be a dictionary")
    target = _resolve_settings_path(path)
    with _SETTINGS_LOCK:
        current = read_headless_settings(target)
        merged = _deep_merge_dicts(current, updates)
        target.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(merged, indent=2, sort_keys=True)
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(target.parent),
                prefix=".headless_settings_",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(serialized)
                handle.flush()
            os.replace(tmp_path, target)
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return merged


def _coerce_bool_flag(raw: Any, default: bool = False) -> bool:
    """Coerce bool, string, or numeric preference representations to Python bool."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def is_pickle_format_allowed(override: Optional[bool] = None, settings_path: Optional[Path] = None) -> bool:
    """Return True only when unsafe Python PickleIO (.pkl/.pickle) loading is explicitly enabled."""
    if override is not None:
        return bool(override)
    env_flag = os.environ.get("SYNAPTIPY_ALLOW_UNSAFE_PICKLE")
    if env_flag is not None and env_flag.strip() != "":
        return _coerce_bool_flag(env_flag, default=False)
    has_explicit_headless_path = (
        settings_path is not None
        or bool(os.environ.get("SYNAPTIPY_HEADLESS_SETTINGS"))
        or HEADLESS_SETTINGS_FILE != _INITIAL_HEADLESS_SETTINGS_FILE
    )
    data = read_headless_settings(settings_path)
    if "allow_unsafe_pickle_files" in data:
        return _coerce_bool_flag(data.get("allow_unsafe_pickle_files"), default=False)
    sec = data.get("security")
    if isinstance(sec, dict) and "allow_unsafe_pickle_files" in sec:
        return _coerce_bool_flag(sec.get("allow_unsafe_pickle_files"), default=False)
    if not has_explicit_headless_path and "PySide6.QtCore" in sys.modules:
        try:
            from PySide6.QtCore import QSettings

            from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION

            qs = QSettings(APP_NAME, SETTINGS_SECTION)
            if qs.contains("allow_unsafe_pickle_files"):
                return _coerce_bool_flag(qs.value("allow_unsafe_pickle_files", False), default=False)
        except (ImportError, RuntimeError, TypeError, ValueError):
            pass
    return False


def parse_directory_list(raw: Any) -> list[Path]:
    """Parse semicolon-, os.pathsep-, or newline-delimited directory strings or lists into resolved Paths."""
    if not raw:
        return []
    tokens: list[str] = []
    if isinstance(raw, (list, tuple, set)):
        for item in raw:
            if item is not None and str(item).strip():
                tokens.append(str(item).strip())
    elif isinstance(raw, str):
        normalized = raw.replace("\n", ";")
        if os.pathsep != ";":
            normalized = normalized.replace(os.pathsep, ";")
        tokens = [part.strip() for part in normalized.split(";") if part.strip()]
    out: list[Path] = []
    seen: set[Path] = set()
    for tok in tokens:
        resolved = Path(tok).expanduser().resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def get_configured_mcp_allowed_dirs(settings_path: Optional[Path] = None) -> Optional[list[Path]]:
    """Return user-configured extra MCP allowed directories from env or settings, or None if unconfigured."""
    env_dirs = os.environ.get("SYNAPTIPY_MCP_ALLOWED_DIRS", "").strip()
    if env_dirs:
        parsed_env = parse_directory_list(env_dirs)
        if parsed_env:
            return parsed_env
    data = read_headless_settings(settings_path)
    raw_dirs = data.get("mcp_allowed_dirs")
    if raw_dirs is None and isinstance(data.get("mcp"), dict):
        raw_dirs = data["mcp"].get("allowed_dirs")
    parsed = parse_directory_list(raw_dirs)
    return parsed if parsed else None
