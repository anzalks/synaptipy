# src/synaptipy/shared/data_cache.py
# -*- coding: utf-8 -*-
"""
Data cache implementation for Synaptipy application.

This module provides a Singleton in-memory cache for Recording objects and
manages the 'Active Trace' state, serving as the Single Source of Truth
for the current analysis context.
"""

import hashlib
import itertools
import json
import logging
import sys
import threading
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

import numpy as np

from synaptipy.core.data_model import Recording

log = logging.getLogger(__name__)

DEFAULT_PROCESSED_SWEEP_CACHE_BYTES: int = 32 * 1024 * 1024  # 32 MiB
_CACHE_UID_COUNTER = itertools.count(1)


def get_object_cache_uid(obj: Any) -> int:
    """Return a process-unique monotonic integer UID attached to *obj* (never recycled after GC)."""
    if obj is None:
        return 0
    uid = getattr(obj, "_synaptipy_cache_uid", None)
    if isinstance(uid, int):
        return uid
    uid = next(_CACHE_UID_COUNTER)
    try:
        setattr(obj, "_synaptipy_cache_uid", uid)
    except (AttributeError, TypeError):
        return id(obj)
    return uid


def _default_max_cached_recordings() -> int:
    """Resolve default recording cache size: hardware-capped on <= 8 GiB hosts, 10 on standard hosts."""
    try:
        from synaptipy.application.headless.settings import recommended_low_end_limits

        limits = recommended_low_end_limits()
        if limits.get("is_low_end"):
            return max(1, int(limits["max_cached_recordings"]))
        return 10
    except (ImportError, KeyError, TypeError, ValueError):
        return 10


def _sig_json_default(obj: Any) -> Any:
    """Deterministic JSON fallback that hashes full ndarray buffers without ellipsis truncation."""
    if isinstance(obj, np.ndarray):
        contig = np.ascontiguousarray(obj)
        digest = hashlib.blake2b(contig.view(np.uint8).data, digest_size=12).hexdigest()
        return {"__ndarray__": True, "shape": list(contig.shape), "dtype": str(contig.dtype), "hash": digest}
    if isinstance(obj, np.generic):
        return obj.item()
    return str(obj)


def pipeline_signature(steps_or_settings: Any) -> str:
    """Return a deterministic string signature for preprocessing steps or slot settings."""
    if not steps_or_settings:
        return ""
    try:
        return json.dumps(steps_or_settings, sort_keys=True, default=_sig_json_default)
    except (TypeError, ValueError):
        return repr(steps_or_settings)


class ByteBoundedSweepCache:
    """Thread-safe byte-bounded LRU cache for preprocessed sweep arrays."""

    def __init__(self, max_bytes: int = DEFAULT_PROCESSED_SWEEP_CACHE_BYTES) -> None:
        """Initialize the sweep cache with an explicit byte budget."""
        self.max_bytes: int = max(64, int(max_bytes))
        self._lock = threading.RLock()
        self._entries: OrderedDict[Any, np.ndarray] = OrderedDict()
        self._total_bytes: int = 0

    @property
    def total_bytes(self) -> int:
        """Return total bytes currently stored in the cache."""
        with self._lock:
            return self._total_bytes

    @property
    def current_bytes(self) -> int:
        """Alias for total_bytes currently stored in the cache."""
        return self.total_bytes

    def __len__(self) -> int:
        """Return number of cached sweeps."""
        with self._lock:
            return len(self._entries)

    def get(self, key: Tuple[Any, ...]) -> Optional[np.ndarray]:
        """Look up *key* and return a read-only NumPy view on hit, or None on miss."""
        with self._lock:
            arr = self._entries.pop(key, None)
            if arr is None:
                return None
            self._entries[key] = arr
            view = arr.view()
            view.setflags(write=False)
            return view

    def put(self, key: Any, array: np.ndarray) -> np.ndarray:
        """Store *array* under *key*, evicting least-recently-used sweeps to stay within budget."""
        arr = np.asarray(array)
        nbytes = int(arr.nbytes)
        if nbytes <= 0 or nbytes > (self.max_bytes // 2):
            fallback = np.array(arr, copy=True)
            fallback.setflags(write=False)
            return fallback
        stored = np.array(arr, copy=True)
        stored.setflags(write=False)
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._total_bytes -= int(old.nbytes)
            while self._entries and (self._total_bytes + nbytes) > self.max_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._total_bytes -= int(evicted.nbytes)
            self._entries[key] = stored
            self._total_bytes += nbytes
        view = stored.view()
        view.setflags(write=False)
        return view

    def clear(self) -> None:
        """Evict all cached sweeps and reset tracked byte count."""
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0


class DataCache:
    """
    Singleton in-memory cache for Recording objects and Active Trace state.
    Enforces 'Single Source of Truth' for the current analysis context.

    Thread-safe Singleton implementation.
    """

    _instance = None
    _lock = threading.RLock()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super(DataCache, cls).__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self, max_size: Optional[int] = None):
        """
        Initialize the data cache.

        Args:
            max_size: Maximum number of recordings to cache (defaults to hardware-aware limit).
        """
        if self._initialized:
            return

        with self._lock:
            if self._initialized:
                return
            resolved_max = int(max_size) if max_size is not None else _default_max_cached_recordings()
            self.max_size = max(1, resolved_max)
            self._cache: OrderedDict[Path, Recording] = OrderedDict()
            self._display_paths: Dict[Path, str] = {}
            # A path alone is not a safe cache identity: acquisition/export
            # workflows can replace a recording without changing its name.
            self._signatures: Dict[Path, Optional[Tuple[Any, ...]]] = {}
            self._pinned_counts: Dict[int, int] = {}
            self._evicted_while_pinned: Dict[int, Recording] = {}

            # Active Trace State (Single Source of Truth for Live Analysis)
            # Tuple: (data_array, sampling_rate, metadata_dict)
            self._active_trace: Optional[Tuple[np.ndarray, float, Dict[str, Any]]] = None

            self._initialized = True
            log.debug(f"Initialized DataCache Singleton with max_size={max_size}")

    @classmethod
    def get_instance(cls) -> "DataCache":
        """Get the singleton instance."""
        if cls._instance is None:
            return cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset the singleton instance for testing purposes."""
        with cls._lock:
            cls._instance = None

    @staticmethod
    def _canonical_key(path: Any) -> Path:
        """Resolve *path* to a canonical ``Path`` key while preserving any ``::protocol`` suffix."""
        raw = str(path)
        if "::" in raw:
            phys_str, proto = raw.split("::", 1)
            phys = Path(phys_str).expanduser().resolve(strict=False)
            return Path(f"{phys}::{proto}")
        return Path(path).expanduser().resolve(strict=False)

    def get(self, path: Path) -> Optional[Recording]:
        """
        Retrieve a Recording object from the cache.

        Args:
            path: File path to look up

        Returns:
            Recording object if found, None otherwise
        """
        raw_path = Path(path) if not isinstance(path, Path) else path
        key = self._canonical_key(raw_path)

        with self._lock:
            if key in self._cache:
                if self._signatures.get(key) != self._file_signature(key):
                    recording = self._cache.pop(key)
                    self._display_paths.pop(key, None)
                    self._signatures.pop(key, None)
                    is_pinned_now = self.is_pinned(recording)
                    if is_pinned_now:
                        self._evicted_while_pinned[id(recording)] = recording
                    self._cleanup_recording(recording, preserve_live_data=is_pinned_now)
                    log.info("Invalidated stale cache entry for: %s", raw_path.name)
                    return None
                # Move to end (most recently used)
                recording = self._cache.pop(key)
                self._cache[key] = recording
                log.debug(f"Cache hit for: {raw_path.name}")
                return recording

        log.debug(f"Cache miss for: {raw_path.name}")
        return None

    def put(self, path: Path, recording: Recording) -> None:
        """
        Store a Recording object in the cache.

        Args:
            path: File path to use as key
            recording: Recording object to cache
        """
        raw_path = Path(path) if not isinstance(path, Path) else path
        key = self._canonical_key(raw_path)

        if not isinstance(recording, Recording):
            log.warning(f"Attempted to cache non-Recording object: {type(recording)}")
            return

        with self._lock:
            # Cleanly evict displaced entry if present and distinct
            if key in self._cache:
                displaced = self._cache.pop(key)
                if displaced is not recording:
                    is_pinned_disp = self.is_pinned(displaced)
                    has_ext_disp = is_pinned_disp or (sys.getrefcount(displaced) > 2)
                    if is_pinned_disp:
                        self._evicted_while_pinned[id(displaced)] = displaced
                    self._cleanup_recording(displaced, preserve_live_data=has_ext_disp)

            # Add new entry
            self._cache[key] = recording
            self._display_paths[key] = str(raw_path)
            self._signatures[key] = self._file_signature(key)

            # Evict oldest entries if cache is full
            while len(self._cache) > self.max_size:
                oldest_key, oldest_recording = self._cache.popitem(last=False)
                self._display_paths.pop(oldest_key, None)
                self._signatures.pop(oldest_key, None)
                log.debug(f"Evicted from cache: {oldest_key.name}")
                # Preserve live arrays/handles if external tabs, callers, or workers still hold oldest_recording.
                # Inside this block oldest_recording has refcount == 2 (local var + getrefcount arg) when unshared.
                is_pinned_now = self.is_pinned(oldest_recording)
                has_external_refs = is_pinned_now or (sys.getrefcount(oldest_recording) > 2)
                if is_pinned_now:
                    self._evicted_while_pinned[id(oldest_recording)] = oldest_recording
                self._cleanup_recording(oldest_recording, preserve_live_data=has_external_refs)

        log.debug(f"Cached recording: {raw_path.name} (cache size: {len(self._cache)}/{self.max_size})")

    def remove(self, path: Path) -> bool:
        """
        Remove a specific Recording from the cache.

        Args:
            path: File path to remove

        Returns:
            True if removed, False if not found
        """
        raw_path = Path(path) if not isinstance(path, Path) else path
        key = self._canonical_key(raw_path)

        with self._lock:
            if key in self._cache:
                recording = self._cache.pop(key)
                self._display_paths.pop(key, None)
                self._signatures.pop(key, None)
                is_pinned_now = self.is_pinned(recording)
                if is_pinned_now:
                    self._evicted_while_pinned[id(recording)] = recording
                self._cleanup_recording(recording, preserve_live_data=is_pinned_now)
                log.debug(f"Removed from cache: {raw_path.name}")
                return True

        return False

    def clear(self) -> None:
        """Clear all entries from the cache."""
        with self._lock:
            log.debug(f"Clearing cache ({len(self._cache)} entries)")
            for recording in self._cache.values():
                is_pinned_now = self.is_pinned(recording)
                if is_pinned_now:
                    self._evicted_while_pinned[id(recording)] = recording
                self._cleanup_recording(recording, preserve_live_data=is_pinned_now)
            self._cache.clear()
            self._display_paths.clear()
            self._signatures.clear()
            self._active_trace = None

    def pin(self, recording: Optional[Recording]) -> None:
        """Acquire a live-use lease on *recording* so LRU eviction cannot close or clear it mid-operation."""
        if not isinstance(recording, Recording):
            return
        with self._lock:
            rec_id = id(recording)
            self._pinned_counts[rec_id] = self._pinned_counts.get(rec_id, 0) + 1

    def unpin(self, recording: Optional[Recording]) -> None:
        """Release a live-use lease on *recording*, closing deferred handles if it was evicted while pinned."""
        if not isinstance(recording, Recording):
            return
        with self._lock:
            rec_id = id(recording)
            remaining = self._pinned_counts.get(rec_id, 0) - 1
            if remaining > 0:
                self._pinned_counts[rec_id] = remaining
                return
            self._pinned_counts.pop(rec_id, None)
            deferred = self._evicted_while_pinned.pop(rec_id, None)
            if deferred is not None:
                # Inside unpin(self, recording), caller + recording arg + deferred + getrefcount arg == 4
                # (or 5 when called via `with cache.pinned(rec):`). Preserve buffers if other tabs hold it.
                has_other_holders = sys.getrefcount(deferred) > 5
                self._cleanup_recording(deferred, preserve_live_data=has_other_holders)

    def is_pinned(self, recording: Optional[Recording]) -> bool:
        """Return True when *recording* currently holds at least one active pin lease."""
        if not isinstance(recording, Recording):
            return False
        with self._lock:
            return self._pinned_counts.get(id(recording), 0) > 0

    @contextmanager
    def pinned(self, recording: Optional[Recording]) -> Iterator[Optional[Recording]]:
        """Context manager pinning *recording* against destructive eviction for the duration of an operation."""
        self.pin(recording)
        try:
            yield recording
        finally:
            self.unpin(recording)

    def size(self) -> int:
        """Return the current number of cached recordings."""
        with self._lock:
            return len(self._cache)

    def is_full(self) -> bool:
        """Check if the cache is at maximum capacity."""
        with self._lock:
            return len(self._cache) >= self.max_size

    def contains(self, path: Path) -> bool:
        """Check whether *path* has a current, non-stale cache entry."""
        raw_path = Path(path) if not isinstance(path, Path) else path
        key = self._canonical_key(raw_path)
        with self._lock:
            if key not in self._cache:
                return False
            if self._signatures.get(key) != self._file_signature(key):
                recording = self._cache.pop(key)
                self._display_paths.pop(key, None)
                self._signatures.pop(key, None)
                is_pinned_now = self.is_pinned(recording)
                if is_pinned_now:
                    self._evicted_while_pinned[id(recording)] = recording
                self._cleanup_recording(recording, preserve_live_data=is_pinned_now)
                log.info("Invalidated stale cache entry for: %s", raw_path.name)
                return False
            return True

    def get_stats(self) -> Dict[str, Any]:
        """
        Get cache statistics.

        Returns:
            Dictionary containing cache statistics
        """
        with self._lock:
            return {
                "size": len(self._cache),
                "max_size": self.max_size,
                "utilization": len(self._cache) / self.max_size if self.max_size > 0 else 0,
                "cached_files": [self._display_paths.get(k, str(k)) for k in self._cache.keys()],
            }

    # --- Active Trace Management (Single Source of Truth) ---

    def set_active_trace(self, data: np.ndarray, fs: float, metadata: Dict[str, Any] = None):
        """
        Update the currently active trace data.
        This is the "Source of Truth" for Live Analysis independent of the UI.

        Args:
            data: Numpy array of the trace data.
            fs: Sampling rate in Hz.
            metadata: Context metadata (e.g. channel_id, trial_index).
        """
        with self._lock:
            self._active_trace = (data, fs, metadata or {})
            # log.debug(f"Active trace updated in DataCache. Samples: {len(data)}, fs: {fs}")

    def get_active_trace(self) -> Optional[Tuple[np.ndarray, float, Dict[str, Any]]]:
        """
        Retrieve the currently active trace.

        Returns:
            Tuple (data, fs, metadata) or None if not set.
        """
        with self._lock:
            return self._active_trace

    def clear_active_trace(self):
        """Clear the active trace."""
        with self._lock:
            self._active_trace = None

    # --- Internal Cleanup ---

    _COMPANION_EXTENSIONS: Dict[str, Tuple[str, ...]] = {
        ".pul": (".dat", ".pgf"),
        ".dat": (".pul", ".pgf"),
        ".vhdr": (".eeg", ".vmrk"),
        ".meta": (".bin",),
    }

    @classmethod
    def _file_signature(cls, path: Path) -> Optional[Tuple[Any, ...]]:
        """Return ``(size, mtime_ns, ...)`` of the backing file and any companion binary files, or ``None``."""
        try:
            phys = Path(str(path).split("::", 1)[0])
            stat = phys.stat()
            sig_parts = [stat.st_size, stat.st_mtime_ns]
            for comp_ext in cls._COMPANION_EXTENSIONS.get(phys.suffix.lower(), ()):
                for cand in (phys.with_suffix(comp_ext), phys.with_suffix(comp_ext.upper())):
                    try:
                        if cand.is_file():
                            cstat = cand.stat()
                            sig_parts.extend([cand.suffix.lower(), cstat.st_size, cstat.st_mtime_ns])
                            break
                    except OSError:
                        continue
            return tuple(sig_parts)
        except OSError:
            return None

    def _cleanup_live_referenced_recording(self, recording: Recording) -> None:
        """Close eager file handles on an evicted live recording while keeping lazy loaders and trial arrays intact."""
        channels = getattr(recording, "channels", None) or {}
        has_lazy_loader = any(getattr(ch, "loader", None) is not None for ch in channels.values())
        if not has_lazy_loader and not self.is_pinned(recording) and hasattr(recording, "close"):
            recording.close()
        log.debug(f"Evicted live-referenced recording non-destructively: {recording.source_file.name}")

    @staticmethod
    def _clear_recording_buffers(recording: Recording) -> None:
        """Clear loaded trial lists and detached Neo references on an unreferenced *recording*."""
        for channel in (getattr(recording, "channels", None) or {}).values():
            if hasattr(channel, "data_trials"):
                channel.data_trials.clear()
            if hasattr(channel, "current_data_trials"):
                channel.current_data_trials.clear()
        if hasattr(recording, "neo_block"):
            recording.neo_block = None
        if hasattr(recording, "neo_reader"):
            recording.neo_reader = None

    def _cleanup_recording(self, recording: Recording, *, preserve_live_data: bool = False) -> None:
        """Clean up *recording* on cache eviction or removal, preserving buffers when live external holders exist."""
        try:
            if preserve_live_data:
                self._cleanup_live_referenced_recording(recording)
                return
            if hasattr(recording, "close"):
                recording.close()
            self._clear_recording_buffers(recording)
            log.debug(f"Cleaned up recording: {recording.source_file.name}")
        except Exception as e:
            log.warning(f"Error during recording cleanup: {e}")

    def __len__(self) -> int:
        """Return the number of cached recordings."""
        return len(self._cache)

    def __contains__(self, path: Path) -> bool:
        """Check if a path exists in the cache."""
        return self.contains(path)

    def __repr__(self) -> str:
        """Return a string representation of the cache."""
        with self._lock:
            return f"DataCache(size={len(self._cache)}/{self.max_size}, files={list(self._cache.keys())})"
