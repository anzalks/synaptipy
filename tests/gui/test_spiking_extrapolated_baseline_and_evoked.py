# tests/gui/test_spiking_extrapolated_baseline_and_evoked.py
# -*- coding: utf-8 -*-
"""
Regression tests for:
1. 'Evoked' display rename (replacing 'Evoked Sync') and manual onset + frequency timing
   across Evoked, Paired-Pulse Ratio, Stimulus Train (STP), and Opto Latency Jitter.
2. Negative pre-stimulus baseline spinbox acceptance (-5 ms == +5 ms pre-stim window).
3. 10 Hz / 2 s spiking + summating EPSP trace (modeled on IN1 - Trial 27):
   - Ignore Spikes excluding suprathreshold action potentials and monotonic post-spike decay slopes
   - 3-mode baselines: Extrapolated Decay (anchored at recording start and extrapolated across spikes),
     Per-Trial (Recording Start), and Individual (Pre-Pulse / Pre-Event)
   - Full rise+decay fitted curves and fitted amplitude extraction across tabs and plugins.
4. Distinct baseline curve color (#2ca02c green dashed) vs. shared fitted-curve / AUC color
   (#ff7f0e Matplotlib Orange at 95% vs. 25% opacity) + Fitted_Amplitude table/CSV export.
"""

import csv
import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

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
    get_baseline_overlay_pen,
    get_blanked_spike_brush,
    get_event_fit_overlay_pen,
    get_plot_customization_manager,
    get_scatter_pen_and_brush,
    get_single_trial_pen,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_plugin(rel_path: str, mod_name: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _make_10hz_2s_spiking_summating_trace(fs: float = 20000.0):
    """Synthesize a 2.0 s current-clamp trace with 10 Hz stimulation starting at t = 0.0 s.

    Mirrors IN1 - Trial 27:
    - Quiet resting membrane potential V_rest = -63.0 mV during 0.00-0.055 s
    - Suprathreshold spikes (+8 mV peak) with slow 70 ms post-spike depolarizing decay tails
      triggered near 0.10, 0.30, 0.61, 0.82, 1.24, 1.31, and 1.83 s
    - Pure falling post-spike decay intervals with NO EPSP at pulses 0.2, 0.4, 0.7, 1.0, 1.5, 1.9 s
    - Genuine subthreshold EPSPs (+13 mV, tau_rise=2 ms, tau_decay=25 ms) at:
        0.058 s (pulse 0.0 s, from V_rest),
        0.515 s (pulse 0.5 s, near V_rest),
        0.945 s (pulse 0.9 s, riding on post-spike decay tail of 0.82 s spike),
        1.435 s (pulse 1.4 s, riding on post-spike decay tail of 1.31 s spike),
        1.680 s (pulse 1.6 s, near V_rest).
    """
    rng = np.random.default_rng(123)
    t = np.arange(int(2.0 * fs), dtype=float) / fs
    v_rest = -63.0
    v = np.full_like(t, v_rest) + rng.normal(0.0, 0.08, size=len(t))

    spike_times_s = (0.105, 0.302, 0.615, 0.822, 1.242, 1.312, 1.832)
    for sp_t in spike_times_s:
        dt = t - sp_t
        # Fast 1.2 ms action potential spike reaching ~ +8 mV
        ap_mask = (dt >= 0.0) & (dt < 0.0025)
        ap_phase = dt[ap_mask] / 0.0025
        v[ap_mask] += 71.0 * np.sin(np.pi * ap_phase) ** 1.4
        # Slow post-spike ADP/depolarized decay tail (+17 mV decaying with tau = 70 ms)
        tail_mask = dt >= 0.0020
        v[tail_mask] += 17.0 * np.exp(-(dt[tail_mask] - 0.0020) / 0.070)

    epsp_specs = (
        (0.058, 13.5),
        (0.515, 13.0),
        (0.945, 13.0),
        (1.435, 12.5),
        (1.680, 13.0),
    )
    tau_r = 0.0020
    tau_d = 0.0250
    for onset_s, amp_mv in epsp_specs:
        dt = np.maximum(0.0, t - onset_s)
        shape = np.exp(-dt / tau_d) - np.exp(-dt / tau_r)
        shape[t < onset_s] = 0.0
        shape /= float(np.max(shape))
        v += amp_mv * shape

    return t, v, fs, v_rest, epsp_specs


def test_evoked_method_label_and_manual_frequency_modes(qtbot):
    """Evoked Responses must display 'Evoked' (not 'Evoked Sync') and support frequency input without TTL."""
    tab = MetadataDrivenAnalysisTab("evoked_responses", neo_adapter=MagicMock())
    qtbot.addWidget(tab)

    labels = [tab.method_combobox.itemText(i) for i in range(tab.method_combobox.count())]
    assert "Evoked" in labels
    assert "Evoked Sync" not in labels

    # PPR manual frequency mode: Onset + Frequency (Hz)
    fs = 20000.0
    t = np.arange(int(0.6 * fs), dtype=float) / fs
    v = np.full_like(t, -65.0)
    for k in range(4):
        st = 0.10 + k * 0.05  # 20 Hz
        dt = np.maximum(0.0, t - (st + 0.002))
        shape = np.exp(-dt / 0.012) - np.exp(-dt / 0.0015)
        shape[t < st + 0.002] = 0.0
        shape /= float(np.max(shape))
        v += (10.0 - 1.5 * k) * shape

    ppr_res = AnalysisRegistry.execute(
        "paired_pulse_ratio",
        v,
        t,
        fs,
        use_ttl=False,
        manual_timing_mode="Onset + Frequency (Hz)",
        stim1_onset_s=0.10,
        stim_frequency_hz=20.0,
        n_pulses=4,
        polarity="positive",
        response_window_ms=40.0,
    ).as_dict()
    pm = ppr_res["metrics"]
    assert pm["ppr_error"] is None
    assert pm["_stim_onsets"] == pytest.approx([0.10, 0.15, 0.20, 0.25], abs=1e-6)
    assert np.isfinite(pm["ratio_p2"]) and np.isfinite(pm["fitted_amplitude_p1"])

    # Opto Latency Jitter plugin without TTL using stim_frequency_hz
    _load_plugin("examples/plugins/opto_jitter.py", "opto_jitter_manual_freq_test")
    v_sp = v.copy()
    v_sp[int(0.104 * fs)] = 15.0
    v_sp[int(0.155 * fs)] = 15.0
    oj_res = AnalysisRegistry.execute(
        "opto_jitter",
        [v_sp, v_sp],
        [t, t],
        fs,
        use_ttl=False,
        stim_start_s=0.10,
        stim_frequency_hz=20.0,
        n_pulses=2,
        ap_threshold=-10.0,
    ).as_dict()
    assert oj_res["metrics"]["Success Count"] == 4
    assert oj_res["metrics"]["Response Probability (%)"] == pytest.approx(100.0)


def test_negative_pre_stim_baseline_spinbox_and_equivalence(qtbot):
    """Pre-Stim Baseline spinboxes must accept negative values (e.g. -5.0 ms) as time before stimulus."""
    tab = MetadataDrivenAnalysisTab("optogenetic_sync", neo_adapter=MagicMock())
    qtbot.addWidget(tab)
    bl_widget = tab.param_generator.widgets["baseline_window_ms"]
    assert bl_widget.minimum() < 0.0
    bl_widget.setValue(-5.0)
    assert bl_widget.value() == pytest.approx(-5.0)

    fs = 20000.0
    t = np.arange(int(0.5 * fs), dtype=float) / fs
    v = np.full_like(t, -64.0)
    dt = np.maximum(0.0, t - 0.103)
    shape = np.exp(-dt / 0.015) - np.exp(-dt / 0.0015)
    shape[t < 0.103] = 0.0
    v += 9.0 * (shape / float(np.max(shape)))

    res_pos = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.10,
        stim_frequency_hz=10.0,
        n_pulses=1,
        polarity="positive",
        baseline_mode="Individual (Pre-Pulse)",
        baseline_window_ms=5.0,
    ).as_dict()["metrics"]
    res_neg = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.10,
        stim_frequency_hz=10.0,
        n_pulses=1,
        polarity="positive",
        baseline_mode="Individual (Pre-Pulse)",
        baseline_window_ms=-5.0,
    ).as_dict()["metrics"]
    assert res_neg["r1_amplitude"] == pytest.approx(res_pos["r1_amplitude"], rel=1e-9)
    assert res_neg["event_baselines"] == pytest.approx(res_pos["event_baselines"], rel=1e-9)


def test_10hz_2s_spiking_trace_ignore_spikes_and_3_baseline_modes(qapp):
    """10 Hz / 2 s spiking trace (stim at t=0): ignore spikes, reject falling tails, compare 3 baseline modes."""
    t, v, fs, v_rest_true, epsp_specs = _make_10hz_2s_spiking_summating_trace()

    # 1A. Subthreshold-only spike exclusion mode: keeps ONLY the 5 purely non-spiking EPSPs
    stp_extrap = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        polarity="positive",
        response_window_ms=95.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_pad_mode="Auto (Derivative Knee)",
        spike_cutoff=-20.0,
    ).as_dict()
    sm = stp_extrap["metrics"]

    # Anchor resting baseline from quiet recording start (0.00-0.055 s) despite stim_start_s=0.0!
    assert sm["resting_baseline"] == pytest.approx(v_rest_true, abs=0.6)
    assert sm["spikes_ignored_count"] >= 5

    # No detected peaks may sit on suprathreshold spikes or at monotonic decay boundaries (0.2, 0.4, 0.7, 1.5, 1.9)
    detected_times = np.asarray(sm["event_times"], dtype=float)
    detected_peaks = np.asarray(sm["event_peaks"], dtype=float)
    assert np.all(detected_peaks < -20.0)
    for empty_pulse_s in (0.2, 0.4, 0.7, 1.0, 1.5, 1.9):
        assert not np.any(
            np.abs(detected_times - (empty_pulse_s + 0.001)) < 0.003
        ), f"False peak marker placed on monotonic post-spike decay slope at {empty_pulse_s}s: {detected_times}"

    # All 5 genuine subthreshold EPSPs must be recovered with full kinetics & fitted amplitudes
    assert len(detected_times) == len(epsp_specs)
    for exp_onset, _ in epsp_specs:
        assert np.any((detected_times > exp_onset) & (detected_times < exp_onset + 0.020))

    for arr_key in (
        "event_local_amplitudes",
        "event_fitted_amplitudes",
        "event_tau_rise_ms",
        "event_tau_decay_ms",
        "event_aucs",
        "event_stim_to_peak_ms",
    ):
        vals = np.asarray(sm[arr_key], dtype=float)
        assert len(vals) == 5
        assert np.all(np.isfinite(vals)) and np.all(vals > 0.0), f"Invalid {arr_key}: {vals}"

    # EPSP #3 (onset 0.945 s) rides on the decaying tail of the 0.822 s spike:
    # Extrapolated baseline at peak must sit above V_rest, yielding accurate ~13 mV EPSP amplitude
    idx_epsp3 = int(np.argmin(np.abs(detected_times - 0.952)))
    assert sm["event_baselines"][idx_epsp3] > v_rest_true + 1.0
    assert sm["event_local_amplitudes"][idx_epsp3] == pytest.approx(13.0, abs=2.5)

    # Compare against Per-Trial (Recording Start) baseline mode on the exact same trace
    stp_pertrial = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        polarity="positive",
        response_window_ms=95.0,
        baseline_mode="Per-Trial (Recording Start)",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert np.allclose(stp_pertrial["event_baselines"], stp_pertrial["resting_baseline"], atol=1e-6)
    # Because EPSP #3 rides on a depolarized post-spike tail, Per-Trial amplitude exceeds Extrapolated
    assert stp_pertrial["event_local_amplitudes"][idx_epsp3] > sm["event_local_amplitudes"][idx_epsp3] + 1.0

    # 1B. Reconstruct Expected PSP (Fit to Baseline) + Auto (Derivative Knee) (default mode!):
    # Reconstructs the 7 spiked underlying EPSPs across their masked spikes + 5 subthreshold EPSPs = 12 expected EPSPs,
    # extends every fitted curve down to baseline, and computes expected single-EPSP AUCs!
    stp_reconstruct = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        polarity="positive",
        response_window_ms=95.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Reconstruct Expected PSP (Fit to Baseline)",
        spike_pad_mode="Auto (Derivative Knee)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    rec_times = np.asarray(stp_reconstruct["event_times"], dtype=float)
    rec_peaks = np.asarray(stp_reconstruct["event_peaks"], dtype=float)
    rec_aucs = np.asarray(stp_reconstruct["event_aucs"], dtype=float)
    assert len(rec_times) == 12  # 5 subthreshold + 7 reconstructed spiked EPSPs; all 8 empty failure windows rejected!
    assert np.all(rec_peaks < -25.0)  # Reconstructed expected EPSP crests sit at ~-45 mV, never +8 mV spikes!
    assert np.all(np.isfinite(rec_aucs)) and np.all(rec_aucs > 200.0)  # Full extended single-EPSP area to baseline

    # Evoked (optogenetic_sync) without TTL at 10 Hz for 2 s with both Reconstruct (default) and Subthreshold-Only
    ev_rec = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        event_detection_type="Events (Threshold)",
        event_direction="positive",
        event_threshold=4.0,
        response_polarity="max",
        response_window_ms=80.0,
        amplitude_window_ms=95.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert ev_rec["resting_baseline"] == pytest.approx(v_rest_true, abs=0.6)
    assert len(ev_rec["event_fitted_amplitudes"]) == 12
    assert np.all(np.asarray(ev_rec["event_peaks"]) < -25.0)

    ev_sub = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        event_detection_type="Events (Threshold)",
        event_direction="positive",
        event_threshold=4.0,
        response_polarity="max",
        response_window_ms=80.0,
        amplitude_window_ms=95.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert len(ev_sub["event_fitted_amplitudes"]) == 5

    # Event (Amplitude), Event (Template), and Synaptic Charge plugin with Ignore Spikes on the spiking trace
    ev_amp_sub = AnalysisRegistry.execute(
        "event_detection_threshold",
        v,
        t,
        fs,
        direction="positive",
        threshold=5.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert ev_amp_sub["event_count"] == 5
    assert np.all(np.asarray(ev_amp_sub["event_peaks"]) < -20.0)
    assert len(ev_amp_sub["event_fitted_amplitudes"]) == 5

    ev_amp_rec = AnalysisRegistry.execute(
        "event_detection_threshold",
        v,
        t,
        fs,
        direction="positive",
        threshold=5.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Reconstruct Expected PSP (Fit to Baseline)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert ev_amp_rec["event_count"] == 12
    assert np.all(np.asarray(ev_amp_rec["event_peaks"]) < -25.0)

    ev_tpl = AnalysisRegistry.execute(
        "event_detection_deconvolution",
        v,
        t,
        fs,
        direction="positive",
        threshold_sd=4.0,
        tau_rise_ms=2.0,
        tau_decay_ms=25.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert ev_tpl["event_count"] == 5
    assert np.all(np.asarray(ev_tpl["event_peaks"]) < -20.0)

    _load_plugin("examples/plugins/synaptic_charge.py", "sc_spiking_trace_test")
    sc_res = AnalysisRegistry.execute(
        "synaptic_charge",
        v,
        t,
        fs,
        window_start=0.0,
        window_end=1.95,
        detection_method="Positive Peak",
        channel_units="mV",
        detect_all_events=True,
        baseline_method="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert sc_res["Event_Count"] == 5
    assert sc_res["Spikes_Ignored_Count"] >= 5


def test_color_transparency_contract_and_fitted_values_in_gui_and_exports(qtbot, tmp_path):
    """Baseline and fit curves must use different colors; fit curve and AUC share #ff7f0e with different alphas."""
    mgr = get_plot_customization_manager()
    mgr.reset_to_defaults()

    bl_pen = get_baseline_overlay_pen()
    fit_pen = get_event_fit_overlay_pen()
    auc_brush = get_auc_brush()

    bl_rgb = (bl_pen.color().red(), bl_pen.color().green(), bl_pen.color().blue())
    fit_rgb = (fit_pen.color().red(), fit_pen.color().green(), fit_pen.color().blue())
    auc_rgb = (auc_brush.color().red(), auc_brush.color().green(), auc_brush.color().blue())

    # 1. Baseline curve and fitted curve must have DIFFERENT colors (#2ca02c green vs #ff7f0e orange)
    assert bl_rgb != fit_rgb
    assert bl_rgb == (44, 160, 44)

    # 2. Fitted curve and AUC fill must share the EXACT SAME RGB color (#ff7f0e) with DIFFERENT transparencies
    assert fit_rgb == auc_rgb == (255, 127, 14)
    assert fit_pen.color().alpha() > auc_brush.color().alpha()
    assert fit_pen.color().alpha() >= 220  # ~95% opacity
    assert 30 <= auc_brush.color().alpha() <= 100  # ~25% opacity

    # 3. Verify plotted items, Per-Event Breakdown 'Fitted Amp' column, and exported Fitted_Amplitude in _events.csv
    t, v, fs, _, _ = _make_10hz_2s_spiking_summating_trace()
    res = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        polarity="positive",
        response_window_ms=95.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spike_cutoff=-20.0,
    ).as_dict()

    tab = MetadataDrivenAnalysisTab("stimulus_train_stp", NeoAdapter())
    qtbot.addWidget(tab)
    try:
        tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "mV"}
        tab._display_analysis_results(res)
        tab._plot_analysis_visualizations(res)

        bl_items = [it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "baseline_overlay"]
        fit_items = [
            it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "event_fit_overlay"
        ]
        auc_fills = [
            it
            for it in tab._dynamic_plot_items
            if isinstance(it, pg.FillBetweenItem) and getattr(it, "_synaptipy_role", None) == "auc_fill"
        ]
        blanked_fills = [
            it
            for it in tab._dynamic_plot_items
            if isinstance(it, pg.FillBetweenItem) and getattr(it, "_synaptipy_role", None) == "blanked_spike_fill"
        ]
        blanked_regions = [
            it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "blanked_spike_region"
        ]
        trace_overlays = [
            it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "trace_overlay"
        ]

        assert len(bl_items) >= 1
        assert len(fit_items) == 12
        assert len(auc_fills) == 12
        assert len(blanked_fills) == 7
        assert len(blanked_regions) == 7

        # Baseline curves must never draw vertical jumps up into event peaks
        for bl_curve in bl_items:
            _, by_vals = bl_curve.getData()
            if len(by_vals) >= 2:
                assert float(np.max(np.abs(np.diff(by_vals)))) < 2.0

        blanked_brush = get_blanked_spike_brush()
        blanked_rgb = (blanked_brush.color().red(), blanked_brush.color().green(), blanked_brush.color().blue())
        assert blanked_rgb == (148, 103, 189)
        assert blanked_rgb != bl_rgb
        assert blanked_rgb != fit_rgb

        # Orange trace_overlay curves must mask out blanked spike windows so spikes are strictly purple
        for tr_item in trace_overlays:
            _, y_vals = tr_item.getData()
            finite_y = y_vals[np.isfinite(y_vals)]
            if finite_y.size > 0:
                assert float(np.max(finite_y)) < -18.0

        headers = [
            tab.event_details_table.horizontalHeaderItem(c).text() for c in range(tab.event_details_table.columnCount())
        ]
        assert "Fitted Amp" in headers
        assert "Baseline" in headers
        assert "Tau Rise (ms)" in headers
        assert "Tau Decay (ms)" in headers
        assert "AUC" in headers
    finally:
        tab.cleanup()
        tab.close()

    batch_row = BatchAnalysisEngine._sanitise_result_for_export(
        {"file_name": "trial27.abf", "channel_name": "IN1", "trial_index": 27, **dict(res["metrics"])}
    )
    out_csv = tmp_path / "trial27.csv"
    assert CSVExporter().export_events([batch_row], out_csv)
    with open(tmp_path / "trial27_events.csv", "r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 12
    assert "Fitted_Amplitude" in rows[0]
    assert "Local_Baseline" in rows[0]
    assert all(np.isfinite(float(r["Fitted_Amplitude"])) and float(r["Fitted_Amplitude"]) > 0 for r in rows)

    from synaptipy.application.plugin_manager import PluginManager

    failures = PluginManager.load_plugins()
    assert failures == [], f"Bundled plugin load failures: {failures}"


def test_cross_mode_event_and_evoked_parity(qapp):
    """All event and evoked modes must share stimulus timing, detection modes, polarity, and blanked overlays."""
    t, v, fs, _, _ = _make_10hz_2s_spiking_summating_trace()

    # 1. Synaptic Events (Amplitude & Template) with manual 10 Hz / 20-pulse stimulus timing
    for ev_mode, extra in (
        ("event_detection_threshold", {"threshold": 5.0}),
        ("event_detection_deconvolution", {"threshold_sd": 4.0, "tau_rise_ms": 2.0, "tau_decay_ms": 25.0}),
    ):
        m = AnalysisRegistry.execute(
            ev_mode,
            v,
            t,
            fs,
            direction="positive",
            stim_timing_mode="Manual (Onset + Frequency)",
            stim_start_s=0.0,
            stim_frequency_hz=10.0,
            n_pulses=20,
            baseline_mode="Extrapolated Decay",
            baseline_window_ms=-5.0,
            ignore_spikes=True,
            spike_cutoff=-20.0,
            **extra,
        ).as_dict()["metrics"]
        assert m["event_count"] == 12
        assert len(m["_stim_onsets"]) == 20
        assert len(m["_blanked_spike_x"]) == 7
        assert m["blanked_spike_auc"] > 0.0
        assert all(np.isfinite(lat) and lat >= 0.0 for lat in m["event_stim_to_peak_ms"])

    # 2. Evoked: polarity must follow event_direction even if response_polarity was left at 'min',
    #    and Spikes + Ignore Spikes must populate consistent optical_latency_ms and response_probability.
    ev_no_mixup = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        event_detection_type="Events (Threshold)",
        event_direction="positive",
        response_polarity="min",  # Deliberately opposite; must be ignored in Events (Threshold) mode
        event_threshold=4.0,
        amplitude_window_ms=95.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert len(ev_no_mixup["event_fitted_amplitudes"]) == 12
    assert len(ev_no_mixup["_blanked_spike_x"]) == 7

    ev_spikes_ignored = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.0,
        stim_frequency_hz=10.0,
        n_pulses=20,
        event_detection_type="Spikes",
        response_polarity="max",
        amplitude_window_ms=95.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert ev_spikes_ignored["Success Count"] == 12
    assert ev_spikes_ignored["Failure Count"] == 8
    assert ev_spikes_ignored["response_probability"] == pytest.approx(0.60)
    assert np.isfinite(ev_spikes_ignored["optical_latency_ms"])

    # 3. Paired-Pulse Ratio & Stimulus Train (STP) using Events (Threshold) and Events (Template) modes
    for det_mode in ("Window Peak", "Events (Threshold)", "Events (Template)"):
        stp_m = AnalysisRegistry.execute(
            "stimulus_train_stp",
            v,
            t,
            fs,
            use_ttl=False,
            stim_start_s=0.0,
            stim_frequency_hz=10.0,
            n_pulses=20,
            polarity="positive",
            detection_mode=det_mode,
            event_threshold=4.0,
            template_tau_rise_ms=2.0,
            template_tau_decay_ms=25.0,
            template_threshold_sd=4.0,
            baseline_mode="Extrapolated Decay",
            ignore_spikes=True,
            spike_cutoff=-20.0,
        ).as_dict()["metrics"]
        assert stp_m["valid_pulse_count"] == 12, f"STP failed in {det_mode}: {stp_m['valid_pulse_count']}"
        assert len(stp_m["_blanked_spike_x"]) == 7


def test_single_trial_view_enforces_100_percent_opacity_in_explorer_and_analyser(qtbot):
    """Single-trial views must always render at 100% opacity while multi-trial overlays keep custom alpha."""
    from PySide6 import QtWidgets

    from synaptipy.application.gui.explorer.explorer_tab import ExplorerTab
    from synaptipy.core.data_model import Channel, Recording
    from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

    mgr = get_plot_customization_manager()
    mgr.reset_to_defaults()
    mgr.update_preference("single_trial", "opacity", 35)
    try:
        assert get_single_trial_pen(force_opaque=False).color().alpha() < 120
        assert get_single_trial_pen(force_opaque=True).color().alpha() == 255

        fs = 10000.0
        t = np.arange(500, dtype=float) / fs
        sw0 = -65.0 + np.sin(2.0 * np.pi * 10.0 * t)
        sw1 = -64.0 + np.cos(2.0 * np.pi * 10.0 * t)
        ch = Channel(id="0", name="IN1", units="mV", sampling_rate=fs, data_trials=[sw0, sw1])
        ch.t_start = 0.0
        rec = Recording(source_file=Path("opacity_check.abf"))
        rec.channels = {"0": ch}

        # 1. ExplorerTab: OVERLAY_AVG uses 35% background opacity; CYCLE_SINGLE forces 100% opacity (alpha == 255)
        status_bar = QtWidgets.QStatusBar()
        qtbot.addWidget(status_bar)
        explorer = ExplorerTab(NeoAdapter(), NWBExporter(), status_bar)
        qtbot.addWidget(explorer)
        try:
            explorer.show()
            explorer._display_recording(rec)

            explorer.current_plot_mode = ExplorerTab.PlotMode.OVERLAY_AVG
            explorer._update_plot()
            overlay_trials = [
                it
                for it in explorer.plot_canvas.channel_plot_data_items.get("0", [])
                if it.isVisible() and it.opts.get("name") != "Average"
            ]
            assert len(overlay_trials) == 2
            assert all(it.opts["pen"].color().alpha() < 120 for it in overlay_trials)

            explorer.current_plot_mode = ExplorerTab.PlotMode.CYCLE_SINGLE
            explorer.current_trial_index = 0
            explorer._update_plot()
            solo_items = [it for it in explorer.plot_canvas.channel_plot_data_items.get("0", []) if it.isVisible()]
            assert len(solo_items) == 1
            assert solo_items[0].opts["pen"].color().alpha() == 255

            # Live pen refresh must preserve 100% opacity in single-trial view
            explorer.update_plot_pens()
            assert solo_items[0].opts["pen"].color().alpha() == 255
        finally:
            explorer.close()

        # 2. Analyser (MetadataDrivenAnalysisTab): 'average' uses 35% context trials; 'Trial 1' forces 100% opacity
        tab = MetadataDrivenAnalysisTab("rmp_analysis", NeoAdapter())
        qtbot.addWidget(tab)
        try:
            tab.show()
            tab._selected_item_recording = rec
            tab.signal_channel_combobox.clear()
            tab.signal_channel_combobox.addItem("IN1 (mV)", userData="0")
            tab.signal_channel_combobox.setEnabled(True)
            tab.data_source_combobox.clear()
            tab.data_source_combobox.addItem("Average", userData="average")
            tab.data_source_combobox.addItem("Trial 1", userData=0)
            tab.data_source_combobox.setEnabled(True)

            tab.data_source_combobox.setCurrentIndex(0)
            tab._plot_selected_data()
            ctx_curves = [
                it for it in tab.plot_widget.listDataItems() if getattr(it, "curve_type", None) == "trial_trace"
            ]
            assert len(ctx_curves) == 2
            assert all(it.opts["pen"].color().alpha() < 120 for it in ctx_curves)

            tab.data_source_combobox.setCurrentIndex(1)
            tab._plot_selected_data()
            solo_an_curves = [
                it for it in tab.plot_widget.listDataItems() if getattr(it, "_synaptipy_solo_trial", False)
            ]
            assert len(solo_an_curves) == 1
            assert solo_an_curves[0].opts["pen"].color().alpha() == 255

            tab._update_plot_pens_only()
            assert solo_an_curves[0].opts["pen"].color().alpha() == 255
        finally:
            tab.cleanup()
            tab.close()
    finally:
        mgr.reset_to_defaults()


def test_trial_13_multi_event_burst_within_stim_window_and_clean_fitted_auc(qapp):
    """Modeled directly on IN1 - Trial 13:
    - Multiple summating EPSPs inside the same 100 ms stim window (0.215 s + 0.253 s)
    - EPSP whose rising foot starts at 0.292 s before the 0.300 s grid line and peaks at 0.303 s
    - Both a spiked EPSP (0.462 s) and a subthreshold EPSP (0.496 s) inside [0.40, 0.50 s]
    - Isolated EPSPs (1.010 s, 1.250 s) where baseline must stay flat at V_rest without vertical jumps
    - Spiked EPSPs (1.430 s, 1.520 s, 1.770 s) + summating EPSP (1.815 s)
    - End-of-trace spiked EPSP (1.958 s) + subthreshold EPSP (1.976 s) near 2.000 s.
    All modes (Evoked & STP with Window Peak / Threshold / Template, plus Amplitude & Template events)
    must detect all 14 events equally and shade 100% fitted-curve AUCs over clean extrapolated baselines.
    """
    rng = np.random.default_rng(1313)
    fs = 20000.0
    t = np.arange(int(2.0 * fs), dtype=float) / fs
    v_rest = -57.4
    v = np.full_like(t, v_rest) + rng.normal(0.0, 0.05, size=len(t))

    tau_r = 0.0022
    tau_d = 0.0280
    norm_pk = float(
        np.exp(-((tau_r * tau_d / (tau_d - tau_r)) * np.log(tau_d / tau_r)) / tau_d)
        - np.exp(-((tau_r * tau_d / (tau_d - tau_r)) * np.log(tau_d / tau_r)) / tau_r)
    )

    def _add_epsp(onset_s: float, amp_mv: float) -> None:
        dt = np.maximum(0.0, t - onset_s)
        shape = np.where(t > onset_s, (np.exp(-dt / tau_d) - np.exp(-dt / tau_r)) / norm_pk, 0.0)
        v[:] += amp_mv * shape

    def _add_spiked_epsp(onset_s: float, amp_mv: float, spike_delay_s: float = 0.0045) -> None:
        _add_epsp(onset_s, amp_mv)
        sp_t = onset_s + spike_delay_s
        dt = t - sp_t
        ap_m = (dt >= 0.0) & (dt < 0.0022)
        v[ap_m] += 58.0 * np.sin(np.pi * (dt[ap_m] / 0.0022)) ** 1.3

    # 6 spiked EPSPs + 8 subthreshold EPSPs = 14 total synaptic events
    _add_spiked_epsp(0.170, 15.0)
    _add_epsp(0.208, 10.5)  # 1st EPSP in [0.20, 0.30]
    _add_epsp(0.246, 13.5)  # 2nd EPSP in [0.20, 0.30]
    _add_epsp(0.293, 11.0)  # Starts rising before 0.300 s grid line, peaks ~0.301 s!
    _add_spiked_epsp(0.457, 15.5)  # Spike in [0.40, 0.50]
    _add_epsp(0.488, 12.0)  # 2nd EPSP in [0.40, 0.50] right after spike!
    _add_epsp(1.003, 11.5)  # Isolated
    _add_epsp(1.243, 13.0)  # Isolated
    _add_spiked_epsp(1.425, 14.5)
    _add_spiked_epsp(1.515, 14.0)
    _add_spiked_epsp(1.765, 15.0)
    _add_epsp(1.808, 12.5)  # Summating on 1.765 s tail
    _add_spiked_epsp(1.953, 14.5)  # Near recording end
    _add_epsp(1.970, 12.0)  # 2nd event in [1.90, 2.00] near 2.0 s boundary

    for analysis_name, mode_kwargs in (
        (
            "optogenetic_sync",
            {
                "event_detection_type": "Events (Threshold)",
                "event_direction": "positive",
                "event_threshold": 2.0,
                "amplitude_window_ms": 100.0,
            },
        ),
        (
            "optogenetic_sync",
            {"event_detection_type": "Window Peak", "response_polarity": "max", "amplitude_window_ms": 100.0},
        ),
        (
            "optogenetic_sync",
            {
                "event_detection_type": "Events (Template)",
                "template_direction": "positive",
                "template_tau_rise_ms": 2.2,
                "template_tau_decay_ms": 28.0,
                "template_threshold_sd": 3.5,
                "amplitude_window_ms": 100.0,
            },
        ),
        ("stimulus_train_stp", {"polarity": "positive", "detection_mode": "Window Peak", "response_window_ms": 100.0}),
        (
            "stimulus_train_stp",
            {
                "polarity": "positive",
                "detection_mode": "Events (Threshold)",
                "event_threshold": 2.0,
                "response_window_ms": 100.0,
            },
        ),
        (
            "stimulus_train_stp",
            {
                "polarity": "positive",
                "detection_mode": "Events (Template)",
                "template_tau_rise_ms": 2.2,
                "template_tau_decay_ms": 28.0,
                "template_threshold_sd": 3.5,
                "response_window_ms": 100.0,
            },
        ),
    ):
        m = AnalysisRegistry.execute(
            analysis_name,
            v,
            t,
            fs,
            use_ttl=False,
            stim_start_s=0.1,
            stim_frequency_hz=10.0,
            n_pulses=20,
            baseline_mode="Extrapolated Decay",
            extend_to_baseline=True,
            ignore_spikes=True,
            spike_cutoff=-20.0,
            **mode_kwargs,
        ).as_dict()["metrics"]

        n_found = len(m["event_fitted_amplitudes"])
        assert n_found == 14, f"{analysis_name} ({mode_kwargs}): expected 14 events, got {n_found}"
        assert len(m["_blanked_spike_x"]) == 6
        assert len(m["_event_fit_values"]) == 14
        assert len(m["_event_int_y"]) == 14
        # Every single event AUC must shade the fitted curve (never raw-trace slivers)
        for k in range(14):
            assert m["_event_int_y"][k] == m["_event_fit_values"][k]
            assert m["event_aucs"][k] > 50.0
        # Extrapolated baseline curves must be smooth without vertical jumps into peaks
        for bx_seg, by_seg in zip(m["_baseline_curve_x"], m["_baseline_curve_y"]):
            by_arr = np.asarray(by_seg, dtype=float)
            if len(by_arr) >= 2:
                assert float(np.max(np.abs(np.diff(by_arr)))) < 2.0

    # Synaptic Events (Amplitude & Template) must also detect and reconstruct all 14 events identically
    for ev_name, ev_kw in (
        ("event_detection_threshold", {"threshold": 2.0}),
        ("event_detection_deconvolution", {"threshold_sd": 3.5, "tau_rise_ms": 2.2, "tau_decay_ms": 28.0}),
    ):
        em = AnalysisRegistry.execute(
            ev_name,
            v,
            t,
            fs,
            direction="positive",
            stim_timing_mode="Manual (Onset + Frequency)",
            stim_start_s=0.1,
            stim_frequency_hz=10.0,
            n_pulses=20,
            baseline_mode="Extrapolated Decay",
            extend_to_baseline=True,
            ignore_spikes=True,
            spike_cutoff=-20.0,
            **ev_kw,
        ).as_dict()["metrics"]
        assert em["event_count"] == 14, f"{ev_name}: expected 14 events, got {em['event_count']}"
        assert len(em["_blanked_spike_x"]) == 6
        for k in range(14):
            assert em["_event_int_y"][k] == em["_event_fit_values"][k]


def _make_trial_22_spiking_crest_and_delayed_epsps_trace(fs: float = 20000.0):
    """Synthesize IN1 - Trial 22 (0.09 s, 10 Hz, 20 pulses, Individual & Extrapolated baselines):
    1. 1.235 s onset -> 1.248 s subthreshold EPSP (13.0 mV from -60.8 mV)
    2. 1.298 s onset -> 1.309 s spiked EPSP (13.5 mV, spike at 1.306 s to +7 mV)
    3. 1.375 s onset -> broad compound EPSP firing a spike at 1.388 s (INSIDE [1.385, 1.390 s) pre-stim!)
       followed by a smooth post-spike continuation crest at ~1.421 s (-42.9 mV) decaying to 1.460 s
    4. 1.460 s onset -> 1.480 s subthreshold EPSP (10.2 mV on summated tail)
    5. 1.538 s onset -> 1.558 s delayed subthreshold EPSP (11.2 mV after prior decay past 1.490 s grid line)
    6. 1.665 s onset -> 1.693 s early-rising subthreshold EPSP crossing right across the 1.690 s grid line!
    """
    rng = np.random.default_rng(2222)
    t = np.arange(int(2.0 * fs), dtype=float) / fs
    v_rest = -60.8
    v = np.full_like(t, v_rest) + rng.normal(0.0, 0.04, size=len(t))

    def _add_biexp(onset_s: float, amp_mv: float, tau_r_s: float, tau_d_s: float) -> None:
        t_pk = (tau_r_s * tau_d_s / (tau_d_s - tau_r_s)) * float(np.log(tau_d_s / tau_r_s))
        norm = float(np.exp(-t_pk / tau_d_s) - np.exp(-t_pk / tau_r_s))
        dt = np.maximum(0.0, t - onset_s)
        v[:] += np.where(t > onset_s, amp_mv * (np.exp(-dt / tau_d_s) - np.exp(-dt / tau_r_s)) / norm, 0.0)

    def _add_ap(sp_t: float) -> None:
        dt = t - sp_t
        ap_m = (dt >= 0.0) & (dt < 0.0020)
        v[ap_m] += 53.0 * np.sin(np.pi * (dt[ap_m] / 0.0020)) ** 1.3

    _add_biexp(1.235, 13.0, 0.0040, 0.0680)
    _add_biexp(1.298, 9.6, 0.0038, 0.0360)
    _add_ap(1.306)
    # Broad EPSP starting at 1.375 s with early rising-phase spike at 1.388 s and smooth crest around ~1.418 s
    _add_biexp(1.375, 15.8, 0.0240, 0.0680)
    _add_ap(1.388)
    _add_biexp(1.462, 9.2, 0.0065, 0.0360)
    _add_biexp(1.538, 11.8, 0.0065, 0.0520)
    _add_biexp(1.665, 13.4, 0.0095, 0.0480)
    return t, v, fs


def test_trial_22_individual_baseline_spike_on_rising_crest_zero_false_detections_and_misfits(qtbot):
    """Modeled on IN1 - Trial 22: zero -29 mV spike-poisoned baselines, zero double-counted crests, full fits."""
    t, v, fs = _make_trial_22_spiking_crest_and_delayed_epsps_trace()

    # GUI visibility check: AP Threshold (spike_threshold) hides when Ignore Spikes is enabled
    tab = MetadataDrivenAnalysisTab("optogenetic_sync", neo_adapter=MagicMock())
    qtbot.addWidget(tab)
    tab.show()
    ig_w = tab.param_generator.widgets["ignore_spikes"]
    ig_w.setChecked(True)
    tab._update_parameter_visibility()
    assert not tab.param_generator.widgets["spike_threshold"].isVisible()

    for baseline_mode in ("Individual (Pre-Pulse)", "Extrapolated Decay"):
        for det_type in ("Spikes", "Window Peak", "Events (Threshold)"):
            m = AnalysisRegistry.execute(
                "optogenetic_sync",
                v,
                t,
                fs,
                use_ttl=False,
                stim_start_s=0.09,
                stim_frequency_hz=10.0,
                n_pulses=20,
                response_window_ms=100.0,
                amplitude_window_ms=100.0,
                event_detection_type=det_type,
                event_direction="positive",
                event_threshold=2.5,
                response_polarity="max",
                baseline_mode=baseline_mode,
                baseline_window_ms=5.0,
                extend_to_baseline=True,
                ignore_spikes=True,
                spike_cutoff=-20.0,
            ).as_dict()["metrics"]

            pk_times = np.asarray(m["peak_times"], dtype=float)
            baselines = np.asarray(m["event_baselines"], dtype=float)
            amps = np.asarray(m["event_local_amplitudes"], dtype=float)

            # Exactly 6 genuine synaptic events (no false duplicate at 1.42 s post-spike crest, no noise ripples)
            assert len(pk_times) == 6, f"{baseline_mode}/{det_type} got {len(pk_times)} peaks: {pk_times}"

            # Zero spike-poisoned -29 mV baselines; every baseline sits cleanly below -48 mV
            assert float(np.max(baselines)) < -48.0, f"Spike-poisoned baseline in {baseline_mode}: {baselines}"
            assert np.all(amps > 5.5), f"Chopped EPSP amplitude in {baseline_mode}/{det_type}: {amps}"

            # Delayed event (~1.555 s) and early-rising event (~1.690 s) must be measured from their true takeoff feet
            idx_155 = int(np.argmin(np.abs(pk_times - 1.555)))
            idx_169 = int(np.argmin(np.abs(pk_times - 1.690)))
            assert baselines[idx_155] < -54.0 and amps[idx_155] > 9.0
            assert baselines[idx_169] < -56.5 and amps[idx_169] > 11.0
            # Event rising from 1.665 s across the 1.690 s manual grid line must NOT be chopped vertically at 1.690 s
            assert float(m["_event_fit_times"][idx_169][0]) < 1.678


def test_separate_spike_and_event_identities_tail_subtraction_vertical_cut_and_exports(qtbot, tmp_path):
    """Spikes and Synaptic Events keep separate visual/saved identities; both Tail-Subtracted and Sharp-Cut work."""
    from datetime import datetime, timezone

    from pynwb import NWBHDF5IO

    from synaptipy.core.data_model import Channel, Recording
    from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

    t, v, fs = _make_trial_22_spiking_crest_and_delayed_epsps_trace()

    res_tail = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.09,
        stim_frequency_hz=10.0,
        n_pulses=20,
        polarity="positive",
        response_window_ms=100.0,
        baseline_mode="Individual (Pre-Pulse)",
        ignore_spikes=True,
        spiked_event_mode="Spike Tail Subtracted (Fit to Baseline)",
        spike_cutoff=-20.0,
    ).as_dict()
    m_tail = res_tail["metrics"]

    res_cut = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.09,
        stim_frequency_hz=10.0,
        n_pulses=20,
        polarity="positive",
        response_window_ms=100.0,
        baseline_mode="Individual (Pre-Pulse)",
        ignore_spikes=True,
        spiked_event_mode="Sharp Vertical Cut",
        spike_cutoff=-20.0,
    ).as_dict()
    m_cut = res_cut["metrics"]

    # 1. Separate Spike identities in metrics
    assert m_tail["separated_spike_count"] == 2
    assert len(m_tail["separated_spike_times"]) == 2
    assert np.all(np.asarray(m_tail["separated_spike_peaks"]) > 0.0)
    assert np.all(np.asarray(m_tail["separated_spike_thresholds"]) < -35.0)
    assert "spike_tail_subtracted" in m_tail["event_types"]
    assert "sharp_vertical_cut" in m_cut["event_types"]

    # 2. Sharp Vertical Cut drops strictly to baseline inside [cut_start, shoulder_end] (smaller AUC than bridged fit)
    sp0_c0 = float(m_cut["separated_spike_cut_starts_s"][0])
    sp0_c1 = float(m_cut["separated_spike_shoulder_ends_s"][0])
    cut_ev_idx = m_cut["event_types"].index("sharp_vertical_cut")
    ft_cut = np.asarray(m_cut["_event_fit_times"][cut_ev_idx], dtype=float)
    fv_cut = np.asarray(m_cut["_event_fit_values"][cut_ev_idx], dtype=float)
    bv_cut = np.asarray(m_cut["_event_int_base"][cut_ev_idx], dtype=float)
    inside_sp = (ft_cut > sp0_c0 + 1e-4) & (ft_cut < sp0_c1 - 1e-4)
    assert np.any(inside_sp)
    assert np.allclose(fv_cut[inside_sp], bv_cut[inside_sp], atol=1e-6)
    assert float(m_cut["event_aucs"][cut_ev_idx]) < float(m_tail["event_aucs"][cut_ev_idx])

    # 3. GUI Canvas markers, Type column with separate Synaptic & Spike rows, and direct Save Separated button
    tab = MetadataDrivenAnalysisTab("stimulus_train_stp", NeoAdapter())
    qtbot.addWidget(tab)
    try:
        tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "mV"}
        tab._last_analysis_result = res_tail
        tab._display_analysis_results(res_tail)
        tab._plot_analysis_visualizations(res_tail)

        sp_markers = [
            it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "separated_spike_markers"
        ]
        ev_markers = [it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "scatter_markers"]
        assert len(sp_markers) == 1
        assert len(ev_markers) == 1
        sx_pts, _ = sp_markers[0].getData()
        ex_pts, _ = ev_markers[0].getData()
        assert len(sx_pts) == 2
        assert len(ex_pts) == 6

        headers = [
            tab.event_details_table.horizontalHeaderItem(c).text() for c in range(tab.event_details_table.columnCount())
        ]
        assert headers[:2] == ["#", "Type"]
        row_types = [tab.event_details_table.item(r, 1).text() for r in range(tab.event_details_table.rowCount())]
        assert row_types.count("Spike") == 2
        assert row_types.count("Synaptic (Tail-Sub)") == 2
        assert row_types.count("Synaptic Event") == 4
        assert not tab.save_separated_events_btn.isHidden()

        saved_status = tab.save_separated_events_to_path(tmp_path / "trial22_sep.csv")
        assert saved_status == {"events_or_spikes": True, "cleaned_trace": True}
    finally:
        tab.cleanup()
        tab.close()

    # 4. Verify separate _events.csv, _spikes.csv, and _cleaned_trace.csv files
    with open(tmp_path / "trial22_sep_events.csv", "r", encoding="utf-8") as fh:
        ev_rows = list(csv.DictReader(fh))
    with open(tmp_path / "trial22_sep_spikes.csv", "r", encoding="utf-8") as fh:
        sp_rows = list(csv.DictReader(fh))
    assert len(ev_rows) == 6
    assert len(sp_rows) == 2
    assert {r["Entity_Type"] for r in ev_rows} == {"subthreshold", "spike_tail_subtracted"}
    assert all(r["Entity_Type"] == "spike" and float(r["Peak_Value"]) > 0.0 for r in sp_rows)

    cleaned_mat = np.genfromtxt(tmp_path / "trial22_sep_cleaned_trace.csv", delimiter=",", names=True)
    assert cleaned_mat.shape[0] == len(t)
    sp_mask_col = cleaned_mat["Spike_Mask"] == 1
    assert np.any(sp_mask_col)
    assert float(np.max(cleaned_mat["Spike_Tail_Subtracted_Trace"])) < -20.0
    assert np.allclose(cleaned_mat["Sharp_Vertical_Cut_Trace"][sp_mask_col], cleaned_mat["Baseline_Trace"][sp_mask_col])

    # 5. Verify NWB ProcessingModule exports separate {chan}_{analysis} and {chan}_{analysis}_spikes DynamicTables
    ch = Channel(id="0", name="IN1", units="mV", sampling_rate=fs, data_trials=[v])
    ch.t_start = 0.0
    rec = Recording(source_file=Path("trial22.abf"))
    rec.channels = {"0": ch}
    batch_row = BatchAnalysisEngine._sanitise_result_for_export(
        {"file_name": "trial22.abf", "channel_name": "IN1", "analysis": "stimulus_train_stp", **dict(m_tail)}
    )
    nwb_path = tmp_path / "trial22_separated.nwb"
    NWBExporter().export(
        rec,
        nwb_path,
        {
            "session_description": "Trial 22 spike/event separation",
            "identifier": "trial22-sep",
            "species": "Mus musculus",
            "device_name": "Amplifier",
        },
        analysis_results=[batch_row],
        subject_id="sub-01",
        session_start_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
        device_description="MultiClamp 700B",
    )
    with NWBHDF5IO(str(nwb_path), "r") as io:
        nwb_in = io.read()
        pm = nwb_in.processing["analysis"]
        assert "IN1_stimulus_train_stp" in pm.data_interfaces
        assert "IN1_stimulus_train_stp_spikes" in pm.data_interfaces
        assert len(pm.data_interfaces["IN1_stimulus_train_stp"]) == 6
        assert len(pm.data_interfaces["IN1_stimulus_train_stp_spikes"]) == 2


def _make_trial_1_spiking_train_with_drift_and_post_spike_epsps(fs: float = 20000.0):
    """Synthesize IN1 - Trial 1 (0.10 s, 10 Hz, 20 pulses, -57.3 mV rest + slight late drift):
    - Pulses 0.10, 0.20, 0.30, 0.40 s: quiet baseline failures (-57.3 mV)
    - 0.483 s pre-Stim-5 spiked EPSP (Spike 1 at 0.493 s) + separate Stim-5 (0.500 s) subthreshold EPSP
      rising at 0.505 s to -44.2 mV at 0.520 s and decaying cleanly to -56.9 mV by 0.600 s
    - Stim-6 (0.600 s) compound spiked EPSP (Spike 2 at 0.613 s, immediate continuation crest at 0.625 s)
    - Stim-7 (0.700 s): failure
    - 0.870 s inflected subthreshold EPSP -> 0.903 s Spike 3 -> 0.950 s subthreshold EPSP ->
      0.975 s Spike 4 (+ tiny 1.0 mV wobble at 1.008 s) -> 1.050 s delayed subthreshold EPSP
    - Inflected S-shaped subthreshold EPSPs on +0.55 mV drift at 1.140, 1.225, 1.430, 1.678 s
    - Late spiked EPSPs at 1.480 s (Spike 5), 1.732 s (Spike 6), and 1.775 s (Spike 7).
    """
    rng = np.random.default_rng(1001)
    t = np.arange(int(2.0 * fs), dtype=float) / fs
    v_rest = -57.3
    drift = 0.55 * np.clip((t - 0.85) / 0.95, 0.0, 1.0)
    v = np.full_like(t, v_rest) + drift + rng.normal(0.0, 0.04, size=len(t))

    def _add_inflected_epsp(onset_s: float, peak_s: float, amp_mv: float, tau_d_s: float) -> None:
        rise_dur = max(1e-4, peak_s - onset_s)
        m_r = (t >= onset_s) & (t < peak_s)
        if np.any(m_r):
            s = (t[m_r] - onset_s) / rise_dur
            v[m_r] += amp_mv * ((1.0 - (1.0 - s) ** 2.1) ** 2.6)
        m_d = t >= peak_s
        if np.any(m_d):
            dt = t[m_d] - peak_s
            tc = min(0.16 * tau_d_s, 0.0018)
            v[m_d] += amp_mv * (tau_d_s * np.exp(-dt / tau_d_s) - tc * np.exp(-dt / tc)) / max(1e-6, tau_d_s - tc)

    def _add_ap_with_skirt(sp_t: float, peak_add_mv: float = 61.0) -> None:
        dt = t - sp_t
        pre_m = (dt >= -0.0008) & (dt < 0.0)
        if np.any(pre_m):
            v[pre_m] += 3.2 * ((dt[pre_m] + 0.0008) / 0.0008) ** 2.4
        ap_m = (dt >= 0.0) & (dt < 0.0024)
        if np.any(ap_m):
            v[ap_m] += 3.2 + (peak_add_mv - 3.2) * np.sin(np.pi * (dt[ap_m] / 0.0024)) ** 1.35
        post_m = (dt >= 0.0024) & (dt < 0.0033)
        if np.any(post_m):
            v[post_m] += 2.6 * (1.0 - (dt[post_m] - 0.0024) / 0.0009) ** 2.0

    # 1. Pre-Stim-5 spiked EPSP (0.483 s -> Spike 1 at 0.4925 s) + separate Stim-5 subthreshold EPSP (0.505 -> 0.520 s)
    _add_inflected_epsp(0.483, 0.493, 9.2, 0.022)
    _add_ap_with_skirt(0.4920)
    _add_inflected_epsp(0.505, 0.520, 8.8, 0.022)

    # 2. Stim-6 compound spiked EPSP (0.604 s -> Spike 2 at 0.612 s -> immediate continuation crest at 0.625 s)
    _add_inflected_epsp(0.604, 0.625, 13.0, 0.024)
    _add_ap_with_skirt(0.6120, peak_add_mv=59.0)

    # 3. 0.870 s subthreshold -> 0.903 s Spike 3 -> 0.950 s subthreshold -> 0.975 s Spike 4 (+ wobble) -> 1.050 s
    _add_inflected_epsp(0.859, 0.870, 12.0, 0.024)
    _add_inflected_epsp(0.896, 0.903, 12.2, 0.025)
    _add_ap_with_skirt(0.9020)
    _add_inflected_epsp(0.938, 0.950, 10.6, 0.024)
    _add_inflected_epsp(0.968, 0.976, 11.2, 0.032)
    _add_ap_with_skirt(0.9745)
    # Tiny +0.9 mV post-spike repolarization wobble at 1.008 s that must NOT be falsely detected
    wob_m = (t >= 1.003) & (t <= 1.015)
    v[wob_m] += 0.85 * np.sin(np.pi * (t[wob_m] - 1.003) / 0.012) ** 2
    _add_inflected_epsp(1.036, 1.050, 10.8, 0.023)

    # 4. S-shaped inflected subthreshold EPSPs on drifted baseline + late spiked EPSPs
    _add_inflected_epsp(1.129, 1.140, 13.6, 0.025)
    _add_inflected_epsp(1.214, 1.225, 14.8, 0.026)
    _add_inflected_epsp(1.419, 1.430, 13.6, 0.025)
    _add_inflected_epsp(1.472, 1.481, 10.4, 0.024)
    _add_ap_with_skirt(1.4795)
    _add_inflected_epsp(1.667, 1.678, 14.5, 0.025)
    _add_inflected_epsp(1.724, 1.733, 9.8, 0.024)
    _add_ap_with_skirt(1.7315)
    _add_inflected_epsp(1.766, 1.776, 11.4, 0.025)
    _add_ap_with_skirt(1.7745)

    return t, v, fs, v_rest


def test_trial_1_evoked_10hz_all_spiked_modes_curve_shapes_baselines_and_peaks(qtbot):
    """Modeled directly on IN1 - Trial 1 across all Spiked Responses modes:
    - Resting baseline stays at -57.3 mV even in 'Exclude Spiked Windows' when pulses 0.1-0.4 s are quiet.
    - Both 0.493 s (spiked) and 0.520 s (Stim-5 subthreshold) AND 0.950 s (subthreshold) are detected;
      0.520 s decays cleanly to trace by 0.600 s without any bloated 95 ms whale hump.
    - Zero left-bulging pre-takeoff convex domes on drifted S-shaped EPSPs (0.87, 1.14, 1.23, 1.43, 1.68 s).
    - Zero false peak on the 1.008 s post-spike wobble.
    - Zero -38 mV AP stumps in 'Sharp Vertical Cut'.
    - Synchronized extrapolated decay: Event k's fitted decay matches Event k+1's green baseline curve
      identically (zero overlapping double-counted AUC wedges).
    - Clean 3-option 'Spiked Responses' UI dropdown + semi-transparent black scatter default (#000000, 65%).
    """
    t, v, fs, v_rest = _make_trial_1_spiking_train_with_drift_and_post_spike_epsps()

    # 0. Verify 3 clean UI choices (no duplicate 'Reconstruct Expected PSP') & black translucent scatter default
    tab = MetadataDrivenAnalysisTab("optogenetic_sync", neo_adapter=MagicMock())
    qtbot.addWidget(tab)
    sp_combo = tab.param_generator.widgets["spiked_event_mode"]
    ui_choices = [sp_combo.itemText(i) for i in range(sp_combo.count())]
    assert ui_choices == [
        "Spike Tail Subtracted (Fit to Baseline)",
        "Sharp Vertical Cut",
        "Exclude Spiked Windows (Subthreshold Only)",
    ]

    mgr = get_plot_customization_manager()
    mgr.reset_to_defaults()
    assert mgr.defaults["scatter_points"]["color"] == "#000000"
    assert mgr.defaults["scatter_points"]["opacity"] == 65
    _, sc_brush = get_scatter_pen_and_brush()
    assert (sc_brush.color().red(), sc_brush.color().green(), sc_brush.color().blue()) == (0, 0, 0)
    assert 130 <= sc_brush.color().alpha() <= 195

    common_kw = dict(
        use_ttl=False,
        stim_start_s=0.10,
        stim_frequency_hz=10.0,
        n_pulses=20,
        response_window_ms=50.0,
        amplitude_window_ms=100.0,
        event_detection_type="Spikes",
        response_polarity="max",
        baseline_mode="Extrapolated Decay",
        baseline_window_ms=5.0,
        extend_to_baseline=True,
        ignore_spikes=True,
        spike_cutoff=-20.0,
        spike_pad_mode="Auto (Derivative Knee)",
    )

    # 1. Exclude Spiked Windows (Subthreshold Only): resting baseline MUST stay at -57.3 mV (never -49.3 mV!)
    m_excl = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        **common_kw,
    ).as_dict()["metrics"]
    assert m_excl["resting_baseline"] == pytest.approx(v_rest, abs=0.4)
    excl_times = np.asarray(m_excl["peak_times"], dtype=float)
    expected_sub_peaks = (0.520, 0.870, 0.950, 1.050, 1.140, 1.225, 1.430, 1.678)
    assert len(excl_times) == len(expected_sub_peaks), f"Unexpected subthreshold peaks: {excl_times}"
    for exp_t in expected_sub_peaks:
        assert np.any(np.abs(excl_times - exp_t) < 0.004), f"Missing subthreshold peak {exp_t}s in {excl_times}"
    # No false peak on 1.008 s wobble or 0.625 s spiked continuation crest
    assert not np.any(np.abs(excl_times - 1.008) < 0.012)
    assert not np.any(np.abs(excl_times - 0.625) < 0.012)
    assert np.all(np.asarray(m_excl["event_local_amplitudes"], dtype=float) > 7.0)

    # 2. Spike Tail Subtracted (Fit to Baseline) & backend alias parity
    m_tail = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        spiked_event_mode="Spike Tail Subtracted (Fit to Baseline)",
        **common_kw,
    ).as_dict()["metrics"]
    m_alias = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        spiked_event_mode="Reconstruct Expected PSP (Fit to Baseline)",
        **common_kw,
    ).as_dict()["metrics"]
    assert m_tail["peak_times"] == pytest.approx(m_alias["peak_times"], abs=1e-9)
    assert m_tail["event_aucs"] == pytest.approx(m_alias["event_aucs"], rel=1e-9)

    tail_times = np.asarray(m_tail["peak_times"], dtype=float)
    # All 8 subthreshold EPSPs + all 7 spiked EPSPs = 15 distinct synaptic events!
    assert len(tail_times) == 15, f"Expected 15 events (8 sub + 7 spiked), got {len(tail_times)}: {tail_times}"
    assert np.any(np.abs(tail_times - 0.493) < 0.005), "Missing 0.493 s pre-Stim-5 spiked EPSP"
    assert np.any(np.abs(tail_times - 0.520) < 0.004), "Missing 0.520 s Stim-5 subthreshold EPSP"
    assert np.any(np.abs(tail_times - 0.950) < 0.004), "Missing 0.950 s inter-spike subthreshold EPSP"

    # 0.520 s EPSP must decay cleanly to trace by 0.595 s (tau_decay < 35 ms; zero 95 ms whale hump!)
    idx_052 = int(np.argmin(np.abs(tail_times - 0.520)))
    assert float(m_tail["event_tau_decay_ms"][idx_052]) < 35.0
    ft_052 = np.asarray(m_tail["_event_fit_times"][idx_052], dtype=float)
    fv_052 = np.asarray(m_tail["_event_fit_values"][idx_052], dtype=float)
    val_at_0595 = float(np.interp(0.595, ft_052, fv_052))
    raw_at_0595 = float(v[int(0.595 * fs)])
    assert abs(val_at_0595 - raw_at_0595) < 1.0

    # Zero left-bulging pre-takeoff domes on drifted S-shaped subthreshold EPSPs
    for sub_on, sub_pk in ((0.859, 0.870), (1.129, 1.140), (1.214, 1.225), (1.419, 1.430), (1.667, 1.678)):
        idx_sub = int(np.argmin(np.abs(tail_times - sub_pk)))
        ft_s = np.asarray(m_tail["_event_fit_times"][idx_sub], dtype=float)
        fv_s = np.asarray(m_tail["_event_fit_values"][idx_sub], dtype=float)
        # Fit onset must not crawl > 6 ms before true takeoff
        assert float(ft_s[0]) >= sub_on - 0.006, f"Early dome onset {ft_s[0]:.4f}s before {sub_on}s"
        # At midpoint of rise, fitted curve must hug the S-shaped trace within < 1.5 mV (no +6 mV convex bulge)
        t_mid = 0.5 * (sub_on + sub_pk)
        fit_mid = float(np.interp(t_mid, ft_s, fv_s))
        raw_mid = float(v[int(round(t_mid * fs))])
        assert abs(fit_mid - raw_mid) < 1.5

    # Curve-synchronized extrapolated baseline: Event k's post-peak decay == Event k+1's baseline (zero AUC overlap!)
    for k in range(len(tail_times) - 1):
        tx_k = np.asarray(m_tail["_event_int_x"][k], dtype=float)
        ty_k = np.asarray(m_tail["_event_int_y"][k], dtype=float)
        tx_nxt = np.asarray(m_tail["_event_int_x"][k + 1], dtype=float)
        tb_nxt = np.asarray(m_tail["_event_int_base"][k + 1], dtype=float)
        t_lo = max(float(tail_times[k]) + 0.001, float(tx_nxt[0]))
        t_hi = min(float(tx_k[-1]), float(tail_times[k + 1]))
        if t_hi > t_lo + 0.001:
            probe_t = np.linspace(t_lo, t_hi, 8)
            y_prior = np.interp(probe_t, tx_k, ty_k)
            b_next = np.interp(probe_t, tx_nxt, tb_nxt)
            assert np.allclose(y_prior, b_next, atol=1e-4), (
                f"Mismatched decay vs next baseline between events {k} ({tail_times[k]:.3f}s) and "
                f"{k + 1} ({tail_times[k + 1]:.3f}s): max diff {np.max(np.abs(y_prior - b_next))}"
            )

    # 3. Sharp Vertical Cut: zero bridged area inside spike cuts AND zero -38 mV AP stumps!
    m_cut = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        spiked_event_mode="Sharp Vertical Cut",
        **common_kw,
    ).as_dict()["metrics"]
    cut_times = np.asarray(m_cut["peak_times"], dtype=float)
    cut_peaks = np.asarray(m_cut["event_peaks"], dtype=float)
    assert len(cut_times) == 15
    for k_c, ev_t in enumerate(m_cut["event_types"]):
        if ev_t == "sharp_vertical_cut":
            assert (
                float(cut_peaks[k_c]) < -40.5
            ), f"Un-excised AP stump peak {cut_peaks[k_c]:.2f} mV at {cut_times[k_c]:.3f}s"

    # 4. Cross-tab parity on Trial 1: Stimulus Train (STP), Event (Amplitude), and Synaptic Charge plugin
    m_stp = AnalysisRegistry.execute(
        "stimulus_train_stp",
        v,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.10,
        stim_frequency_hz=10.0,
        n_pulses=20,
        polarity="positive",
        response_window_ms=100.0,
        baseline_mode="Extrapolated Decay",
        extend_to_baseline=True,
        ignore_spikes=True,
        spiked_event_mode="Spike Tail Subtracted (Fit to Baseline)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert len(m_stp["event_times"]) == 15
    assert m_stp["resting_baseline"] == pytest.approx(v_rest, abs=0.4)

    m_ev_amp = AnalysisRegistry.execute(
        "event_detection_threshold",
        v,
        t,
        fs,
        direction="positive",
        threshold=3.5,
        stim_timing_mode="Manual (Onset + Frequency)",
        stim_start_s=0.10,
        stim_frequency_hz=10.0,
        n_pulses=20,
        baseline_mode="Extrapolated Decay",
        extend_to_baseline=True,
        ignore_spikes=True,
        spiked_event_mode="Spike Tail Subtracted (Fit to Baseline)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert m_ev_amp["event_count"] == 15
    assert m_ev_amp["resting_baseline"] == pytest.approx(v_rest, abs=0.4)


def _make_trial_2_pre_stim_spont_spike_and_burst_events(fs: float = 20000.0):
    """Synthesize IN1 - Trial 2 / Trial 1 screenshot trace:
    - Quiet -59.9 mV recording start (0.000-0.060 s), then a spontaneous spike at 0.068 s whose
      repolarization tail sits around -53.9 mV during [0.090, 0.100 s] just before Stim 1 (0.1000 s).
    - Stim 1 (0.100 s) fires a spike at 0.105 s followed by a post-spike EPSP peaking at 0.135 s.
    - Isolated spiked responses at 0.298 s, 0.525 s, 0.830 s, 1.310 s, 1.560 s, 1.970 s.
    - Clean rounded-crest subthreshold EPSPs at 1.248 s, 1.482 s, and 1.690 s.
    - Post-spike burst EPSP at 1.425 s (+2.7 mV rise from post-spike valley after 1.390 s spike).
    - Pre-spike EPSP at 1.792 s (+9.5 mV rise, shallow 0.9 mV notch before 1.810 s spike) followed
      by a post-spike EPSP at 1.832 s (+2.5 mV rise after 1.810 s spike).
    """
    rng = np.random.default_rng(2026)
    t = np.arange(int(2.0 * fs), dtype=float) / fs
    v_rest = -59.9
    v = np.full_like(t, v_rest) + rng.normal(0.0, 0.035, size=len(t))

    def _add_rounded_epsp(onset_s: float, peak_s: float, amp_mv: float, tau_d_s: float) -> None:
        rise_dur = max(1e-4, peak_s - onset_s)
        m_r = (t >= onset_s) & (t < peak_s)
        if np.any(m_r):
            s = (t[m_r] - onset_s) / rise_dur
            v[m_r] += amp_mv * ((1.0 - (1.0 - s) ** 2.0) ** 2.4)
        m_d = t >= peak_s
        if np.any(m_d):
            dt = t[m_d] - peak_s
            tc = min(0.22 * tau_d_s, 0.0028)
            v[m_d] += amp_mv * (tau_d_s * np.exp(-dt / tau_d_s) - tc * np.exp(-dt / tc)) / max(1e-6, tau_d_s - tc)

    def _add_spike_with_adp(sp_t: float, adp_mv: float = 14.5, tau_adp_s: float = 0.032) -> None:
        dt = t - sp_t
        pre_m = (dt >= -0.0012) & (dt < 0.0)
        if np.any(pre_m):
            v[pre_m] += adp_mv * ((dt[pre_m] + 0.0012) / 0.0012) ** 2.0
        ap_m = (dt >= 0.0) & (dt < 0.0022)
        if np.any(ap_m):
            v[ap_m] += adp_mv + (68.0 - adp_mv) * np.sin(np.pi * (dt[ap_m] / 0.0022)) ** 1.3
        tail_m = dt >= 0.0022
        if np.any(tail_m):
            v[tail_m] += adp_mv * np.exp(-(dt[tail_m] - 0.0022) / tau_adp_s)

    # Pre-Stim-1 spontaneous spike at 0.068 s (leaves [0.090, 0.100 s] depolarized near -54 mV!)
    _add_spike_with_adp(0.0680, adp_mv=14.8, tau_adp_s=0.034)
    # Stim 1 spike at 0.105 s + post-spike EPSP at 0.135 s
    _add_spike_with_adp(0.1045, adp_mv=13.5, tau_adp_s=0.030)
    _add_rounded_epsp(0.122, 0.135, 5.2, 0.026)

    # Isolated spikes across early/mid train
    for sp_iso in (0.298, 0.525, 0.830, 1.310, 1.560, 1.970):
        _add_spike_with_adp(sp_iso, adp_mv=14.5, tau_adp_s=0.033)

    # Clean subthreshold rounded-crest EPSPs
    _add_rounded_epsp(1.236, 1.248, 14.8, 0.025)
    _add_rounded_epsp(1.470, 1.482, 14.2, 0.027)
    _add_rounded_epsp(1.678, 1.690, 14.9, 0.026)

    # 1.390 s spike followed by post-spike valley + 1.425 s subthreshold EPSP (+3.4 mV rise)
    _add_spike_with_adp(1.3895, adp_mv=14.5, tau_adp_s=0.030)
    _add_rounded_epsp(1.412, 1.425, 4.4, 0.022)

    # 1.792 s pre-spike EPSP (truncated on the right by 1.810 s spike!) + 1.832 s post-spike EPSP
    _add_rounded_epsp(1.781, 1.793, 9.8, 0.026)
    _add_spike_with_adp(1.8090, adp_mv=11.0, tau_adp_s=0.028)
    _add_rounded_epsp(1.820, 1.832, 4.2, 0.024)

    return t, v, fs, v_rest


def test_pre_stim_spontaneous_spike_baseline_window_peak_cap_and_purple_spike_falloff(qtbot):
    """Regression test for IN1 - Trial 2 & Trial 1 feedback:
    1. Resting baseline anchors at -59.9 mV (quiet recording start) in BOTH Per-Trial and Extrapolated
       Decay despite a 0.068 s spontaneous spike before First Stim Onset = 0.100 s, and overlays the
       green baseline calculation window + sampled trace segment on the plot.
    2. Events (Threshold = 2.0 mV) recovers both pre-spike (1.793 s) and post-spike (0.135, 1.425, 1.832 s)
       subthreshold EPSPs alongside clean subthreshold EPSPs (1.248, 1.482, 1.690 s).
    3. Fitted peak amplitude NEVER exceeds 1.001 * actual_peak (+0.1% ceiling) across all modes, and
       rounded-crest decay fits hug the trace down to -59.9 mV.
    4. Masked spikes render smooth purple exponential fall-off curves & fitted purple AUCs (never 2 ms
       vertical cliffs), while Sharp Vertical Cut ignores everything left of the cut and lets post-cut
       orange event AUCs override the full rise-and-fall area down to baseline.
    """
    t, v, fs, v_rest = _make_trial_2_pre_stim_spont_spike_and_burst_events()
    # Confirm [0.090, 0.100 s] IS depolarized near -54 mV from the 0.068 s spontaneous spike
    pre_stim_depol = float(np.mean(v[(t >= 0.090) & (t < 0.100)]))
    assert pre_stim_depol > v_rest + 4.5

    common_ev = dict(
        use_ttl=False,
        stim_start_s=0.1000,
        stim_frequency_hz=10.0,
        n_pulses=20,
        response_window_ms=50.0,
        amplitude_window_ms=100.0,
        event_detection_type="Events (Threshold)",
        event_threshold=2.0,
        event_direction="positive",
        event_refractory_s=0.0002,
        baseline_window_ms=-10.0,
        extend_to_baseline=True,
        ignore_spikes=True,
        spike_cutoff=-20.0,
        spike_pad_mode="Auto (Derivative Knee)",
    )

    # 1. Extrapolated Decay + Exclude Spiked Windows (Trial 2 screenshot settings)
    res_extrap = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        baseline_mode="Extrapolated Decay",
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        **common_ev,
    ).as_dict()
    m_ex = res_extrap["metrics"]
    assert m_ex["resting_baseline"] == pytest.approx(v_rest, abs=0.35)
    calc_wins = m_ex["_baseline_calc_windows"]
    assert calc_wins is not None and len(calc_wins) == 1
    assert 0.0 <= float(calc_wins[0][0]) < float(calc_wins[0][1]) <= 0.065

    # Per-Trial (Recording Start) (Trial 1 screenshot settings) must also anchor at -59.9 mV
    m_pt = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        baseline_mode="Per-Trial (Recording Start)",
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        **common_ev,
    ).as_dict()["metrics"]
    assert m_pt["resting_baseline"] == pytest.approx(v_rest, abs=0.35)

    # 2. All pre-spike and post-spike subthreshold EPSPs must be detected (zero duplicate twin peaks!)
    pk_times = np.asarray(m_ex["peak_times"], dtype=float)
    assert len(pk_times) == 7, f"Expected 7 distinct subthreshold EPSPs, got {len(pk_times)}: {pk_times}"
    for exp_pk in (0.135, 1.248, 1.425, 1.482, 1.690, 1.793, 1.832):
        assert np.any(np.abs(pk_times - exp_pk) < 0.006), f"Missed pre/post-spike event {exp_pk}s in {pk_times}"

    # 3. Strict <= 1.001 * actual_peak (+0.1%) peak cap + clean rounded-crest exponential fit to -59.9 mV
    loc_amps = np.asarray(m_ex["event_local_amplitudes"], dtype=float)
    fit_amps = np.asarray(m_ex["event_fitted_amplitudes"], dtype=float)
    assert np.all(fit_amps <= 1.001 * loc_amps + 1e-6), f"Fitted peak exceeded +0.1% cap: {fit_amps / loc_amps}"
    for k_ev, (ft_k, fv_k, fb_k) in enumerate(
        zip(m_ex["_event_fit_times"], m_ex["_event_fit_values"], m_ex["_event_int_base"])
    ):
        curve_exc = np.asarray(fv_k, dtype=float) - np.asarray(fb_k, dtype=float)
        assert float(np.max(curve_exc)) <= 1.001 * float(loc_amps[k_ev]) + 1e-5

    idx_1248 = int(np.argmin(np.abs(pk_times - 1.248)))
    ft_clean = np.asarray(m_ex["_event_fit_times"][idx_1248], dtype=float)
    fv_clean = np.asarray(m_ex["_event_fit_values"][idx_1248], dtype=float)
    m_obs_dec = (ft_clean >= 1.248) & (ft_clean <= 1.300)
    raw_dec = np.interp(ft_clean[m_obs_dec], t, v)
    assert float(np.sqrt(np.mean((fv_clean[m_obs_dec] - raw_dec) ** 2))) < 0.30
    assert float(fv_clean[-1]) == pytest.approx(v_rest, abs=0.45)

    # 4. Purple spike + fitted exponential fall-off curves & purple AUCs (never 2 ms sharp cliffs!)
    sp_xs = m_ex["_blanked_spike_x"]
    sp_ys = m_ex["_blanked_spike_y"]
    sp_aucs = np.asarray(m_ex["separated_spike_aucs"], dtype=float)
    assert sp_xs is not None and len(sp_xs) >= 8
    assert np.all(sp_aucs > 180.0)
    # Check an isolated spike (e.g. 0.298 s): purple curve spans > 60 ms smooth exponential decay to rest
    iso_sp_idx = next(i for i, sx in enumerate(sp_xs) if abs(float(sx[0]) - 0.297) < 0.010)
    sx_iso = np.asarray(sp_xs[iso_sp_idx], dtype=float)
    sy_iso = np.asarray(sp_ys[iso_sp_idx], dtype=float)
    assert float(sx_iso[-1] - sx_iso[0]) > 0.060
    assert float(sy_iso[-1]) == pytest.approx(v_rest, abs=0.6)

    # Post-spike orange event (1.425 s) sits on top of the 1.390 s purple spike's exponential fall-off
    idx_1425_ex = int(np.argmin(np.abs(pk_times - 1.425)))
    base_1425_ex = np.asarray(m_ex["_event_int_base"][idx_1425_ex], dtype=float)
    assert float(base_1425_ex[0]) > v_rest + 2.5

    # 5. Sharp Vertical Cut: left of cut ignored, purple truncated at cut, orange overrides full area to floor
    m_cut = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        baseline_mode="Extrapolated Decay",
        spiked_event_mode="Sharp Vertical Cut",
        **common_ev,
    ).as_dict()["metrics"]
    cut_loc = np.asarray(m_cut["event_local_amplitudes"], dtype=float)
    cut_fit = np.asarray(m_cut["event_fitted_amplitudes"], dtype=float)
    assert np.all(cut_fit <= 1.001 * cut_loc + 1e-6)
    for k_c, ev_kind in enumerate(m_cut["event_types"]):
        if ev_kind == "sharp_vertical_cut":
            ft_c = np.asarray(m_cut["_event_fit_times"][k_c], dtype=float)
            fv_c = np.asarray(m_cut["_event_fit_values"][k_c], dtype=float)
            bv_c = np.asarray(m_cut["_event_int_base"][k_c], dtype=float)
            on_c = float(m_cut["event_onset_times_s"][k_c])
            left_of_cut = ft_c < on_c - 1e-5
            assert np.any(left_of_cut)
            assert np.allclose(fv_c[left_of_cut], bv_c[left_of_cut], atol=1e-6)

    # In Sharp Vertical Cut, 1.425 s post-spike orange event overrides full rise-and-fall area down to floor
    cut_pks = np.asarray(m_cut["peak_times"], dtype=float)
    idx_1425_cut = int(np.argmin(np.abs(cut_pks - 1.425)))
    assert float(m_cut["event_aucs"][idx_1425_cut]) > float(m_ex["event_aucs"][idx_1425_ex]) * 1.15

    # 6. GUI canvas renders green baseline calculation window + sampled trace + purple spike fall-off fills
    tab = MetadataDrivenAnalysisTab("optogenetic_sync", NeoAdapter())
    qtbot.addWidget(tab)
    try:
        tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "mV"}
        tab._last_analysis_result = res_extrap
        tab._plot_analysis_visualizations(res_extrap)
        roles = [getattr(it, "_synaptipy_role", None) for it in tab._dynamic_plot_items]
        assert "baseline_window_region" in roles
        assert "baseline_calc_trace" in roles
        assert "blanked_spike_fill" in roles
        assert "blanked_spike_outline" in roles
    finally:
        tab.cleanup()
        tab.close()


def _make_trial_2_sequential_peeling_inflected_and_burst_trace(fs: float = 20000.0):
    """Synthesize IN1 - Trial 2 screenshot trace with bare vs compound spikes, inflected shoulders, and bursts:
    - Bare spontaneous spike 1 at 0.068 s (9.5 mV ADP, tau = 27 ms) + bare spike 2 at 0.105 s discharging to rest.
    - Pure bare spikes at 0.298 s, 0.525 s, 0.618 s, 1.310 s (zero post-spike EPSPs).
    - 0.830 s spike + inflected post-spike EPSP peaking at 0.848 s (monotonically falling in raw V(t),
      clear +6.2 mV concave-downward dome on V(t) - B_spike(t)).
    - Clean subthreshold EPSPs at 1.248 s and 1.690 s.
    - 1.390 s spike -> immediate post-spike peak 1.404 s (trough_rel == 0) -> 1.425 s burst EPSP -> 1.482 s EPSP.
    - 1.808 s spike -> immediate post-spike peak 1.816 s (trough_rel == 0) -> 1.833 s burst EPSP.
    - 1.968 s end-of-sweep spike -> 1.981 s post-spike EPSP near 2.000 s recording boundary.
    """
    rng = np.random.default_rng(7722)
    t = np.arange(int(2.0 * fs), dtype=float) / fs
    v_rest = -59.9
    v = np.full_like(t, v_rest) + rng.normal(0.0, 0.03, size=len(t))

    def _add_rounded_epsp(onset_s: float, peak_s: float, amp_mv: float, tau_d_s: float) -> None:
        rise_dur = max(1e-4, peak_s - onset_s)
        m_r = (t >= onset_s) & (t < peak_s)
        if np.any(m_r):
            s = (t[m_r] - onset_s) / rise_dur
            v[m_r] += amp_mv * ((1.0 - (1.0 - s) ** 2.0) ** 2.3)
        m_d = t >= peak_s
        if np.any(m_d):
            dt = t[m_d] - peak_s
            tc = min(0.20 * tau_d_s, 0.0024)
            v[m_d] += amp_mv * (tau_d_s * np.exp(-dt / tau_d_s) - tc * np.exp(-dt / tc)) / max(1e-6, tau_d_s - tc)

    def _add_bare_spike(sp_t: float, adp_mv: float = 9.8, tau_adp_s: float = 0.027, reset_prior: bool = False) -> None:
        if reset_prior:
            # Realistic K+ repolarization conductance reset so Spike 2 decays from adp_mv to v_rest cleanly
            m_after = t >= sp_t
            v[m_after] = v_rest + (v[m_after] - v_rest) * np.exp(-(t[m_after] - sp_t) / 0.006)
        dt = t - sp_t
        pre_m = (dt >= -0.0010) & (dt < 0.0)
        if np.any(pre_m):
            v[pre_m] += adp_mv * ((dt[pre_m] + 0.0010) / 0.0010) ** 2.0
        ap_m = (dt >= 0.0) & (dt < 0.0022)
        if np.any(ap_m):
            v[ap_m] += adp_mv + (69.0 - adp_mv) * np.sin(np.pi * (dt[ap_m] / 0.0022)) ** 1.3
        tail_m = dt >= 0.0022
        if np.any(tail_m):
            v[tail_m] += adp_mv * np.exp(-(dt[tail_m] - 0.0022) / tau_adp_s)

    # Spike 1 (0.068 s) & Spike 2 (0.105 s) with realistic K+ reset
    _add_bare_spike(0.0680, adp_mv=9.6, tau_adp_s=0.027)
    _add_bare_spike(0.1045, adp_mv=10.2, tau_adp_s=0.026, reset_prior=True)

    # Pure bare spikes (must yield ZERO false post-spike events)
    for sp_pure in (0.298, 0.525, 0.618, 1.310):
        _add_bare_spike(sp_pure, adp_mv=10.0, tau_adp_s=0.027)

    # 0.830 s spike + inflected post-spike EPSP (0.833 -> 0.848 s, +5.8 mV dome on falling spike tail)
    _add_bare_spike(0.8295, adp_mv=13.5, tau_adp_s=0.027)
    _add_rounded_epsp(0.833, 0.848, 5.8, 0.023)

    # Clean subthreshold EPSPs
    _add_rounded_epsp(1.236, 1.248, 14.5, 0.025)
    _add_rounded_epsp(1.678, 1.690, 14.6, 0.025)

    # 1.390 s compound spike -> immediate 1.404 s peak -> 1.425 s burst EPSP -> 1.482 s EPSP
    _add_rounded_epsp(1.383, 1.404, 8.2, 0.022)
    _add_bare_spike(1.3895, adp_mv=9.8, tau_adp_s=0.026)
    _add_rounded_epsp(1.413, 1.425, 6.4, 0.023)
    _add_rounded_epsp(1.470, 1.482, 9.6, 0.025)

    # 1.808 s compound spike -> immediate 1.816 s peak -> 1.833 s burst EPSP
    _add_rounded_epsp(1.802, 1.816, 7.8, 0.021)
    _add_bare_spike(1.8075, adp_mv=9.8, tau_adp_s=0.026)
    _add_rounded_epsp(1.822, 1.833, 6.2, 0.023)

    # 1.968 s end-of-sweep spike -> 1.981 s post-spike EPSP near 2.000 s boundary
    _add_bare_spike(1.9675, adp_mv=10.0, tau_adp_s=0.026)
    _add_rounded_epsp(1.971, 1.981, 6.4, 0.022)

    return t, v, fs, v_rest


def test_sequential_peeling_recovers_inflected_and_immediate_post_spike_events_and_dual_peaks(qtbot):
    """Field-standard sequential baseline subtraction (peeling) regression test:
    1. Recovers inflected post-spike shoulder EPSPs (0.848 s, monotonic in raw V(t)), immediate
       trough_rel==0 post-spike peaks (1.404 s, 1.816 s), multi-peak post-spike bursts (1.425 s,
       1.482 s, 1.833 s), and end-of-sweep post-spike peaks (1.981 s) EVEN at Event Threshold = 5.0 mV,
       with zero false positives on pure spikes (0.068, 0.105, 0.298, 0.525, 0.618, 1.310 s).
    2. Sequentially re-localizes peaks on V_raw(t) - B_k(t) and reports both Summated Peak ('where it
       is now') and Peeled Peak at Rest ('where it would have been') in metrics and GUI table.
    3. Regularizes interrupted decay tails (1.425 s never flares out to 1.65 s above the raw trace)
       and keeps Spike 2 (0.105 s) hugging the raw trace in both Exclude Spiked Windows and Spike Tail
       Subtracted modes.
    """
    t, v, fs, v_rest = _make_trial_2_sequential_peeling_inflected_and_burst_trace()
    # Verify 0.835-0.855 s truly is an inflection shoulder (no raw upward rise >= 1.5 mV, purely concave dome)
    seg_084 = v[(t >= 0.833) & (t <= 0.855)]
    assert float(np.max(seg_084) - seg_084[0]) < 0.8

    common_kw = dict(
        use_ttl=False,
        stim_start_s=0.1000,
        stim_frequency_hz=10.0,
        n_pulses=20,
        response_window_ms=20.0,
        amplitude_window_ms=100.0,
        event_detection_type="Events (Threshold)",
        event_threshold=5.0,
        event_direction="positive",
        event_refractory_s=0.0020,
        baseline_mode="Extrapolated Decay",
        baseline_window_ms=5.0,
        extend_to_baseline=True,
        ignore_spikes=True,
        spike_cutoff=-20.0,
        spike_pad_mode="Auto (Derivative Knee)",
    )

    res_ex = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        **common_kw,
    ).as_dict()
    m_ex = res_ex["metrics"]
    pks = np.asarray(m_ex["peak_times"], dtype=float)

    # All 9 genuine subthreshold/post-spike events must be recovered even at threshold = 5.0 mV!
    for exp_t in (0.848, 1.248, 1.404, 1.425, 1.482, 1.690, 1.816, 1.833, 1.981):
        assert np.any(np.abs(pks - exp_t) < 0.007), f"Missed sequentially-peeled event {exp_t}s in {pks}"
    # Zero false detections on pure bare spikes
    for pure_sp in (0.105, 0.298, 0.525, 0.618, 1.310):
        assert not np.any((pks > pure_sp + 0.002) & (pks < pure_sp + 0.065)), f"False peak after pure spike {pure_sp}s"

    # Dual peak reporting: Summated Peak ('where it is now') vs Peeled Peak at Rest ('where it would have been')
    raw_sum_pks = np.asarray(m_ex["event_raw_summated_peaks"], dtype=float)
    peeled_rest_pks = np.asarray(m_ex["event_peeled_rest_peaks"], dtype=float)
    assert len(raw_sum_pks) == len(pks) and len(peeled_rest_pks) == len(pks)
    idx_0848 = int(np.argmin(np.abs(pks - 0.848)))
    # On a depolarized falling spike tail, summated membrane voltage is higher than resting-projected peeled peak
    assert float(raw_sum_pks[idx_0848]) > float(peeled_rest_pks[idx_0848]) + 3.0

    # Interrupted 1.425 s decay must NOT flare out above the raw trace at 1.62-1.67 s
    idx_1425 = int(np.argmin(np.abs(pks - 1.425)))
    ft_1425 = np.asarray(m_ex["_event_fit_times"][idx_1425], dtype=float)
    fv_1425 = np.asarray(m_ex["_event_fit_values"][idx_1425], dtype=float)
    val_at_164 = float(np.interp(1.640, ft_1425, fv_1425, left=v_rest, right=v_rest))
    raw_at_164 = float(v[int(1.640 * fs)])
    assert val_at_164 <= raw_at_164 + 0.6

    # Spike Tail Subtracted: Spike 2 (0.105 s) curve must hug raw trace at 0.14-0.20 s (never float +3 mV above!)
    m_tail = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t,
        fs,
        spiked_event_mode="Spike Tail Subtracted (Fit to Baseline)",
        **common_kw,
    ).as_dict()["metrics"]
    tail_pks = np.asarray(m_tail["peak_times"], dtype=float)
    idx_0105 = int(np.argmin(np.abs(tail_pks - 0.107)))
    ft_0105 = np.asarray(m_tail["_event_fit_times"][idx_0105], dtype=float)
    fv_0105 = np.asarray(m_tail["_event_fit_values"][idx_0105], dtype=float)
    fit_016 = float(np.interp(0.160, ft_0105, fv_0105))
    raw_016 = float(v[int(0.160 * fs)])
    assert abs(fit_016 - raw_016) < 1.0

    # GUI Per-Event table exposes Summated Peak & Peeled Peak (Rest) columns, and clamp-mode default is 2.0 mV in CC
    ev_meta = AnalysisRegistry.get_metadata("optogenetic_sync")
    thr_spec = next(p for p in ev_meta["ui_params"] if p["name"] == "event_threshold")
    assert thr_spec["default_by_clamp_mode"] == {"voltage_clamp": 5.0, "current_clamp": 2.0}

    tab = MetadataDrivenAnalysisTab("optogenetic_sync", NeoAdapter())
    qtbot.addWidget(tab)
    try:
        tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "mV"}
        tab._display_analysis_results(res_ex)
        headers = [
            tab.event_details_table.horizontalHeaderItem(c).text() for c in range(tab.event_details_table.columnCount())
        ]
        assert "Summated Peak" in headers
        assert "Peeled Peak (Rest)" in headers
    finally:
        tab.cleanup()
        tab.close()

    # Pure event-on-event close pair (no spike): 2nd EPSP (6.2 mV) rides 12 ms after 1st EPSP (14.5 mV)
    # so raw saddle rise is < 2.2 mV (< 5.0 mV threshold), yet two-stage peak discovery + sequential
    # curve subtraction recovers BOTH peaks cleanly!
    v_pair = np.full_like(t, v_rest)
    for on_p, pk_p, amp_p, td_p in ((0.500, 0.512, 14.5, 0.025), (0.515, 0.524, 6.2, 0.022)):
        rd = pk_p - on_p
        mr = (t >= on_p) & (t < pk_p)
        v_pair[mr] += amp_p * ((1.0 - (1.0 - (t[mr] - on_p) / rd) ** 2.0) ** 2.3)
        md = t >= pk_p
        dt_d = t[md] - pk_p
        tc_p = min(0.20 * td_p, 0.0024)
        v_pair[md] += amp_p * (td_p * np.exp(-dt_d / td_p) - tc_p * np.exp(-dt_d / tc_p)) / (td_p - tc_p)
    # Confirm raw saddle rise of the 2nd peak is < 3.0 mV (well below threshold = 5.0 mV)
    saddle_min = float(np.min(v_pair[(t >= 0.512) & (t <= 0.524)]))
    second_raw_pk = float(np.max(v_pair[(t >= 0.519) & (t <= 0.530)]))
    assert (second_raw_pk - saddle_min) < 3.0
    pair_res = AnalysisRegistry.execute(
        "event_detection_threshold",
        v_pair,
        t,
        fs,
        direction="positive",
        threshold=5.0,
        refractory_period=0.002,
        baseline_mode="Extrapolated Decay",
    ).as_dict()["metrics"]
    pair_times = np.asarray(pair_res["event_times"], dtype=float)
    assert len(pair_times) == 2, f"Expected both close summating events, got {pair_times}"
    assert np.any(np.abs(pair_times - 0.512) < 0.003)
    assert np.any(np.abs(pair_times - 0.524) < 0.003)


def test_edge_cases_nan_nonzero_tstart_cc_ipsps_template_reset_and_export_roundtrip(qtbot, tmp_path):
    """Comprehensive edge-case & export round-trip verification:
    1. NaN / Inf dropout samples inside baseline, spike tails, and inter-event valleys do not poison detection.
    2. Non-zero sweep start time (time[0] = 12.5 s) automatically aligns sweep-relative manual stimulus timing.
    3. Current-clamp inhibitory IPSPs (direction='negative') with positive-going APs + depolarizing ADPs yield
       zero false IPSPs on AP repolarization while detecting true hyperpolarizing IPSPs.
    4. Event (Template) / Evoked -> Events (Template) recovers post-spike inflections and multi-event bursts.
    5. GUI Reset Parameters re-applies clamp-mode-aware defaults (2.0 mV in CC vs 5.0 pA / -1000 pA in VC).
    6. Batch -> CSV (_events.csv & _spikes.csv) -> NWB DynamicTable round-trips Summated_Peak, Peeled_Peak_Rest,
       Summated_Time_s, Falloff_Tau_ms, and Spike_AUC, and MethodsGenerator resolves 'Evoked' citations.
    """
    from datetime import datetime, timezone

    from pynwb import NWBHDF5IO

    from synaptipy.application.services.methods_generator import MethodsGenerator
    from synaptipy.core.data_model import Channel, Recording
    from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

    t, v, fs, v_rest = _make_trial_2_sequential_peeling_inflected_and_burst_trace()

    # 1. NaN / Inf dropout robustness
    v_nan = v.copy()
    v_nan[200:204] = np.nan  # Inside recording-start baseline window
    v_nan[16850:16853] = np.inf  # Near 0.8425 s post-spike inflection shoulder
    v_nan[28300:28303] = np.nan  # In 1.415 s valley between 1.404 s and 1.425 s burst peaks
    res_nan = AnalysisRegistry.execute(
        "optogenetic_sync",
        v_nan,
        t,
        fs,
        use_ttl=False,
        stim_start_s=0.1000,
        stim_frequency_hz=10.0,
        n_pulses=20,
        response_window_ms=20.0,
        amplitude_window_ms=100.0,
        event_detection_type="Events (Threshold)",
        event_threshold=5.0,
        event_direction="positive",
        event_refractory_s=0.0020,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()
    m_nan = res_nan["metrics"]
    pks_nan = np.asarray(m_nan["peak_times"], dtype=float)
    assert np.isfinite(m_nan["resting_baseline"]) and abs(m_nan["resting_baseline"] - v_rest) < 0.5
    for exp_t in (0.848, 1.248, 1.404, 1.425, 1.482, 1.690, 1.816, 1.833, 1.981):
        assert np.any(np.abs(pks_nan - exp_t) < 0.007), f"NaN trace missed {exp_t}s in {pks_nan}"

    # 2. Non-zero sweep start time (time[0] = 12.5 s) with sweep-relative manual stim_start_s = 0.1000
    t_shifted = t + 12.5
    m_shift = AnalysisRegistry.execute(
        "optogenetic_sync",
        v,
        t_shifted,
        fs,
        use_ttl=False,
        stim_start_s=0.1000,
        stim_frequency_hz=10.0,
        n_pulses=20,
        amplitude_window_ms=100.0,
        event_detection_type="Events (Threshold)",
        event_threshold=5.0,
        event_direction="positive",
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()
    assert any("offset by sweep start time" in w for w in m_shift["warnings"])
    pks_shift = np.asarray(m_shift["metrics"]["peak_times"], dtype=float) - 12.5
    for exp_t in (0.848, 1.248, 1.404, 1.425, 1.482, 1.690, 1.816, 1.833, 1.981):
        assert np.any(np.abs(pks_shift - exp_t) < 0.007)

    ppr_shift = AnalysisRegistry.execute(
        "paired_pulse_ratio",
        v,
        t_shifted,
        fs,
        use_ttl=False,
        manual_timing_mode="Onset + Frequency (Hz)",
        stim1_onset_s=1.20,
        stim_frequency_hz=2.5,
        n_pulses=2,
        polarity="positive",
        response_window_ms=95.0,
        ignore_spikes=True,
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    assert ppr_shift["ppr_error"] is None and np.isfinite(ppr_shift["ratio_p2"])

    # 3. Current-clamp inhibitory IPSPs (direction='negative') with positive spikes + depolarizing ADPs
    rng = np.random.default_rng(9944)
    v_ipsp = np.full_like(t, -58.0) + rng.normal(0.0, 0.03, size=len(t))
    # Add 3 positive action potentials (+12 mV) each with a +10 mV depolarizing ADP decaying back to -58 mV
    for sp_t in (0.200, 0.600, 1.100):
        dt_sp = t - sp_t
        ap_m = (dt_sp >= 0.0) & (dt_sp < 0.0022)
        v_ipsp[ap_m] += 10.0 + 60.0 * np.sin(np.pi * (dt_sp[ap_m] / 0.0022)) ** 1.3
        tail_m = dt_sp >= 0.0022
        v_ipsp[tail_m] += 10.0 * np.exp(-(dt_sp[tail_m] - 0.0022) / 0.028)
    # Add 2 genuine hyperpolarizing IPSPs (-6.5 mV downward from -58 to -64.5 mV) at 0.420 s and 0.635 s (post-spike)
    for ip_on, ip_pk in ((0.408, 0.420), (0.623, 0.635)):
        rd_i = ip_pk - ip_on
        mr_i = (t >= ip_on) & (t < ip_pk)
        v_ipsp[mr_i] -= 6.5 * ((1.0 - (1.0 - (t[mr_i] - ip_on) / rd_i) ** 2.0) ** 2.2)
        md_i = t >= ip_pk
        dt_i = t[md_i] - ip_pk
        v_ipsp[md_i] -= 6.5 * (0.026 * np.exp(-dt_i / 0.026) - 0.002 * np.exp(-dt_i / 0.002)) / 0.024

    ipsp_m = AnalysisRegistry.execute(
        "event_detection_threshold",
        v_ipsp,
        t,
        fs,
        direction="negative",
        threshold=3.0,
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    ipsp_t = np.asarray(ipsp_m["event_times"], dtype=float)
    assert len(ipsp_t) == 2, f"Expected only 2 genuine IPSPs (zero AP-repol false positives), got {ipsp_t}"
    assert np.any(np.abs(ipsp_t - 0.420) < 0.004)
    assert np.any(np.abs(ipsp_t - 0.635) < 0.004)

    # 4. Event (Template) parity on Trial 2 post-spike inflections and bursts
    tpl_m = AnalysisRegistry.execute(
        "event_detection_deconvolution",
        v,
        t,
        fs,
        direction="positive",
        threshold_sd=3.5,
        tau_rise_ms=2.0,
        tau_decay_ms=22.0,
        baseline_mode="Extrapolated Decay",
        ignore_spikes=True,
        spiked_event_mode="Exclude Spiked Windows (Subthreshold Only)",
        spike_cutoff=-20.0,
    ).as_dict()["metrics"]
    tpl_pks = np.asarray(tpl_m["event_times"], dtype=float)
    for exp_t in (0.848, 1.248, 1.404, 1.425, 1.482, 1.690, 1.816, 1.833, 1.981):
        assert np.any(np.abs(tpl_pks - exp_t) < 0.008), f"Template mode missed {exp_t}s in {tpl_pks}"

    # 5. GUI Reset Parameters clamp-mode re-defaulting (2.0 mV in CC vs 5.0 pA / -1000 pA in VC)
    rec_cc = Recording(source_file=Path("cc_vc_reset.abf"))
    ch_cc = Channel(id="0", name="Vm", units="mV", sampling_rate=fs, data_trials=[v])
    ch_vc = Channel(id="1", name="Im", units="pA", sampling_rate=fs, data_trials=[-v])
    rec_cc.channels = {"0": ch_cc, "1": ch_vc}

    tab = MetadataDrivenAnalysisTab("optogenetic_sync", NeoAdapter())
    qtbot.addWidget(tab)
    try:
        tab._selected_item_recording = rec_cc
        tab.signal_channel_combobox.clear()
        tab.signal_channel_combobox.addItem("Vm (mV)", userData="0")
        tab.signal_channel_combobox.addItem("Im (pA)", userData="1")
        tab.signal_channel_combobox.setCurrentIndex(0)
        tab._update_parameter_visibility()
        assert tab.param_generator.widgets["event_threshold"].value() == pytest.approx(2.0)
        assert tab.param_generator.widgets["spike_cutoff"].value() == pytest.approx(-20.0)
        # User edits threshold to 8.5, then clicks Reset Parameters -> must restore 2.0 mV for CC!
        tab.param_generator.widgets["event_threshold"].setValue(8.5)
        tab.reset_parameters()
        assert tab.param_generator.widgets["event_threshold"].value() == pytest.approx(2.0)

        # Switch to VC channel -> Reset Parameters sets 5.0 pA & -1000.0 pA
        tab.signal_channel_combobox.setCurrentIndex(1)
        tab.reset_parameters()
        assert tab.param_generator.widgets["event_threshold"].value() == pytest.approx(5.0)
        assert tab.param_generator.widgets["spike_cutoff"].value() == pytest.approx(-1000.0)

        # 6. GUI Spike table + CSV + Batch + NWB round-trip of dual-peak and spike-AUC/tau columns
        tab._current_plot_data = {"time": t, "data": v, "sampling_rate": fs, "units": "mV"}
        tab._last_analysis_result = res_nan
        tab._display_analysis_results(res_nan)
        hdrs = [
            tab.event_details_table.horizontalHeaderItem(c).text() for c in range(tab.event_details_table.columnCount())
        ]
        auc_col = hdrs.index("AUC")
        td_col = hdrs.index("Tau Decay (ms)")
        sp_rows_gui = [
            r for r in range(tab.event_details_table.rowCount()) if tab.event_details_table.item(r, 1).text() == "Spike"
        ]
        assert len(sp_rows_gui) >= 8
        assert float(tab.event_details_table.item(sp_rows_gui[0], auc_col).text()) > 50.0
        assert float(tab.event_details_table.item(sp_rows_gui[0], td_col).text()) > 5.0

        saved = tab.save_separated_events_to_path(tmp_path / "trial2_full.csv")
        assert saved == {"events_or_spikes": True, "cleaned_trace": True}
    finally:
        tab.cleanup()
        tab.close()

    with open(tmp_path / "trial2_full_events.csv", "r", encoding="utf-8") as fh:
        ev_csv = list(csv.DictReader(fh))
    with open(tmp_path / "trial2_full_spikes.csv", "r", encoding="utf-8") as fh:
        sp_csv = list(csv.DictReader(fh))
    assert {"Summated_Peak", "Peeled_Peak_Rest", "Summated_Time_s"}.issubset(ev_csv[0].keys())
    assert {"Falloff_Tau_ms", "Spike_AUC"}.issubset(sp_csv[0].keys())
    assert all(np.isfinite(float(r["Spike_AUC"])) and float(r["Spike_AUC"]) > 50.0 for r in sp_csv)

    san_row = BatchAnalysisEngine._sanitise_result_for_export(
        {"file_name": "trial2.abf", "channel_name": "Vm", "analysis": "optogenetic_sync", **dict(m_nan)}
    )
    nwb_out = tmp_path / "trial2_roundtrip.nwb"
    NWBExporter().export(
        rec_cc,
        nwb_out,
        {
            "session_description": "Sequential peeling roundtrip",
            "identifier": "trial2-peel-rt",
            "species": "Mus musculus",
            "device_name": "MultiClamp 700B",
        },
        analysis_results=[san_row],
        subject_id="sub-02",
        session_start_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
        device_description="Axon MultiClamp 700B",
    )
    with NWBHDF5IO(str(nwb_out), "r") as io:
        nwb_read = io.read()
        pm = nwb_read.processing["analysis"]
        ev_tbl = pm.data_interfaces["Vm_optogenetic_sync"]
        sp_tbl = pm.data_interfaces["Vm_optogenetic_sync_spikes"]
        assert {"summated_peak", "peeled_peak_rest", "summated_time_s"}.issubset(ev_tbl.colnames)
        assert {"falloff_tau_ms", "spike_auc"}.issubset(sp_tbl.colnames)

    methods_txt = MethodsGenerator().generate_methods_paragraph(
        [{"name": "Evoked", "parameters": {"baseline_mode": "Extrapolated Decay"}}]
    )
    assert "Sabatini & Regehr, 1999" in methods_txt
