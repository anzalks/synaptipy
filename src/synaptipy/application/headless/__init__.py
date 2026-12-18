# -*- coding: utf-8 -*-
"""
Unified Qt-free headless execution, preprocessing, plotting, and workspace core.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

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
from synaptipy.application.headless.plotting import render_trace_figure, resolve_plot_overlays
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
