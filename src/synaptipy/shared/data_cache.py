# src/synaptipy/shared/data_cache.py
# -*- coding: utf-8 -*-
"""
Data cache implementation for Synaptipy application.

This module provides a Singleton in-memory cache for Recording objects and
manages the 'Active Trace' state, serving as the Single Source of Truth
for the current analysis context.
"""

import json
import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np

from synaptipy.core.data_model import Recording

log = logging.getLogger(__name__)

DEFAULT_PROCESSED_SWEEP_CACHE_BYTES: int = 32 * 1024 * 1024  # 32 MiB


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


def pipeline_signature(steps_or_settings: Any) -> str:
    """Return a deterministic string signature for preprocessing steps or slot settings."""
    if not steps_or_settings:
        return ""
    try:
        return json.dumps(steps_or_settings, sort_keys=True, default=str)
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
            # A path alone is not a safe cache identity: acquisition/export
            # workflows can replace a recording without changing its name.
            self._signatures: Dict[Path, Optional[Tuple[int, int]]] = {}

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

    def get(self, path: Path) -> Optional[Recording]:
        """
        Retrieve a Recording object from the cache.

        Args:
            path: File path to look up

        Returns:
            Recording object if found, None otherwise
        """
        if not isinstance(path, Path):
            path = Path(path)

        with self._lock:
            if path in self._cache:
                if self._signatures.get(path) != self._file_signature(path):
                    recording = self._cache.pop(path)
                    self._signatures.pop(path, None)
                    self._cleanup_recording(recording)
                    log.info("Invalidated stale cache entry for: %s", path.name)
                    return None
                # Move to end (most recently used)
                recording = self._cache.pop(path)
                self._cache[path] = recording
                log.debug(f"Cache hit for: {path.name}")
                return recording

        log.debug(f"Cache miss for: {path.name}")
        return None

    def put(self, path: Path, recording: Recording) -> None:
        """
        Store a Recording object in the cache.

        Args:
            path: File path to use as key
            recording: Recording object to cache
        """
        if not isinstance(path, Path):
            path = Path(path)

        if not isinstance(recording, Recording):
            log.warning(f"Attempted to cache non-Recording object: {type(recording)}")
            return

        with self._lock:
            # Remove existing entry if present
            if path in self._cache:
                del self._cache[path]

            # Add new entry
            self._cache[path] = recording
            self._signatures[path] = self._file_signature(path)

            # Evict oldest entries if cache is full
            while len(self._cache) > self.max_size:
                oldest_path, oldest_recording = self._cache.popitem(last=False)
                self._signatures.pop(oldest_path, None)
                log.debug(f"Evicted from cache: {oldest_path.name}")
                # Clean up the evicted recording if needed
                self._cleanup_recording(oldest_recording)

        log.debug(f"Cached recording: {path.name} (cache size: {len(self._cache)}/{self.max_size})")

    def remove(self, path: Path) -> bool:
        """
        Remove a specific Recording from the cache.

        Args:
            path: File path to remove

        Returns:
            True if removed, False if not found
        """
        if not isinstance(path, Path):
            path = Path(path)

        with self._lock:
            if path in self._cache:
                recording = self._cache.pop(path)
                self._signatures.pop(path, None)
                self._cleanup_recording(recording)
                log.debug(f"Removed from cache: {path.name}")
                return True

        return False

    def clear(self) -> None:
        """Clear all entries from the cache."""
        with self._lock:
            log.debug(f"Clearing cache ({len(self._cache)} entries)")
            for recording in self._cache.values():
                self._cleanup_recording(recording)
            self._cache.clear()
            self._signatures.clear()
            self._active_trace = None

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
        if not isinstance(path, Path):
            path = Path(path)
        with self._lock:
            if path not in self._cache:
                return False
            if self._signatures.get(path) != self._file_signature(path):
                recording = self._cache.pop(path)
                self._signatures.pop(path, None)
                self._cleanup_recording(recording)
                log.info("Invalidated stale cache entry for: %s", path.name)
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
                "cached_files": [str(path) for path in self._cache.keys()],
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

    @staticmethod
    def _file_signature(path: Path) -> Optional[Tuple[int, int]]:
        """Return ``(size, mtime_ns)`` or ``None`` when the path is unavailable."""
        try:
            stat = path.stat()
            return stat.st_size, stat.st_mtime_ns
        except OSError:
            return None

    def _cleanup_recording(self, recording: Recording) -> None:
        """
        Clean up a Recording object when it's evicted from cache.

        This method can be extended to perform any necessary cleanup
        operations on the Recording object.

        Args:
            recording: Recording object to clean up
        """
        try:
            # Release any open file handles held by the source handle first.
            # This covers lazy-loaded recordings whose Neo IO reader still holds
            # a file descriptor to the source file on disk.
            if hasattr(recording, "close"):
                recording.close()

            # Clear any large data structures that might be held in memory
            if hasattr(recording, "channels"):
                for channel in recording.channels.values():
                    # Clear loaded data from channels
                    if hasattr(channel, "data_trials"):
                        channel.data_trials.clear()
                    # Clear any other cached data
                    if hasattr(channel, "current_data_trials"):
                        channel.current_data_trials.clear()

            # Clear neo objects if they're no longer needed
            if hasattr(recording, "neo_block"):
                recording.neo_block = None
            if hasattr(recording, "neo_reader"):
                recording.neo_reader = None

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
