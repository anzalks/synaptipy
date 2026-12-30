# -*- coding: utf-8 -*-
"""
Three-way numerical parity tests across GUI (MetadataDrivenAnalysisTab),
Batch (BatchAnalysisEngine), and Headless (execute_recording_analysis).

Verifies unified execution_kernel guarantees:
- default_by_clamp_mode adaptation (including unedited AddStepDialog steps)
- Session LJP propagation and double-subtraction immunity
- Nonlinear preprocessing order (Trial QC -> Per-Sweep Preprocess -> Average)
- Trial QC NaN-sweep exclusion parity across single, pooled, and list analyses
- Pooled PER_TRIAL_FEATURES 'average' parity & digital TTL event-domain parity
- AnalysePPR multi-sweep _ensemble_traces parity
- Cross-File Average parity across single-trace, TTL, and multi-sweep I-V / F-I curves
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import numpy as np
import pytest

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.gui.analysis_tabs.metadata_driven import MetadataDrivenAnalysisTab
from synaptipy.application.gui.batch_dialog import AddStepDialog
from synaptipy.application.headless.execution import execute_recording_analysis
from synaptipy.application.session_manager import SessionManager
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline


def _select_combo_data(combo: Any, target: Any) -> None:
    """Select the combobox index whose itemData equals *target*."""
    if combo is None:
        return
    for i in range(combo.count()):
        if combo.itemData(i) == target:
            if combo.currentIndex() != i:
                combo.setCurrentIndex(i)
            return


def _assert_three_way_scalar_parity(
    gui_metrics: Dict[str, Any],
    batch_row: Dict[str, Any],
    headless_pub: Dict[str, Any],
    keys: List[str],
    *,
    rtol: float = 1e-12,
    atol: float = 1e-12,
) -> None:
    """Assert numerical identity across GUI, Batch, and Headless for every metric in *keys*."""
    for key in keys:
        assert key in gui_metrics, f"Missing '{key}' in GUI metrics: {sorted(gui_metrics.keys())}"
        assert key in batch_row, f"Missing '{key}' in Batch row: {sorted(batch_row.keys())}"
        assert key in headless_pub, f"Missing '{key}' in Headless public_metrics: {sorted(headless_pub.keys())}"
        gv, bv, hv = float(gui_metrics[key]), float(batch_row[key]), float(headless_pub[key])
        if math.isnan(gv) and math.isnan(bv) and math.isnan(hv):
            continue
        assert gv == pytest.approx(bv, rel=rtol, abs=atol), f"{key}: GUI={gv} != Batch={bv}"
        assert bv == pytest.approx(hv, rel=rtol, abs=atol), f"{key}: Batch={bv} != Headless={hv}"


def _run_gui_tab(
    qtbot: Any,
    analysis_name: str,
    recording: Recording,
    *,
    data_source: Any = "average",
    secondary_channel_id: Optional[str] = None,
    preprocessing_settings: Optional[Dict[str, Any]] = None,
    param_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute *analysis_name* through live MetadataDrivenAnalysisTab and return its metrics dict."""
    tab = MetadataDrivenAnalysisTab(analysis_name, neo_adapter=MagicMock())
    qtbot.addWidget(tab)
    if preprocessing_settings:
        tab._tab_local_preprocessing_settings = preprocessing_settings
        tab._active_preprocessing_settings = preprocessing_settings
        tab._rebuild_pipeline_from_settings()
    tab._analysis_items = [{"path": recording.source_file, "target_type": "Recording", "recording_ref": recording}]
    tab._selected_item_index = 0
    tab._on_item_load_success(recording)
    _select_combo_data(tab.data_source_combobox, data_source)
    tab._plot_selected_data()
    if secondary_channel_id is not None:
        _select_combo_data(tab._secondary_channel_combobox, secondary_channel_id)
    params = dict(tab._gather_analysis_parameters())
    if param_overrides:
        params.update(param_overrides)
    res = tab._execute_core_analysis(params, tab._current_plot_data)
    assert res is not None
    return res["metrics"]


def test_clamp_mode_defaults_parity_across_gui_batch_headless_and_add_step_dialog(qtbot):
    """default_by_clamp_mode adapts 'direction' to positive on mV (CC) and negative on pA (VC) across all 3 modes."""
    fs = 10000.0
    t = np.arange(0.0, 0.30, 1.0 / fs)
    epsp = np.full_like(t, -65.0)
    for t0 in (0.06, 0.16):
        m = t >= t0
        rel = t[m] - t0
        epsp[m] += 12.0 * 1.44 * (np.exp(-rel / 0.015) - np.exp(-rel / 0.0015))

    cc_rec = Recording(source_file=Path("/tmp/parity_cc_epsp.abf"))
    cc_rec.sampling_rate = fs
    cc_rec.channels["0"] = Channel("0", "Vm", "mV", fs, [epsp.copy(), epsp.copy()])

    # Unedited AddStepDialog step omits untouched default_by_clamp_mode widgets so Batch adapts to mV
    dlg = AddStepDialog()
    qtbot.addWidget(dlg)
    idx_ev = dlg.analysis_combo.findData("event_detection_threshold")
    assert idx_ev >= 0
    dlg.analysis_combo.setCurrentIndex(idx_ev)
    dlg._on_add_clicked()
    step_cfg = dlg.get_step_config()
    assert step_cfg is not None
    assert "direction" not in step_cfg["params"]
    step_cfg["params"]["threshold"] = 5.0

    gui_m = _run_gui_tab(
        qtbot, "event_detection_threshold", cc_rec, data_source="average", param_overrides={"threshold": 5.0}
    )
    df_b = BatchAnalysisEngine(max_workers=1).run_batch([cc_rec], [step_cfg])
    hl_m = execute_recording_analysis(
        cc_rec, "event_detection_threshold", "0", scope="average", params={"threshold": 5.0}
    )["public_metrics"]

    assert gui_m["event_count"] == 4
    _assert_three_way_scalar_parity(
        gui_m, df_b.iloc[0].to_dict(), hl_m, ["event_count", "frequency_hz", "mean_amplitude", "median_amplitude"]
    )


def test_session_ljp_propagation_and_upstream_double_subtraction_guard_parity(qtbot):
    """Session LJP applies identically across GUI, Batch, and Headless and never double-subtracts."""
    fs = 10000.0
    t = np.arange(0.0, 0.20, 1.0 / fs)
    v_steps = [-80.0, -60.0, -40.0, -20.0, 0.0, 20.0, 40.0]
    im_sweeps, cmd_sweeps = [], []
    step_m = (t >= 0.03) & (t < 0.15)
    for vs in v_steps:
        g = 10.0 / (1.0 + np.exp((-20.0 - vs) / 7.0))
        im = np.zeros_like(t)
        im[step_m] = g * (vs - 60.0)
        cmd = np.full_like(t, -80.0)
        cmd[step_m] = vs
        im_sweeps.append(im)
        cmd_sweeps.append(cmd)

    rec = Recording(source_file=Path("/tmp/parity_ljp_gv.abf"))
    rec.sampling_rate = fs
    ch = Channel("0", "Im", "pA", fs, im_sweeps)
    ch.current_data_trials = cmd_sweeps
    ch.current_units = "mV"
    rec.channels["0"] = ch

    sm = SessionManager()
    orig_ljp = sm.liquid_junction_potential_mv
    try:
        sm.liquid_junction_potential_mv = 12.0
        p_ov = {"apply_ljp": True, "ljp_mv": 0.0}
        gui_m = _run_gui_tab(qtbot, "ion_activation", rec, data_source=0, param_overrides=p_ov)
        df_b = BatchAnalysisEngine(max_workers=1, session_ljp_mv=12.0).run_batch(
            [rec], [{"analysis": "ion_activation", "scope": "channel_set", "params": dict(p_ov)}]
        )
        hl_m = execute_recording_analysis(
            rec, "ion_activation", "0", scope="channel_set", params=dict(p_ov), session_ljp_mv=12.0
        )["public_metrics"]

        assert gui_m["ljp_applied_mv"] == pytest.approx(12.0)
        _assert_three_way_scalar_parity(
            gui_m, df_b.iloc[0].to_dict(), hl_m, ["v_half_mv", "slope_k_mv", "g_max", "ljp_applied_mv"]
        )

        # Mark recording as already LJP-corrected upstream -> all 3 modes skip second subtraction
        rec.metadata["ljp_applied_mv"] = 12.0
        p_ov2 = {"apply_ljp": True, "ljp_mv": 12.0}
        gui_m2 = _run_gui_tab(qtbot, "ion_activation", rec, data_source=0, param_overrides=p_ov2)
        df_b2 = BatchAnalysisEngine(max_workers=1, session_ljp_mv=12.0).run_batch(
            [rec], [{"analysis": "ion_activation", "scope": "channel_set", "params": dict(p_ov2)}]
        )
        hl_m2 = execute_recording_analysis(
            rec, "ion_activation", "0", scope="channel_set", params=dict(p_ov2), session_ljp_mv=12.0
        )["public_metrics"]
        assert gui_m2["ljp_applied_mv"] == pytest.approx(0.0)
        _assert_three_way_scalar_parity(gui_m2, df_b2.iloc[0].to_dict(), hl_m2, ["v_half_mv", "ljp_applied_mv"])
    finally:
        sm.liquid_junction_potential_mv = orig_ljp


def test_nonlinear_median_preprocessing_order_and_nan_qc_parity(qtbot):
    """Nonlinear per-sweep median baseline + NaN sweep Trial QC produce identical averages across all 3 modes."""
    fs = 10000.0
    t = np.arange(0.0, 0.30, 1.0 / fs)
    step_m = (t >= 0.08) & (t < 0.24)
    # Asymmetric transient artifacts make Mean(Median(X_k)) != Median(Mean(X_k))!
    s0 = np.full_like(t, -62.0)
    s0[step_m] = -74.0
    s0[10:40] = 25.0  # Positive transient outlier in sweep 0

    s1 = np.full_like(t, -68.0)
    s1[step_m] = -84.0
    s1[120:150] = -140.0  # Negative transient outlier in sweep 1

    s_nan = np.full_like(t, np.nan)  # Corrupt trial 2 must be excluded by Trial QC in all 3 modes

    rec = Recording(source_file=Path("/tmp/parity_nonlinear_qc.abf"))
    rec.sampling_rate = fs
    rec.channels["0"] = Channel("0", "Vm", "mV", fs, [s0, s1, s_nan])

    prep_step = {"type": "baseline", "method": "median"}
    gui_prep = {"baseline": dict(prep_step)}
    pipe = SignalProcessingPipeline()
    pipe.add_step(dict(prep_step))
    rin_params = {
        "current_amplitude": -50.0,
        "baseline_start": 0.01,
        "baseline_end": 0.06,
        "response_start": 0.12,
        "response_end": 0.22,
    }

    gui_m = _run_gui_tab(
        qtbot, "rin_analysis", rec, data_source="average", preprocessing_settings=gui_prep, param_overrides=rin_params
    )
    batch_df = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec],
        [
            {"analysis": "baseline_subtraction", "scope": "all_trials", "params": {"method": "median"}},
            {"analysis": "rin_analysis", "scope": "average", "params": dict(rin_params)},
        ],
    )
    hl_m = execute_recording_analysis(
        rec, "rin_analysis", "0", scope="average", pipeline=pipe, params=dict(rin_params)
    )["public_metrics"]

    _assert_three_way_scalar_parity(
        gui_m, batch_df.iloc[0].to_dict(), hl_m, ["rin_mohm", "conductance_us", "voltage_deflection_mv"]
    )


def test_pooled_per_trial_and_jittered_ttl_evoked_three_way_parity(qtbot):
    """Pooled PER_TRIAL_FEATURES and jittered digital TTL optogenetic_sync match across GUI, Batch, and Headless."""
    fs = 10000.0
    t = np.arange(0.0, 0.30, 1.0 / fs)
    vm_trials, ttl_trials = [], []
    for k, jit_s in enumerate((0.000, 0.002, 0.004)):
        vm = np.full_like(t, -65.0)
        ttl = np.zeros_like(t)
        for p_i, st in enumerate((0.06, 0.16)):
            on_t = st + jit_s
            ttl[int(on_t * fs) : int((on_t + 0.002) * fs)] = 5.0
            # Make second pulse on trial 1 a synaptic failure (0.0) to test failure + potency pooling parity!
            if not (k == 1 and p_i == 1):
                sp_t = on_t + 0.004
                rel = t - sp_t
                vm += 90.0 * np.exp(-0.5 * (rel / 0.0004) ** 2)
        vm_trials.append(vm)
        ttl_trials.append(ttl)

    rec = Recording(source_file=Path("/tmp/parity_opto_ttl.abf"))
    rec.sampling_rate = fs
    rec.channels["0"] = Channel("0", "Vm", "mV", fs, vm_trials)
    rec.channels["1"] = Channel("1", "TTL", "V", fs, ttl_trials)

    gui_m = _run_gui_tab(qtbot, "optogenetic_sync", rec, data_source="average", secondary_channel_id="1")
    batch_df = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec],
        [{"analysis": "optogenetic_sync", "scope": "average", "secondary_channel": "1", "params": {}}],
    )
    hl_m = execute_recording_analysis(rec, "optogenetic_sync", "0", scope="average", secondary_channel_id="1")[
        "public_metrics"
    ]

    assert len(batch_df) == 1
    assert gui_m["stimulus_count"] == 6
    assert gui_m["Success Count"] == 5
    assert gui_m["Failure Count"] == 1
    _assert_three_way_scalar_parity(
        gui_m,
        batch_df.iloc[0].to_dict(),
        hl_m,
        [
            "stimulus_count",
            "Success Count",
            "Failure Count",
            "response_probability",
            "failure_rate",
            "optical_latency_ms",
            "spike_jitter_ms",
            "mean_response_amplitude",
            "mean_potency",
        ],
    )


def test_analyseppr_ensemble_traces_three_way_parity(qtbot):
    """reject_artifacts=True constructs identical multi-sweep _ensemble_traces across GUI, Batch, and Headless."""
    fs = 10000.0
    t = np.arange(0.0, 0.25, 1.0 / fs)
    im_trials, ttl_trials = [], []
    for r_amp in (80.0, 120.0, 100.0):
        im = np.zeros_like(t)
        ttl = np.zeros_like(t)
        for st, scale in ((0.05, 1.0), (0.12, 1.3)):
            i0 = int(st * fs)
            ttl[i0 : i0 + 15] = 5.0
            # Identical capacitive stimulus artifact across sweeps + varying synaptic EPSC amplitude
            art_rel = t - st
            art_pos = 220.0 * np.exp(-0.5 * (art_rel / 0.0002) ** 2)
            art_neg = 180.0 * np.exp(-0.5 * ((art_rel - 0.0004) / 0.0002) ** 2)
            im += art_pos - art_neg
            m = t >= st + 0.0018
            rel = t[m] - (st + 0.0018)
            im[m] -= (r_amp * scale) * 1.44 * (np.exp(-rel / 0.007) - np.exp(-rel / 0.0007))
        im_trials.append(im)
        ttl_trials.append(ttl)

    rec = Recording(source_file=Path("/tmp/parity_analyseppr.abf"))
    rec.sampling_rate = fs
    rec.channels["0"] = Channel("0", "Im", "pA", fs, im_trials)
    rec.channels["1"] = Channel("1", "TTL", "V", fs, ttl_trials)

    p_art = {"reject_artifacts": True, "artifact_blanking_ms": 0.5}
    gui_m = _run_gui_tab(
        qtbot, "paired_pulse_ratio", rec, data_source="average", secondary_channel_id="1", param_overrides=p_art
    )
    batch_df = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec],
        [{"analysis": "paired_pulse_ratio", "scope": "average", "secondary_channel": "1", "params": dict(p_art)}],
    )
    hl_m = execute_recording_analysis(
        rec, "paired_pulse_ratio", "0", scope="average", secondary_channel_id="1", params=dict(p_art)
    )["public_metrics"]

    _assert_three_way_scalar_parity(
        gui_m, batch_df.iloc[0].to_dict(), hl_m, ["paired_pulse_ratio", "ensemble_ppr_ratio_of_means"]
    )


def test_cross_file_average_multi_sweep_iv_and_fi_gui_vs_batch_parity(qtbot):
    """Cross-File Average aligns replicate multi-sweep I-V and jittered F-I curves identically in GUI and Batch."""
    fs = 10000.0
    t = np.arange(0.0, 0.30, 1.0 / fs)
    step_m = (t >= 0.05) & (t < 0.25)

    def _make_iv_cell(path_str: str, rin_gohm: float, steps_pa: List[float]) -> Recording:
        trs, cmds = [], []
        for s_pa in steps_pa:
            v = np.full_like(t, -65.0)
            v[step_m] = -65.0 + s_pa * rin_gohm
            c = np.zeros_like(t)
            c[step_m] = s_pa
            trs.append(v)
            cmds.append(c)
        r = Recording(source_file=Path(path_str))
        r.sampling_rate = fs
        ch = Channel("0", "Vm", "mV", fs, trs)
        ch.current_data_trials = cmds
        ch.current_units = "pA"
        r.channels["0"] = ch
        return r

    # Cell 1 has 6 sweeps (2 technical repeats per step, Rin=150 MOhm); Cell 2 has 3 sweeps (Rin=250 MOhm)
    # Equal cell weight -> grand-mean Rin must be (150 + 250)/2 = 200.0 MOhm!
    cell1 = _make_iv_cell("/tmp/cf_iv_cell1.abf", 0.15, [-100.0, -100.0, 0.0, 0.0, 50.0, 50.0])
    cell2 = _make_iv_cell("/tmp/cf_iv_cell2.abf", 0.25, [-100.0, 0.0, 50.0])

    tab = MetadataDrivenAnalysisTab("iv_curve_analysis", neo_adapter=MagicMock())
    qtbot.addWidget(tab)
    tab._analysis_items = [
        {"path": cell1.source_file, "target_type": "Recording", "recording_ref": cell1},
        {"path": cell2.source_file, "target_type": "Recording", "recording_ref": cell2},
    ]
    tab._selected_item_index = 0
    tab._on_item_load_success(cell1)
    _select_combo_data(tab.data_source_combobox, "cross_file_average")
    iv_params = {"baseline_start": 0.0, "baseline_end": 0.04, "response_start": 0.10, "response_end": 0.24}
    gui_iv = tab._execute_core_analysis(
        dict(iv_params),
        {"data": np.zeros_like(t), "time": t, "sampling_rate": fs, "units": "mV", "data_source": "cross_file_average"},
    )
    batch_iv = BatchAnalysisEngine(max_workers=1).run_batch(
        [cell1, cell2],
        [{"analysis": "iv_curve_analysis", "scope": "channel_set", "params": dict(iv_params)}],
        cross_file_average=True,
    )
    assert len(batch_iv) == 1
    assert gui_iv["metrics"]["rin_aggregate_mohm"] == pytest.approx(200.0, rel=1e-6)
    assert float(batch_iv.iloc[0]["rin_aggregate_mohm"]) == pytest.approx(
        gui_iv["metrics"]["rin_aggregate_mohm"], rel=1e-12
    )

    # Cross-file F-I curve with jittered APs across 2 cells (waveform average would cancel spikes!)
    def _make_fi_cell(path_str: str, spk_offset_s: float, n_high: int) -> Recording:
        trs, cmds = [], []
        for s_pa, n_sp in ((0.0, 0), (50.0, 2), (100.0, n_high)):
            v = np.full_like(t, -65.0)
            v[step_m] = -55.0
            for idx_sp in range(n_sp):
                st = 0.07 + spk_offset_s + idx_sp * 0.035
                v += 90.0 * np.exp(-0.5 * ((t - st) / 0.0004) ** 2)
            c = np.zeros_like(t)
            c[step_m] = s_pa
            trs.append(v)
            cmds.append(c)
        r = Recording(source_file=Path(path_str))
        r.sampling_rate = fs
        ch = Channel("0", "Vm", "mV", fs, trs)
        ch.current_data_trials = cmds
        ch.current_units = "pA"
        r.channels["0"] = ch
        return r

    fi_c1 = _make_fi_cell("/tmp/cf_fi_c1.abf", 0.000, 4)
    fi_c2 = _make_fi_cell("/tmp/cf_fi_c2.abf", 0.009, 6)

    tab_fi = MetadataDrivenAnalysisTab("excitability_analysis", neo_adapter=MagicMock())
    qtbot.addWidget(tab_fi)
    tab_fi._analysis_items = [
        {"path": fi_c1.source_file, "target_type": "Recording", "recording_ref": fi_c1},
        {"path": fi_c2.source_file, "target_type": "Recording", "recording_ref": fi_c2},
    ]
    tab_fi._selected_item_index = 0
    tab_fi._on_item_load_success(fi_c1)
    gui_fi = tab_fi._execute_core_analysis(
        {"threshold": -20.0},
        {"data": np.zeros_like(t), "time": t, "sampling_rate": fs, "units": "mV", "data_source": "cross_file_average"},
    )
    batch_fi = BatchAnalysisEngine(max_workers=1).run_batch(
        [fi_c1, fi_c2],
        [{"analysis": "excitability_analysis", "scope": "channel_set", "params": {"threshold": -20.0}}],
        cross_file_average=True,
    )
    assert len(batch_fi) == 1
    assert gui_fi["metrics"]["max_freq_hz"] > 15.0
    assert float(batch_fi.iloc[0]["max_freq_hz"]) == pytest.approx(gui_fi["metrics"]["max_freq_hz"], rel=1e-12)
    assert float(batch_fi.iloc[0]["fi_slope"]) == pytest.approx(gui_fi["metrics"]["fi_slope"], rel=1e-12)


def test_pooled_average_plot_overlays_and_waveform_average_3way_parity(qtbot):
    """Pooled 'average' overlays land on per-trial peaks/waveforms; 'waveform_average' matches 3-way."""
    fs = 10000.0
    t = np.arange(0.0, 0.30, 1.0 / fs)
    trials, ttl_trials = [], []
    # Two trials with non-overlapping 3-spike bursts so waveform average sits near -65 mV while spikes peak ~+25 mV
    for burst_t0 in (0.060, 0.170):
        v = np.full_like(t, -65.0)
        for k_sp in range(3):
            st = burst_t0 + k_sp * 0.008
            v += 90.0 * np.exp(-0.5 * ((t - st) / 0.00045) ** 2)
        ttl = np.zeros_like(t)
        ttl[int(0.055 * fs) : int(0.057 * fs)] = 5.0
        ttl[int(0.165 * fs) : int(0.167 * fs)] = 5.0
        trials.append(v)
        ttl_trials.append(ttl)

    rec = Recording(source_file=Path("/tmp/pooled_overlays_check.abf"))
    rec.sampling_rate = fs
    rec.channels["0"] = Channel("0", "Vm", "mV", fs, trials)
    rec.channels["1"] = Channel("1", "TTL", "V", fs, ttl_trials)

    # 1. Verify scatter_markers, brackets, trace_overlay, and Phase Plane popup in pooled "average" mode
    for an_name, sec_id, extra_p in (
        ("spike_detection", None, {"threshold": -20.0}),
        ("train_dynamics", None, {"spike_threshold": -20.0}),
        ("burst_analysis", None, {"threshold": -20.0, "max_isi_start": 0.015, "max_isi_end": 0.020, "min_spikes": 3}),
        ("phase_plane_analysis", None, {"spike_threshold": -20.0}),
        ("optogenetic_sync", "1", {"event_detection_type": "Spikes", "response_window_ms": 25.0}),
    ):
        tab = MetadataDrivenAnalysisTab(an_name, neo_adapter=MagicMock())
        qtbot.addWidget(tab)
        try:
            tab._analysis_items = [{"path": rec.source_file, "target_type": "Recording"}]
            tab._selected_item_index = 0
            tab._on_item_load_success(rec)
            if sec_id is not None and tab._secondary_channel_combobox is not None:
                _select_combo_data(tab._secondary_channel_combobox, sec_id)
            _select_combo_data(tab.data_source_combobox, "average")
            tab._plot_selected_data()
            params = tab._gather_analysis_parameters()
            params.update(extra_p)
            res = tab._execute_core_analysis(params, dict(tab._current_plot_data))
            tab._display_analysis_results(res)
            tab._plot_analysis_visualizations(res)

            scatters = [
                it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "scatter_markers"
            ]
            if an_name in ("spike_detection", "train_dynamics", "burst_analysis", "optogenetic_sync"):
                assert len(scatters) >= 1, f"Missing scatter_markers on {an_name}"
                max_marker_y = max(float(np.max(sc.getData()[1])) for sc in scatters if len(sc.getData()[1]) > 0)
                assert max_marker_y > 15.0, f"{an_name} markers fell onto attenuated average ({max_marker_y})"

            if an_name == "burst_analysis":
                brackets = [it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "bracket"]
                assert len(brackets) == 2
                assert all(float(np.max(br.getData()[1])) > 20.0 for br in brackets)

            tr_ovs = [it for it in tab._dynamic_plot_items if getattr(it, "_synaptipy_role", None) == "trace_overlay"]
            if tr_ovs and an_name in ("spike_detection", "train_dynamics", "burst_analysis", "phase_plane_analysis"):
                max_ov_y = max(
                    float(np.nanmax(ov.getData()[1])) for ov in tr_ovs if np.any(np.isfinite(ov.getData()[1]))
                )
                assert max_ov_y > 15.0, f"{an_name} trace_overlay sliced flat average ({max_ov_y})"

            if an_name == "phase_plane_analysis":
                px_loop, _ = tab._popup_curves["phase"].getData()
                assert len(px_loop) > len(t) and np.any(np.isnan(px_loop))
        finally:
            tab.cleanup()
            tab.close()

    # 2. Explicit "waveform_average" 3-way parity across GUI, Batch, and Headless
    wf_gui = _run_gui_tab(
        qtbot, "spike_detection", rec, data_source="waveform_average", param_overrides={"threshold": -20.0}
    )
    wf_batch = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec],
        [{"analysis": "spike_detection", "scope": "waveform_average", "params": {"threshold": -20.0}}],
        channel_filter=["Vm"],
    )
    wf_hl = execute_recording_analysis(
        rec, "spike_detection", "0", scope="waveform_average", params={"threshold": -20.0}
    )
    assert len(wf_batch) == 1
    assert "attenuated" in str(wf_batch.iloc[0].get("warnings", "")).lower()
    assert any("attenuated" in w.lower() for w in wf_hl["warnings"])
    _assert_three_way_scalar_parity(wf_gui, wf_batch.iloc[0].to_dict(), wf_hl["public_metrics"], ["spike_count"])
