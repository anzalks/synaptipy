# tests/gui/test_gui_speed_optimizations.py
# -*- coding: utf-8 -*-
"""
Regression and performance invariants for desktop GUI speed and low-RAM optimizations.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from pathlib import Path
from typing import List
from unittest.mock import MagicMock

import numpy as np
import pytest
from PySide6 import QtGui, QtWidgets

from synaptipy.application.controllers.analysis_plot_manager import (
    _PROCESSED_PLOT_CACHE,
    AnalysisPlotManager,
)
from synaptipy.application.gui.analyser_tab import AnalyserTab
from synaptipy.application.gui.analysis_tabs.base import BaseAnalysisTab, _peak_decimate_base_xy
from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.application.gui.explorer.explorer_tab import ExplorerTab, _peak_decimate_xy
from synaptipy.application.headless.settings import recommended_low_end_limits
from synaptipy.application.services.data_loader_service import DataLoaderService
from synaptipy.application.session_manager import SessionManager
from synaptipy.core.data_model import Channel, Recording
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers import NeoAdapter
from synaptipy.shared.data_cache import ByteBoundedSweepCache, DataCache, pipeline_signature
from synaptipy.shared.plot_exporter import PlotExporter, _extract_item_export_traces
from synaptipy.shared.styling import install_fast_font_substitutions


def _build_recording(num_trials: int = 20, num_samples: int = 1000, fs: float = 10000.0) -> Recording:
    """Create a synthetic multi-trial Recording with deterministic float64 traces."""
    rng = np.random.default_rng(42)
    trials: List[np.ndarray] = [
        (-65.0 + 5.0 * np.sin(np.linspace(0.0, 6.28, num_samples)) + 0.2 * rng.standard_normal(num_samples)).astype(
            np.float64
        )
        for _ in range(num_trials)
    ]
    channel = Channel(
        id="0",
        name="Vm",
        units="mV",
        sampling_rate=fs,
        data_trials=trials,
    )
    rec = Recording(source_file=Path("/tmp/synth_speed_test.abf"))
    rec.channels = {"0": channel}
    rec.sampling_rate = fs
    rec.duration = num_samples / fs
    return rec


def test_data_cache_hardware_default_and_byte_bounded_sweep_cache(monkeypatch):
    """DataCache shrinks to 3 on low-RAM hosts, keeps 10 on >8 GiB hosts, and ByteBoundedSweepCache evicts by bytes."""
    import synaptipy.application.headless.settings as hs_mod

    limits = recommended_low_end_limits()
    expected_host_max = int(limits["max_cached_recordings"]) if limits.get("is_low_end") else 10
    DataCache.reset_instance()
    try:
        default_cache = DataCache()
        assert default_cache.max_size == expected_host_max

        DataCache.reset_instance()
        monkeypatch.setattr(
            hs_mod,
            "recommended_low_end_limits",
            lambda: {"is_low_end": True, "max_cached_recordings": 3},
        )
        low_end_cache = DataCache()
        assert low_end_cache.max_size == 3

        DataCache.reset_instance()
        explicit_cache = DataCache(max_size=5)
        assert explicit_cache.max_size == 5
    finally:
        DataCache.reset_instance()

    sig_a = pipeline_signature({"filters": {"lowpass": {"method": "lowpass", "cutoff": 1000}}, "baseline": None})
    sig_b = pipeline_signature({"baseline": None, "filters": {"lowpass": {"cutoff": 1000, "method": "lowpass"}}})
    sig_c = pipeline_signature({"filters": {"lowpass": {"method": "lowpass", "cutoff": 500}}})
    assert sig_a == sig_b
    assert sig_a != sig_c

    arr = np.arange(100, dtype=np.float64)  # 800 bytes
    sweep_cache = ByteBoundedSweepCache(max_bytes=1800)
    v1 = sweep_cache.put("k1", arr)
    v2 = sweep_cache.put("k2", arr + 1.0)
    assert v1.flags.writeable is False
    assert v2.flags.writeable is False
    assert len(sweep_cache) == 2
    with pytest.raises(ValueError):
        v1[0] = 999.0

    # Touch k1 so k2 becomes least-recently-used before inserting k3
    assert sweep_cache.get("k1") is not None
    sweep_cache.put("k3", arr + 2.0)
    assert sweep_cache.get("k1") is not None
    assert sweep_cache.get("k2") is None
    assert sweep_cache.get("k3") is not None
    assert sweep_cache.current_bytes <= 1800


def test_fast_font_substitution_installed(qapp):
    """install_fast_font_substitutions maps 'Sans Serif' before PlotItem creation to avoid Qt alias stalls."""
    install_fast_font_substitutions()
    subs = [s.lower() for s in QtGui.QFont.substitutions()]
    assert "sans serif" in subs


def test_analyser_tab_lazy_subtab_materialization_and_state_sync(qtbot):
    """AnalyserTab constructs zero sub-tabs at init and materializes only the requested sub-tab with synced state."""
    sm = SessionManager()
    orig_prep = sm.preprocessing_settings
    try:
        analyser = AnalyserTab(MagicMock())
        qtbot.addWidget(analyser)

        total_registered = len(analyser._loaded_analysis_tabs)
        assert total_registered >= 6
        assert analyser._iter_materialized_tabs() == []

        rec = _build_recording(num_trials=4, num_samples=400)
        items = [{"path": rec.source_file, "target_type": "Recording", "recording_ref": rec}]
        sm.selected_analysis_items = items
        analyser.set_global_preprocessing({"type": "baseline", "method": "mean"})

        # State updates while hidden must not eagerly materialize all sub-tabs
        assert analyser._iter_materialized_tabs() == []

        # Selecting index 1 materializes only index 1 and syncs items + deep-copied preprocessing
        analyser.sub_tab_widget.setCurrentIndex(1)
        materialized = analyser._iter_materialized_tabs()
        assert len(materialized) == 1

        tab1 = analyser.sub_tab_widget.currentWidget()
        assert isinstance(tab1, BaseAnalysisTab)
        assert tab1._selected_item_recording is rec
        assert tab1._active_preprocessing_settings is not None
        assert tab1._active_preprocessing_settings is not analyser.get_global_preprocessing()

        # Indexing _loaded_analysis_tabs[0] materializes slot 0 on demand
        tab0 = analyser._loaded_analysis_tabs[0]
        assert isinstance(tab0, BaseAnalysisTab)
        assert len(analyser._iter_materialized_tabs()) == 2
        assert tab0._active_preprocessing_settings is not tab1._active_preprocessing_settings
    finally:
        sm.preprocessing_settings = orig_prep


def test_data_loader_service_shared_pool_and_direct_recording_reuse(qtbot):
    """DataLoaderService shares one bounded QThreadPool and BaseAnalysisTab reuses live recording_ref directly."""
    svc_a = DataLoaderService(MagicMock())
    svc_b = DataLoaderService(MagicMock())
    assert svc_a.thread_pool is svc_b.thread_pool
    assert 1 <= svc_a.thread_pool.maxThreadCount() <= 4

    tab = MetadataDrivenAnalysisTab("rmp_analysis", MagicMock())
    qtbot.addWidget(tab)

    rec = _build_recording(num_trials=3, num_samples=200)
    direct_calls = []
    disk_calls = []
    tab._data_loader.load_recording_direct = lambda r, token=None: direct_calls.append((r, token))
    tab._data_loader.load_recording = lambda p, token=None: disk_calls.append((p, token))

    for target_type in ("Recording", "Current Trial", "Average Trace", "MultifileAverage"):
        tab._dispatch_item_load(
            {"path": rec.source_file, "target_type": target_type, "recording_ref": rec},
            req_seq=7,
        )
    assert len(direct_calls) == 4
    assert len(disk_calls) == 0

    tab._dispatch_item_load({"path": rec.source_file, "target_type": "Recording", "recording_ref": None}, req_seq=8)
    assert len(disk_calls) == 1


def test_analysis_plot_manager_zero_copy_unfiltered_and_cached_filtered():
    """AnalysisPlotManager avoids unfiltered .copy() and caches filtered sweeps in _PROCESSED_PLOT_CACHE."""
    _PROCESSED_PLOT_CACHE.clear()
    rec = _build_recording(num_trials=4, num_samples=500)

    pkg_raw = AnalysisPlotManager.prepare_plot_data(
        recording=rec,
        channel_id="0",
        data_source=0,
        preprocessing_settings=None,
    )
    assert pkg_raw is not None
    assert pkg_raw.raw_main_data is pkg_raw.main_data
    np.testing.assert_array_equal(pkg_raw.main_data, rec.channels["0"].get_data(0))

    calls = []

    def _counting_cb(data, rate, settings, time_vector=None):
        calls.append(len(data))
        return data - float(np.mean(data))

    prep = {"baseline": {"type": "baseline", "method": "mean"}}
    pkg_f1 = AnalysisPlotManager.prepare_plot_data(
        recording=rec,
        channel_id="0",
        data_source=0,
        preprocessing_settings=prep,
        process_callback=_counting_cb,
    )
    pkg_f2 = AnalysisPlotManager.prepare_plot_data(
        recording=rec,
        channel_id="0",
        data_source=0,
        preprocessing_settings=prep,
        process_callback=_counting_cb,
    )
    assert pkg_f1 is not None and pkg_f2 is not None
    assert len(calls) == 1
    np.testing.assert_allclose(pkg_f1.main_data, pkg_f2.main_data)


def test_explorer_tab_nan_batching_pool_release_and_cached_preprocessing(qtbot):
    """ExplorerTab keeps <= 8 sweeps separate, batches > 8 sweeps into 1 NaN item, and caches filtered traces."""
    status_bar = QtWidgets.QStatusBar()
    explorer = ExplorerTab(NeoAdapter(), NWBExporter(), status_bar)
    qtbot.addWidget(explorer)

    # Default mode is "Overlay All Trials" (no waveform average curve -> 2 trial PlotDataItems)
    rec_small = _build_recording(num_trials=2, num_samples=400)
    explorer.config_panel.downsample_cb.setChecked(False)
    explorer._display_recording(rec_small)
    vis_default = [it for it in explorer.plot_canvas.channel_plot_data_items["0"] if it.isVisible()]
    assert len(vis_default) == 2

    # Switch to "Overlay All + Waveform Avg" (index 1): 2 trial PlotDataItems + 1 Average PlotDataItem = 3 visible items
    explorer.config_panel.plot_mode_combo.setCurrentIndex(1)
    vis_small = [it for it in explorer.plot_canvas.channel_plot_data_items["0"] if it.isVisible()]
    assert len(vis_small) == 3
    assert vis_small[0].opts.get("clipToView") is True
    assert vis_small[0].opts.get("autoDownsample") is True

    # Large multi-sweep recording (25 trials > 8): interleaved NaN-batched layers (<= 6) + 1 Average item
    rec_many = _build_recording(num_trials=25, num_samples=400)
    explorer._display_recording(rec_many)
    all_pool = explorer.plot_canvas.channel_plot_data_items["0"]
    vis_many = [it for it in all_pool if it.isVisible()]
    hidden_many = [it for it in all_pool if not it.isVisible()]
    batched_layers = vis_many[:-1]
    assert 1 <= len(batched_layers) <= 6
    raw_exported = [tr for layer in batched_layers for tr in _extract_item_export_traces(layer)]
    assert len(raw_exported) == 25
    assert sum(int(np.isnan(layer.yData).sum()) for layer in batched_layers) == 25 - len(batched_layers)
    for h_item in hidden_many:
        assert h_item.xData is None or len(h_item.xData) == 0
        assert getattr(h_item, "_synaptipy_raw_sweeps", None) is None

    # Active preprocessing caches per-sweep results across redraws
    explorer.pipeline.add_step({"type": "baseline", "method": "mean"})
    orig_process = explorer.pipeline.process
    proc_calls = []

    def _spy_process(*args, **kwargs):
        proc_calls.append(1)
        return orig_process(*args, **kwargs)

    explorer.pipeline.process = _spy_process
    explorer._update_plot()
    first_pass_calls = len(proc_calls)
    assert first_pass_calls > 0
    explorer._update_plot()
    assert len(proc_calls) == first_pass_calls

    # Switching back to CYCLE_SINGLE reuses pooled item cleanly with connect='all' (no NaNs)
    explorer.current_plot_mode = explorer.PlotMode.CYCLE_SINGLE
    explorer._update_plot()
    vis_single = [it for it in explorer.plot_canvas.channel_plot_data_items["0"] if it.isVisible()]
    assert len(vis_single) == 1
    assert not np.isnan(vis_single[0].yData).any()


def test_base_and_metadata_tab_nan_overlays_readonly_views_and_large_table(qtbot):
    """MetadataDrivenAnalysisTab batches > 8 sweeps and > 16 event overlays while keeping <= 16 separate."""
    tab = MetadataDrivenAnalysisTab("rmp_analysis", MagicMock())
    qtbot.addWidget(tab)

    rec = _build_recording(num_trials=20, num_samples=600)
    tab._analysis_items = [{"path": rec.source_file, "target_type": "Average Trace", "recording_ref": rec}]
    tab._on_analysis_item_selected(0)

    # 20 background trials (> 8) partition into <= 6 interleaved NaN-batched trial_trace layers + 1 average curve
    trial_curves = [c for c in tab.plot_widget.listDataItems() if getattr(c, "curve_type", None) == "trial_trace"]
    assert 1 <= len(trial_curves) <= 6
    all_indices = sorted(idx for c in trial_curves for idx in getattr(c, "trial_indices", []))
    assert all_indices == list(range(20))
    assert tab._current_plot_data["raw_data"].flags.writeable is False
    assert tab._current_plot_data["raw_time"].flags.writeable is False

    def _reset_dyn():
        for dyn_it in list(tab._dynamic_plot_items):
            tab.plot_widget.removeItem(dyn_it)
        tab._dynamic_plot_items.clear()

    # <= 16 event fit overlays stay individual (e.g. 5 fits -> 5 items)
    t_base = np.linspace(0.01, 0.02, 20)
    v_base = np.exp(-np.linspace(0.0, 2.0, 20))
    _reset_dyn()
    tab._viz_event_fit_overlay({}, {"_event_fit_times": [t_base] * 5, "_event_fit_values": [v_base] * 5})
    fits_small = [it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "event_fit_overlay"]
    assert len(fits_small) == 5

    # > 16 event fit overlays batch into 1 NaN-separated PlotCurveItem (e.g. 40 fits -> 1 item)
    _reset_dyn()
    tab._viz_event_fit_overlay({}, {"_event_fit_times": [t_base] * 40, "_event_fit_values": [v_base] * 40})
    fits_large = [it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "event_fit_overlay"]
    assert len(fits_large) == 1
    assert int(np.isnan(fits_large[0].yData).sum()) == 39

    # > 16 trace overlays batch into 1 NaN-separated PlotCurveItem with O(log N) searchsorted slicing
    _reset_dyn()
    starts = np.linspace(0.001, 0.050, 30)
    ends = starts + 0.001
    tab._viz_trace_overlay(
        {"start_time": "s", "end_time": "e"},
        {"s": starts, "e": ends},
    )
    traces_large = [it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "trace_overlay"]
    assert len(traces_large) == 1

    # Large per-event table (> 50 rows) populates cleanly and restores table updates
    n_ev = 80
    tab._populate_per_event_details_table(
        {
            "event_times": np.linspace(0.01, 0.80, n_ev),
            "event_amplitudes": np.full(n_ev, 12.5),
            "event_baselines": np.full(n_ev, -65.0),
            "event_aucs": np.full(n_ev, 0.25),
        }
    )
    assert tab.event_details_table.rowCount() == n_ev
    assert tab.event_details_table.updatesEnabled() is True


def test_visual_artifact_guards_chronological_decimation_zoom_lod_and_export(qtbot, tmp_path):
    """Verify monotonic ramp decimation (no sawtooth), BaseAnalysisTab zoom LoD refinement, and full-res PDF/SVG."""
    # 1. Chronological decimation on strictly increasing & decreasing ramps produces zero sawtooth inversions
    t_ramp = np.linspace(0.0, 1.0, 1000, dtype=np.float64)
    y_up = np.linspace(-70.0, 30.0, 1000, dtype=np.float64)
    y_down = y_up[::-1]
    for fn in (_peak_decimate_xy, _peak_decimate_base_xy):
        tx_u, ty_u = fn(t_ramp, y_up, 8)
        assert tx_u[0] == 0.0 and tx_u[-1] == 1.0
        assert np.all(np.diff(tx_u) > 0)
        assert np.all(np.diff(ty_u) > 0)

        tx_d, ty_d = fn(t_ramp, y_down, 8)
        assert np.all(np.diff(tx_d) > 0)
        assert np.all(np.diff(ty_d) < 0)

    # 2. BaseAnalysisTab zoom-in LoD refines coarsely decimated >8 background sweeps to raw ds=1 samples
    dense_rec = _build_recording(num_trials=20, num_samples=15000, fs=20000.0)  # 300k total > 180k budget
    tab = MetadataDrivenAnalysisTab("rmp_analysis", MagicMock())
    qtbot.addWidget(tab)
    tab._analysis_items = [{"path": dense_rec.source_file, "target_type": "Average Trace", "recording_ref": dense_rec}]
    tab._on_analysis_item_selected(0)

    assert len(tab._base_lod_sources) >= 1
    # Zoom tightly into a 5 ms window (100 raw samples per sweep -> well under layer budget -> exact ds=1 samples)
    tab.plot_widget.setXRange(0.100, 0.105, padding=0)
    tab._refresh_base_multi_sweep_lod()
    layer_sweeps, first_curve, _ = tab._base_lod_sources[0]
    first_t, first_y = layer_sweeps[0]
    win_mask = (first_t >= 0.100) & (first_t <= 0.105)
    # Every raw sample timestamp inside [0.100, 0.105] is present undecimated in first_curve.xData
    finite_x = first_curve.xData[np.isfinite(first_curve.xData)]
    assert np.all(np.isin(first_t[win_mask], finite_x))

    # 3. PlotExporter exports all 20 full-resolution undecimated sweeps individually in PDF and restores LoD after SVG
    all_exported = [
        tr
        for c in tab.plot_widget.listDataItems()
        if getattr(c, "curve_type", None) == "trial_trace"
        for tr in _extract_item_export_traces(c)
    ]
    assert len(all_exported) == 20
    assert all(len(x_tr) == 15000 for x_tr, _ in all_exported)

    tab.plot_widget.setXRange(0.0, 0.75, padding=0)
    tab._refresh_base_multi_sweep_lod()
    lod_len_before = len(first_curve.xData)

    pdf_out = tmp_path / "multisweep_fullres.pdf"
    svg_out = tmp_path / "multisweep_fullres.svg"
    exporter = PlotExporter(recording=dense_rec, plot_canvas_widget=tab.plot_widget)
    assert exporter.export(str(pdf_out), "pdf", 300) is True
    assert pdf_out.is_file() and pdf_out.stat().st_size > 1024
    assert exporter.export(str(svg_out), "svg", 300) is True
    assert svg_out.is_file() and svg_out.stat().st_size > 1024
    # Screen LoD buffer is cleanly restored after full-res SVG export capture
    assert len(first_curve.xData) == lod_len_before
