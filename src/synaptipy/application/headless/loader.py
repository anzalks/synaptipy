# -*- coding: utf-8 -*-
"""
Qt-free recording loader, path sandboxing, and large-file lazy-loading guard.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional, Sequence, Tuple

from synaptipy.application.headless.settings import recommended_low_end_limits
from synaptipy.core.data_model import Recording
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter
from synaptipy.shared.data_cache import DataCache
from synaptipy.shared.error_handling import FileReadError, SynaptipyFileNotFoundError

log = logging.getLogger(__name__)

DEFAULT_LARGE_FILE_THRESHOLD_BYTES: int = 500 * 1024 * 1024  # 500 MB


def physical_path(path: Path | str) -> Path:
    """Strip virtual '::protocol' suffix to obtain the physical filesystem path."""
    return Path(str(path).split("::", 1)[0])


def _is_within_root(target: Path, root: Path) -> bool:
    """Return True if *target* equals *root* or resides inside *root*."""
    try:
        return target == root or target.is_relative_to(root)
    except ValueError:
        return False


def validate_path_within_roots(
    path: Path | str,
    allowed_roots: Optional[Sequence[Path]] = None,
    must_exist: bool = False,
) -> Path:
    """Resolve symlinks on the physical path and verify containment in *allowed_roots*."""
    phys = physical_path(path).expanduser()
    resolved = phys.resolve(strict=False)

    if allowed_roots is not None:
        resolved_roots = [Path(root).expanduser().resolve(strict=False) for root in allowed_roots]
        if not resolved_roots or not any(_is_within_root(resolved, root) for root in resolved_roots):
            raise PermissionError(f"Access denied: path '{phys}' resolves outside allowed roots.")

    if must_exist and not resolved.exists():
        raise SynaptipyFileNotFoundError(f"File not found: {phys}")

    return resolved


def should_lazy_load(
    file_path: Path,
    lazy_load: bool = False,
    threshold_bytes: Optional[int] = None,
) -> bool:
    """Return True when *file_path* should be opened in lazy (out-of-core) mode."""
    if lazy_load:
        return True
    if threshold_bytes is not None:
        effective_threshold = int(threshold_bytes)
    else:
        hw_thresh = int(recommended_low_end_limits().get("lazy_threshold_bytes", DEFAULT_LARGE_FILE_THRESHOLD_BYTES))
        effective_threshold = min(DEFAULT_LARGE_FILE_THRESHOLD_BYTES, hw_thresh)
    try:
        phys = physical_path(file_path)
        file_size = phys.stat().st_size
        if file_size >= effective_threshold:
            log.warning(
                "LargeFileGuard: file '%s' is %.1f MB (threshold %.0f MB). "
                "Automatically switching to lazy (out-of-core) loading to prevent OOM crash.",
                phys.name,
                file_size / (1024 * 1024),
                effective_threshold / (1024 * 1024),
            )
            return True
    except OSError:
        pass
    return False


def load_recording_cached(
    file_path: Path,
    *,
    neo_adapter: Optional[NeoAdapter] = None,
    cache: Optional[DataCache] = None,
    lazy_load: Optional[bool] = None,
    threshold_bytes: Optional[int] = None,
    allowed_roots: Optional[Sequence[Path]] = None,
) -> Tuple[Recording, bool]:
    """Validate path and channels, consult or populate *cache*, and return ``(recording, from_cache)``."""
    raw_target = file_path if isinstance(file_path, Path) else Path(file_path)
    validate_path_within_roots(raw_target, allowed_roots=allowed_roots, must_exist=False)

    phys = physical_path(raw_target)
    if not phys.exists():
        raise SynaptipyFileNotFoundError(f"File not found: {raw_target}")
    if not phys.is_file():
        raise FileReadError(f"Path is not a file: {raw_target}")

    if cache is not None:
        cached = cache.get(raw_target)
        if cached is not None:
            return cached, True

    use_lazy = should_lazy_load(
        raw_target,
        lazy_load=bool(lazy_load),
        threshold_bytes=threshold_bytes,
    )
    adapter = neo_adapter if neo_adapter is not None else NeoAdapter()
    recording = adapter.read_recording(raw_target, lazy=use_lazy)

    if not isinstance(recording, Recording):
        raise FileReadError(f"NeoAdapter returned invalid data type: {type(recording)}")
    if not recording.channels:
        recording.close()
        raise FileReadError(f"No channels found in file: {raw_target}")

    if cache is not None:
        cache.put(raw_target, recording)

    return recording, False
