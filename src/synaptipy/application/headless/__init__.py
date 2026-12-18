# -*- coding: utf-8 -*-
"""
Unified Qt-free headless execution, preprocessing, plotting, and workspace core.

Uses PEP 562 lazy attribute loading so lightweight imports (such as hardware
settings or path helpers) never eagerly load heavy scientific I/O backends.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

if TYPE_CHECKING:
    from synaptipy.application.headless.execution import (
        downsample_trace_minmax,
        execute_recording_analysis,
        extract_per_event_rows,
        get_analysis_schema_dict,
        list_executable_analyses,
        remap_window_sliced_metrics,
        sanitize_public_metrics,
    )
    from synaptipy.application.headless.loader import (
        DEFAULT_LARGE_FILE_THRESHOLD_BYTES,
        load_recording_cached,
        physical_path,
        should_lazy_load,
        validate_path_within_roots,
    )
    from synaptipy.application.headless.plotting import (
        render_trace_figure,
        resolve_plot_overlays,
    )
    from synaptipy.application.headless.preprocessing import (
        build_pipeline,
        normalize_preprocessing_slots,
        steps_from_settings,
    )
    from synaptipy.application.headless.settings import (
        HEADLESS_SETTINGS_FILE,
        get_system_memory_gb,
        read_headless_settings,
        recommended_low_end_limits,
        write_headless_settings,
    )
    from synaptipy.application.headless.workspace import HeadlessWorkspace

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "DEFAULT_LARGE_FILE_THRESHOLD_BYTES": (
        "synaptipy.application.headless.loader",
        "DEFAULT_LARGE_FILE_THRESHOLD_BYTES",
    ),
    "HEADLESS_SETTINGS_FILE": ("synaptipy.application.headless.settings", "HEADLESS_SETTINGS_FILE"),
    "HeadlessWorkspace": ("synaptipy.application.headless.workspace", "HeadlessWorkspace"),
    "build_pipeline": ("synaptipy.application.headless.preprocessing", "build_pipeline"),
    "downsample_trace_minmax": ("synaptipy.application.headless.execution", "downsample_trace_minmax"),
    "execute_recording_analysis": ("synaptipy.application.headless.execution", "execute_recording_analysis"),
    "extract_per_event_rows": ("synaptipy.application.headless.execution", "extract_per_event_rows"),
    "get_analysis_schema_dict": ("synaptipy.application.headless.execution", "get_analysis_schema_dict"),
    "get_system_memory_gb": ("synaptipy.application.headless.settings", "get_system_memory_gb"),
    "list_executable_analyses": ("synaptipy.application.headless.execution", "list_executable_analyses"),
    "load_recording_cached": ("synaptipy.application.headless.loader", "load_recording_cached"),
    "normalize_preprocessing_slots": (
        "synaptipy.application.headless.preprocessing",
        "normalize_preprocessing_slots",
    ),
    "physical_path": ("synaptipy.application.headless.loader", "physical_path"),
    "read_headless_settings": ("synaptipy.application.headless.settings", "read_headless_settings"),
    "recommended_low_end_limits": ("synaptipy.application.headless.settings", "recommended_low_end_limits"),
    "remap_window_sliced_metrics": ("synaptipy.application.headless.execution", "remap_window_sliced_metrics"),
    "render_trace_figure": ("synaptipy.application.headless.plotting", "render_trace_figure"),
    "resolve_plot_overlays": ("synaptipy.application.headless.plotting", "resolve_plot_overlays"),
    "sanitize_public_metrics": ("synaptipy.application.headless.execution", "sanitize_public_metrics"),
    "should_lazy_load": ("synaptipy.application.headless.loader", "should_lazy_load"),
    "steps_from_settings": ("synaptipy.application.headless.preprocessing", "steps_from_settings"),
    "validate_path_within_roots": ("synaptipy.application.headless.loader", "validate_path_within_roots"),
    "write_headless_settings": ("synaptipy.application.headless.settings", "write_headless_settings"),
}

__all__ = [
    "DEFAULT_LARGE_FILE_THRESHOLD_BYTES",
    "HEADLESS_SETTINGS_FILE",
    "HeadlessWorkspace",
    "build_pipeline",
    "downsample_trace_minmax",
    "execute_recording_analysis",
    "extract_per_event_rows",
    "get_analysis_schema_dict",
    "get_system_memory_gb",
    "list_executable_analyses",
    "load_recording_cached",
    "normalize_preprocessing_slots",
    "physical_path",
    "read_headless_settings",
    "recommended_low_end_limits",
    "remap_window_sliced_metrics",
    "render_trace_figure",
    "resolve_plot_overlays",
    "sanitize_public_metrics",
    "should_lazy_load",
    "steps_from_settings",
    "validate_path_within_roots",
    "write_headless_settings",
]


def __getattr__(name: str) -> Any:
    """Lazily import public headless symbols on first attribute access."""
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
    module_path, attr_name = target
    mod = importlib.import_module(module_path)
    value = getattr(mod, attr_name)
    globals()[name] = value
    return value


def __dir__() -> List[str]:
    """Return sorted module attributes including lazy public exports."""
    return sorted(set(globals().keys()) | set(__all__))
