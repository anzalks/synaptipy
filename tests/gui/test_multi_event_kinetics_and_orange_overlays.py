# tests/gui/test_multi_event_kinetics_and_orange_overlays.py
# -*- coding: utf-8 -*-
"""
End-to-end regression tests for:
1. Matplotlib Orange (#ff7f0e) trace and AUC overlays (replacing legacy cyan #00cfff).
2. Complete per-event waveform kinetics (peak, peak time, stim-to-peak, onset-to-peak,
   10-90% rise, tau_rise, 90-10% decay, tau_decay, FWHM, AUC, charge) across all
   event-detection, evoked-response, spike, intrinsic, firing, and plugin tabs.
3. Multi-event GUI Per-Event Breakdown table and relational _events.csv / Batch exports.
"""

import csv
import importlib.util
from pathlib import Path

import numpy as np
import pyqtgraph as pg
import pytest

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.file_readers import NeoAdapter
from synaptipy.shared.plot_customization import (
    get_auc_brush,
    get_plot_customization_manager,
    get_trace_overlay_pen,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_plugin(rel_path: str, mod_name: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _make_multi_epsp_trace(fs: float = 20000.0, onsets_s=(0.15, 0.45, 0.75, 1.05), amp_mv: float = 12.0):
    rng = np.random.default_rng(42)
    t = np.arange(int(1.4 * fs), dtype=float) / fs
    v = np.full_like(t, -65.0) + rng.normal(0.0, 0.15, size=len(t))
    tau_r = 0.0008
    tau_d = 0.0080
    for onset in onsets_s:
        dt = np.maximum(0.0, t - onset)
        shape = np.exp(-dt / tau_d) - np.exp(-dt / tau_r)
        shape[t < onset] = 0.0
        shape /= float(np.max(shape))
        v += amp_mv * shape
    return t, v, fs


def test_matplotlib_orange_default_and_cyan_migration(qapp):
    """trace_overlay and auc_fill must use Matplotlib Orange (#ff7f0e) and migrate #00cfff."""
    mgr = get_plot_customization_manager()
    mgr.reset_to_defaults()

    pen = get_trace_overlay_pen()
    c_pen = pen.color()
    assert (c_pen.red(), c_pen.green(), c_pen.blue()) == (255, 127, 14)

    brush = get_auc_brush()
    c_brush = brush.color()
    assert (c_brush.red(), c_brush.green(), c_brush.blue()) == (255, 127, 14)

    # Simulate persisted legacy cyan preference in QSettings and confirm migration
    mgr._settings.setValue("trace_overlay/color", "#00cfff")
    mgr._load_user_preferences()
    assert mgr.defaults["trace_overlay"]["color"].lower() == "#ff7f0e"


@pytest.mark.parametrize("analysis_name", ["event_detection_threshold", "event_detection_deconvolution"])
def test_synaptic_events_multi_event_kinetics_and_orange_overlays(qapp, analysis_name):
    """Both Event (Amplitude) and Event (Template) must compute per-event kinetics and draw N orange overlays."""
    onsets = (0.15, 0.45, 0.75, 1.05)
    t, v, fs = _make_multi_epsp_trace(onsets_s=onsets, amp_mv=12.0)

    kwargs = (
        {"direction": "positive", "threshold": 4.0}
        if analysis_name == "event_detection_threshold"
        else {
            "direction": "positive",
            "threshold_sd": 5.0,
            "tau_rise_ms": 0.8,
            "tau_decay_ms": 8.0,
        }
    )
    res = AnalysisRegistry.execute(analysis_name, v, t, fs, **kwargs).as_dict()
    m = res["metrics"]

    assert m["event_count"] == 4
    for req_scalar in (
        "mean_rise_time_ms",
        "mean_tau_rise_ms",
        "mean_decay_time_ms",
        "mean_tau_decay_ms",
        "mean_fwhm_ms",
        "mean_onset_to_peak_ms",
        "mean_auc",
        "total_auc",
    ):
        assert (
            np.isfinite(m[req_scalar]) and m[req_scalar] > 0.0
        ), f"{analysis_name}: invalid {req_scalar}={m.get(req_scalar)}"

    for req_arr in (
        "event_times",
        "event_peaks",
        "event_baselines",
        "event_local_amplitudes",
        "event_onset_to_peak_ms",
        "event_rise_times_ms",
        "event_tau_rise_ms",
        "event_decay_times_ms",
        "event_tau_decay_ms",
        "event_fwhm_ms",
        "event_aucs",
    ):
        assert len(m[req_arr]) == 4, f"{analysis_name}: expected 4 items in {req_arr}"
        assert all(np.isfinite(x) for x in m[req_arr]), f"{analysis_name}: non-finite entry in {req_arr}"

    tab = MetadataDrivenAnalysisTab(analysis_name, NeoAdapter())
    try:
        tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "mV"}
        tab._display_analysis_results(res)
        tab._plot_analysis_visualizations(res)

        fills = [it for it in tab._dynamic_plot_items if isinstance(it, pg.FillBetweenItem)]
        traces = [
            it
            for it in tab._dynamic_plot_items
            if isinstance(it, pg.PlotCurveItem) and getattr(it, "_synaptipy_role", None) == "trace_overlay"
        ]
        assert len(fills) == 4
        assert len(traces) == 4
        assert not tab.event_details_table.isHidden()
        assert tab.event_details_table.rowCount() == 4
    finally:
        tab.cleanup()
        tab.close()


def test_evoked_ppr_and_stp_kinetics_stim_to_peak_and_orange_overlays(qapp):
    """Evoked Sync, N-pulse PPR, and Stimulus Train STP must report stim_to_peak_ms, kinetics, and orange AUC fills."""
    stim_times = (0.10, 0.30, 0.50)
    fs = 20000.0
    t = np.arange(int(0.8 * fs), dtype=float) / fs
    ttl = np.zeros_like(t)
    v = np.full_like(t, -70.0)
    for idx, st in enumerate(stim_times):
        i0 = int(round(st * fs))
        ttl[i0 : i0 + 20] = 5.0
        # Plant inward EPSC starting 2.5 ms after TTL onset
        ev_on = st + 0.0025
        dt = np.maximum(0.0, t - ev_on)
        shape = np.exp(-dt / 0.010) - np.exp(-dt / 0.001)
        shape[t < ev_on] = 0.0
        shape /= float(np.max(shape))
        v -= (40.0 + idx * 10.0) * shape

    ppr_res = AnalysisRegistry.execute(
        "paired_pulse_ratio",
        v,
        t,
        fs,
        use_ttl=True,
        ttl_data=ttl,
        n_pulses=3,
        polarity="negative",
        response_window_ms=40.0,
    ).as_dict()
    pm = ppr_res["metrics"]
    for p_i in (1, 2, 3):
        for k_prefix in (
            "peak_time_s",
            "peak_value",
            "stim_to_peak_ms",
            "rise_time_ms",
            "tau_rise_ms",
            "decay_time_ms",
            "decay_tau_ms",
            "auc",
        ):
            val = pm.get(f"{k_prefix}_p{p_i}")
            assert val is not None and np.isfinite(val), f"PPR missing/NaN {k_prefix}_p{p_i}: {val}"
        assert pm[f"stim_to_peak_ms_p{p_i}"] > 2.5

    stp_res = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=True,
        ttl_data=ttl,
        n_pulses=3,
        polarity="negative",
        response_window_ms=40.0,
    ).as_dict()
    sm = stp_res["metrics"]
    assert len(sm["event_stim_to_peak_ms"]) == 3
    assert len(sm["event_aucs"]) == 3
    assert np.isfinite(sm["mean_stim_to_peak_ms"]) and sm["mean_stim_to_peak_ms"] > 2.5

    opto_res = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        ttl_data=ttl,
        event_detection_type="Events (Threshold)",
        event_direction="negative",
        response_polarity="min",
        response_window_ms=40.0,
        amplitude_window_ms=60.0,
    ).as_dict()
    om = opto_res["metrics"]
    assert len(om["event_stim_to_peak_ms"]) == 3
    assert len(om["event_aucs"]) == 3

    for a_name, res in (
        ("paired_pulse_ratio", ppr_res),
        ("stimulus_train_stp", stp_res),
        ("optogenetic_sync", opto_res),
    ):
        tab = MetadataDrivenAnalysisTab(a_name, NeoAdapter())
        try:
            tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "pA"}
            tab._display_analysis_results(res)
            tab._plot_analysis_visualizations(res)
            fills = [it for it in tab._dynamic_plot_items if isinstance(it, pg.FillBetweenItem)]
            traces = [
                it
                for it in tab._dynamic_plot_items
                if isinstance(it, pg.PlotCurveItem) and getattr(it, "_synaptipy_role", None) == "trace_overlay"
            ]
            assert len(fills) == 3, f"{a_name}: expected 3 orange AUC fills, got {len(fills)}"
            assert len(traces) == 3, f"{a_name}: expected 3 orange trace overlays, got {len(traces)}"
            assert tab.event_details_table.rowCount() == 3
        finally:
            tab.cleanup()
            tab.close()


def test_synaptic_charge_plugin_multi_event_and_csv_events_export(qapp, tmp_path):
    """synaptic_charge plugin must detect all EPSPs in window, render orange overlays, and export _events.csv."""
    _load_plugin("examples/plugins/synaptic_charge.py", "sc_multi_test")
    t, v, fs = _make_multi_epsp_trace(onsets_s=(0.20, 0.45, 0.70), amp_mv=14.0)

    res = AnalysisRegistry.execute(
        "synaptic_charge",
        v,
        t,
        fs,
        window_start=0.15,
        window_end=0.95,
        detection_method="Positive Peak",
        channel_units="mV",
        detect_all_events=True,
    ).as_dict()
    m = res["metrics"]
    assert m["Event_Count"] == 3
    assert np.isfinite(m["Rise_Time_10_90_ms"])
    assert np.isfinite(m["Tau_Rise_ms"])
    assert np.isfinite(m["Decay_Time_90_10_ms"])
    assert np.isfinite(m["Tau_Decay_ms"])
    assert len(m["event_aucs"]) == 3

    tab = MetadataDrivenAnalysisTab("synaptic_charge", NeoAdapter())
    try:
        tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "mV"}
        tab._display_analysis_results(res)
        tab._plot_analysis_visualizations(res)
        fills = [it for it in tab._dynamic_plot_items if isinstance(it, pg.FillBetweenItem)]
        traces = [
            it
            for it in tab._dynamic_plot_items
            if isinstance(it, pg.PlotCurveItem) and getattr(it, "_synaptipy_role", None) == "trace_overlay"
        ]
        assert len(fills) == 3
        assert len(traces) == 3
        assert tab.event_details_table.rowCount() == 3
    finally:
        tab.cleanup()
        tab.close()

    # Verify both direct GUI export and BatchAnalysisEngine sanitised export write full _events.csv
    summary_csv = tmp_path / "syn_results.csv"
    row_for_export = {
        "analysis_type": "Synaptic Charge (AUC)",
        "source_file_name": "cell_01.abf",
        "channel_name": "IN0",
        "trial_index_used": 0,
        "metrics": m,
    }
    assert CSVExporter().export_analysis_results([row_for_export], summary_csv)
    events_csv = tmp_path / "syn_results_events.csv"
    assert events_csv.is_file()
    with open(events_csv, "r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 3
    for col in (
        "Time_s",
        "Amplitude",
        "Peak_Value",
        "Local_Baseline",
        "Stim_To_Peak_ms",
        "Onset_To_Peak_ms",
        "Rise_Time_10_90_ms",
        "Tau_Rise_ms",
        "Decay_Time_90_10_ms",
        "Tau_Decay_ms",
        "FWHM_ms",
        "AUC",
    ):
        assert col in rows[0], f"Missing exported per-event column {col}"
        assert np.isfinite(float(rows[0][col]))

    # Also test BatchAnalysisEngine._sanitise_result_for_export -> export_events round-trip
    batch_row = BatchAnalysisEngine._sanitise_result_for_export(
        {"file_name": "cell_01.abf", "channel_name": "IN0", "trial_index": 0, **dict(m)}
    )
    batch_csv = tmp_path / "batch_out.csv"
    assert CSVExporter().export_events([batch_row], batch_csv)
    batch_events_csv = tmp_path / "batch_out_events.csv"
    with open(batch_events_csv, "r", encoding="utf-8") as fh:
        b_rows = list(csv.DictReader(fh))
    assert len(b_rows) == 3
    assert "Tau_Rise_ms" in b_rows[0] and "Tau_Decay_ms" in b_rows[0] and "AUC" in b_rows[0]
