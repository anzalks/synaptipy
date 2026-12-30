# -*- coding: utf-8 -*-
"""
Regression tests for passive membrane property calculations, physical unit
scaling, embedded DAC/epoch pulse resolution, and Batch/Headless parity.

Follows core test rules: pure pytest functions, zero PySide6/pyqtgraph imports.
"""

from pathlib import Path

import numpy as np
import pytest

from synaptipy.application.headless.execution import UnitError, execute_recording_analysis
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.passive_properties import (
    _detect_signal_step_bounds,
    calculate_iv_curve,
    calculate_sag_ratio,
    calculate_tau,
    extract_command_step_currents_pa,
    run_capacitance_analysis_wrapper,
    run_iv_curve_wrapper,
    run_rin_analysis_wrapper,
    run_rmp_analysis_wrapper,
    run_sag_ratio_wrapper,
    run_tau_analysis_wrapper,
)
from synaptipy.infrastructure.file_readers import NeoAdapter

_DATA_DIR = Path(__file__).resolve().parents[2] / "examples" / "data"
_HAS_EXAMPLES = (
    (_DATA_DIR / "passive_step_current.abf").exists()
    and (_DATA_DIR / "step_current_spiking.abf").exists()
    and (_DATA_DIR / "rmp_gap_free.abf").exists()
    and (_DATA_DIR / "voltage_clamp_trials.wcp").exists()
)


def _make_rc_step_trace(
    fs: float = 20_000.0,
    duration_s: float = 0.8,
    v_rest_mv: float = -70.0,
    i_step_pa: float = -50.0,
    rm_mohm: float = 100.0,
    rs_mohm: float = 0.0,
    cm_pf: float = 200.0,
    step_start_s: float = 0.2,
    step_end_s: float = 0.6,
):
    """Synthesize an exact two-resistor (Rs + Rm || Cm) current-clamp step response."""
    t = np.arange(0.0, duration_s, 1.0 / fs)
    v = np.full_like(t, v_rest_mv, dtype=np.float64)
    tau_s = (rm_mohm * 1e6) * (cm_pf * 1e-12)
    dv_rs_mv = (i_step_pa * 1e-12) * (rs_mohm * 1e6) * 1e3
    dv_rm_mv = (i_step_pa * 1e-12) * (rm_mohm * 1e6) * 1e3

    on_mask = (t >= step_start_s) & (t < step_end_s)
    t_on = t[on_mask] - step_start_s
    v[on_mask] = v_rest_mv + dv_rs_mv + dv_rm_mv * (1.0 - np.exp(-t_on / tau_s))

    off_mask = t >= step_end_s
    t_off = t[off_mask] - step_end_s
    v_end_rm = dv_rm_mv * (1.0 - np.exp(-(step_end_s - step_start_s) / tau_s))
    v[off_mask] = v_rest_mv + v_end_rm * np.exp(-t_off / tau_s)
    return v, t, fs


def test_edge_padded_step_detection_no_boundary_bias():
    """Edge-padded boxcar smoothing detects true step bounds on a -70 mV resting trace."""
    v, t, fs = _make_rc_step_trace(v_rest_mv=-70.0, step_start_s=0.22, step_end_s=0.58)
    bounds = _detect_signal_step_bounds(v, t, fs, is_negative_step=True)
    assert bounds is not None
    s0, s1 = bounds
    assert abs(s0 - 0.22) < 0.015
    assert abs(s1 - 0.58) < 0.015


def test_tau_noise_safe_plateau_and_biexp_diagnostics():
    """calculate_tau avoids noise-induced plateau truncation and forwards bi-exponential R^2 and CIs."""
    rng = np.random.default_rng(42)
    v, t, fs = _make_rc_step_trace(rm_mohm=100.0, cm_pf=200.0, step_start_s=0.1, step_end_s=0.5)
    v_noisy = v + rng.normal(0.0, 0.15, size=v.shape)

    mono = calculate_tau(v_noisy, t, stim_start_time=0.1, fit_duration=0.15, model="mono")
    assert isinstance(mono, dict)
    assert pytest.approx(mono["tau_ms"], rel=0.06) == 20.0

    # Suprathreshold depolarizing step with late spike should truncate before the spike
    v_spk = np.full_like(t, -65.0)
    step_m = t >= 0.1
    v_spk[step_m] = -65.0 + 18.0 * (1.0 - np.exp(-(t[step_m] - 0.1) / 0.015))
    spk_i = int(0.16 * fs)
    v_spk[spk_i : spk_i + 10] = 30.0
    tau_spk = calculate_tau(v_spk, t, stim_start_time=0.1, fit_duration=0.10, model="mono")
    assert isinstance(tau_spk, dict)
    assert pytest.approx(tau_spk["tau_ms"], rel=0.08) == 15.0

    # Bi-exponential wrapper forwards r_squared, v_ss_mv, and confidence intervals
    t_bi = np.arange(0.0, 0.6, 1.0 / fs)
    v_bi = np.full_like(t_bi, -65.0)
    m_bi = t_bi >= 0.1
    tb = t_bi[m_bi] - 0.1
    v_bi[m_bi] = -77.0 + 7.0 * np.exp(-tb / 0.004) + 5.0 * np.exp(-tb / 0.035)
    bi_res = run_tau_analysis_wrapper(
        v_bi, t_bi, fs, stim_start_time=0.1, stim_end_time=0.55, fit_duration=0.20, tau_model="bi"
    )
    bm = bi_res["metrics"]
    assert bm["r_squared"] is not None and bm["r_squared"] > 0.99
    assert bm["v_ss_mv"] is not None and pytest.approx(bm["v_ss_mv"], abs=0.5) == -77.0
    assert bm["tau_fast_ci_lower"] is not None and bm["tau_slow_ci_upper"] is not None


def test_sag_rebound_depolarization_anchors_after_long_step_offset():
    """Rebound depolarization measures post-step overshoot even when ss_window ends mid-step."""
    fs = 10_000.0
    t = np.arange(0.0, 1.1, 1.0 / fs)
    v = np.full_like(t, -65.0)
    # Long hyperpolarizing step from 0.15 s to 0.75 s (default ss_window ends at 0.55 s)
    step_m = (t >= 0.15) & (t < 0.75)
    ts = t[step_m] - 0.15
    v[step_m] = -65.0 - 18.0 * (1.0 - np.exp(-ts / 0.015)) + 6.0 * (1.0 - np.exp(-ts / 0.090))
    # Post-step rebound overshoot (+3.5 mV above -65 mV baseline) after 0.75 s
    post_m = t >= 0.75
    tp = t[post_m] - 0.75
    v[post_m] = -65.0 + 3.5 * np.exp(-tp / 0.040) * np.sin(np.pi * np.minimum(1.0, tp / 0.030))

    sag = calculate_sag_ratio(
        v,
        t,
        baseline_window=(0.0, 0.10),
        response_peak_window=(0.15, 0.30),
        response_steady_state_window=(0.45, 0.55),
        rebound_window_ms=100.0,
    )
    assert sag is not None
    assert 0.5 < sag["sag_ratio"] < 0.9
    assert sag["rebound_depolarization"] > 2.0


def test_capacitance_cc_steady_state_rin_and_rs_accuracy():
    """CC capacitance uses steady-state Rin and Rs compensation across standard and <10 kHz rates."""
    # Exact ground truth: Rm=100 MOhm, Cm=200 pF (tau=20 ms)
    for rs_val in (0.0, 15.0):
        for fs_val in (20_000.0, 4_000.0):
            v, t, fs = _make_rc_step_trace(
                fs=fs_val,
                rm_mohm=100.0,
                rs_mohm=rs_val,
                cm_pf=200.0,
                i_step_pa=-50.0,
                step_start_s=0.1,
                step_end_s=0.3,
            )
            res = run_capacitance_analysis_wrapper(
                v,
                t,
                fs,
                mode="Current-Clamp",
                current_amplitude_pa=-50.0,
                baseline_start_s=0.0,
                baseline_end_s=0.095,
                response_start_s=0.1,
                response_end_s=0.3,
            )
            m = res["metrics"]
            assert "error" not in m
            assert pytest.approx(m["capacitance_pf"], rel=0.03) == 200.0


def test_physical_unit_scaling_and_ljp_single_subtraction():
    """Wrappers convert V->mV and nA->pA accurately and skip duplicate LJP when _ljp_already_applied=True."""
    v_mv, t, fs = _make_rc_step_trace(
        v_rest_mv=-65.0, i_step_pa=-50.0, rm_mohm=120.0, cm_pf=150.0, step_start_s=0.1, step_end_s=0.45
    )
    v_volts = v_mv * 1e-3  # trace stored in Volts

    rmp_v = run_rmp_analysis_wrapper(
        v_volts, t, fs, channel_units="V", baseline_start=0.0, baseline_end=0.09, ljp_correction_mv=10.0
    )
    assert pytest.approx(rmp_v["metrics"]["rmp_mv"], abs=1e-4) == -0.075
    assert pytest.approx(rmp_v["metrics"]["_plot_rmp_mv"], abs=1e-4) == -0.065

    # Pre-corrected trace must not undergo a second 10 mV subtraction
    rmp_guarded = run_rmp_analysis_wrapper(
        v_volts - 0.010,
        t,
        fs,
        channel_units="V",
        baseline_start=0.0,
        baseline_end=0.09,
        ljp_correction_mv=10.0,
        _ljp_already_applied=True,
    )
    assert pytest.approx(rmp_guarded["metrics"]["rmp_mv"], abs=1e-4) == -0.075

    rin_v = run_rin_analysis_wrapper(
        v_volts,
        t,
        fs,
        units="V",
        current_amplitude=-50.0,
        auto_detect_pulse=False,
        baseline_start=0.0,
        baseline_end=0.09,
        response_start=0.30,
        response_end=0.44,
        ljp_correction_mv=10.0,
    )
    assert pytest.approx(rin_v["metrics"]["rin_steady_state_mohm"], rel=0.01) == 120.0
    assert pytest.approx(rin_v["metrics"]["baseline_voltage_mv"], abs=0.05) == -75.0
    assert pytest.approx(rin_v["metrics"]["_plot_baseline_voltage_mv"], abs=1e-4) == -0.065

    sag_v = run_sag_ratio_wrapper(
        v_volts,
        t,
        fs,
        channel_units="V",
        baseline_start=0.0,
        baseline_end=0.09,
        peak_window_start=0.10,
        peak_window_end=0.25,
        ss_window_start=0.30,
        ss_window_end=0.44,
        ljp_correction_mv=10.0,
    )
    assert pytest.approx(sag_v["metrics"]["v_baseline"], abs=0.05) == -75.0
    assert pytest.approx(sag_v["metrics"]["_plot_v_baseline"], abs=1e-4) == -0.065

    iv_v = run_iv_curve_wrapper(
        [v_volts, v_volts * 0.0 - 0.065],
        [t, t],
        fs,
        channel_units="V",
        current_steps=[-50.0, 0.0],
        baseline_start=0.0,
        baseline_end=0.09,
        response_start=0.30,
        response_end=0.44,
        ljp_correction_mv=10.0,
    )
    assert pytest.approx(iv_v["metrics"]["rin_aggregate_mohm"], rel=0.01) == 120.0
    assert pytest.approx(iv_v["metrics"]["baseline_voltages"][0], abs=0.05) == -75.0

    # VC conductance and capacitance on nanoampere (nA) channel
    i_pa = np.full_like(t, -50.0)
    i_pa[(t >= 0.1) & (t < 0.4)] = -150.0  # -100 pA steady response to -10 mV -> 10 nS -> 100 MOhm
    rin_na = run_rin_analysis_wrapper(
        i_pa * 1e-3,
        t,
        fs,
        units="nA",
        voltage_step=-10.0,
        auto_detect_pulse=False,
        baseline_start=0.0,
        baseline_end=0.09,
        response_start=0.20,
        response_end=0.38,
    )
    assert pytest.approx(rin_na["metrics"]["rin_mohm"], rel=1e-3) == 100.0
    assert rin_na["metrics"]["baseline_voltage_mv"] is None

    # VC transient in nA auto-switches capacitance mode from Current-Clamp to Voltage-Clamp
    t_vc = np.arange(0.0, 0.08, 1.0 / 50_000.0)
    i_vc_pa = np.zeros_like(t_vc)
    m_vc = t_vc >= 0.02
    i_vc_pa[m_vc] = -1000.0 * np.exp(-(t_vc[m_vc] - 0.02) / 0.001)  # Rs=10 MOhm, Cm=100 pF for -10 mV
    cap_na = run_capacitance_analysis_wrapper(
        i_vc_pa * 1e-3,
        t_vc,
        50_000.0,
        channel_units="nA",
        voltage_step_mv=-10.0,
        baseline_start_s=0.0,
        baseline_end_s=0.018,
        response_start_s=0.02,
        response_end_s=0.04,
    )
    assert cap_na["metrics"]["mode"] == "Voltage-Clamp"
    assert pytest.approx(cap_na["metrics"]["capacitance_pf"], rel=0.03) == 100.0


def test_command_step_extraction_handles_overhanging_default_windows():
    """extract_command_step_currents_pa recovers step currents when default response_window overhangs step end."""
    fs = 10_000.0
    t = np.arange(0.0, 0.5, 1.0 / fs)
    step_m = (t >= 0.065) & (t <= 0.315)
    cmds = []
    for amp in (0.0, 20.0, 40.0):
        c = np.zeros_like(t)
        c[step_m] = amp
        cmds.append(c)

    steps, epoch = extract_command_step_currents_pa(
        cmds,
        [t, t, t],
        "pA",
        baseline_window=(0.0, 0.10),
        response_window=(0.30, 0.40),
    )
    assert steps == [0.0, 20.0, 40.0]
    assert epoch is not None
    assert abs(epoch[0] - 0.065) < 0.001
    assert abs(epoch[1] - 0.315) < 0.001


def test_iv_rectification_index_requires_distinct_hyperpolarizing_levels():
    """calculate_iv_curve suppresses spurious RI on repeated identical steps or near-zero deflections."""
    v, t, _ = _make_rc_step_trace(i_step_pa=-20.0, rm_mohm=100.0, step_start_s=0.1, step_end_s=0.45)
    res_same = calculate_iv_curve(
        sweeps=[v, v + 0.02, v - 0.02],
        time_vectors=[t, t, t],
        current_steps=[-20.0, -20.0, -20.0],
        baseline_window=(0.0, 0.09),
        response_window=(0.30, 0.44),
    )
    assert res_same["rectification_index"] is None


@pytest.mark.skipif(not _HAS_EXAMPLES, reason="Bundled example recordings not available")
def test_bundled_recordings_default_accuracy_and_headless_batch_parity():
    """Default passive-property runs on bundled recordings match across Headless and Batch engines."""
    adapter = NeoAdapter()
    rec_passive = adapter.read_recording(_DATA_DIR / "passive_step_current.abf")
    rec_spiking = adapter.read_recording(_DATA_DIR / "step_current_spiking.abf")
    rec_gap = adapter.read_recording(_DATA_DIR / "rmp_gap_free.abf")
    rec_vc = adapter.read_recording(_DATA_DIR / "voltage_clamp_trials.wcp")
    ch_passive = next(iter(rec_passive.channels.keys()))
    ch_spiking = next(iter(rec_spiking.channels.keys()))
    ch_gap = next(iter(rec_gap.channels.keys()))
    ch_vc = next(iter(rec_vc.channels.keys()))

    # 1. Rin on passive_step_current.abf uses -20 pA DAC (~104 MOhm, not 41.5 MOhm)
    h_rin = execute_recording_analysis(rec_passive, "rin_analysis", ch_passive, scope="first_trial")
    b_rin = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec_passive], [{"analysis": "rin_analysis", "scope": "first_trial", "params": {}}]
    )
    b_rin_par = BatchAnalysisEngine(max_workers=2).run_batch(
        [rec_passive], [{"analysis": "rin_analysis", "scope": "all_trials", "params": {}}]
    )
    assert 95.0 < h_rin["raw_metrics"]["rin_mohm"] < 115.0
    assert pytest.approx(h_rin["raw_metrics"]["current_injection_pa"], abs=0.5) == -20.0
    assert pytest.approx(float(b_rin.iloc[0]["rin_mohm"]), rel=1e-6) == h_rin["raw_metrics"]["rin_mohm"]
    assert pytest.approx(float(b_rin_par.iloc[0]["rin_mohm"]), rel=1e-6) == h_rin["raw_metrics"]["rin_mohm"]

    # 2. Tau & Capacitance on passive_step_current.abf work out-of-the-box (single sweep & ensemble average)
    h_tau_0 = execute_recording_analysis(rec_passive, "tau_analysis", ch_passive, scope="first_trial")
    assert np.isfinite(h_tau_0["raw_metrics"]["tau_ms"]) and h_tau_0["raw_metrics"]["r_squared"] >= 0.80
    assert 12.0 < h_tau_0["raw_metrics"]["tau_decay_after_stimulus_ms"] < 25.0

    h_tau_avg = execute_recording_analysis(rec_passive, "tau_analysis", ch_passive, scope="average")
    assert 15.0 < h_tau_avg["raw_metrics"]["tau_ms"] < 28.0
    assert h_tau_avg["raw_metrics"]["r_squared"] > 0.97
    assert 14.0 < h_tau_avg["raw_metrics"]["tau_decay_after_stimulus_ms"] < 24.0

    h_cap_avg = execute_recording_analysis(rec_passive, "capacitance_analysis", ch_passive, scope="average")
    b_cap_avg = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec_passive], [{"analysis": "capacitance_analysis", "scope": "average", "params": {}}]
    )
    assert 150.0 < h_cap_avg["raw_metrics"]["capacitance_pf"] < 220.0
    assert (
        pytest.approx(float(b_cap_avg.iloc[0]["capacitance_pf"]), rel=1e-6)
        == h_cap_avg["raw_metrics"]["capacitance_pf"]
    )

    # 3. I-V curve on passive_step_current.abf & step_current_spiking.abf
    h_iv_passive = execute_recording_analysis(rec_passive, "iv_curve_analysis", ch_passive, scope="channel_set")
    assert h_iv_passive["raw_metrics"]["rectification_index"] is None

    h_iv_spiking = execute_recording_analysis(rec_spiking, "iv_curve_analysis", ch_spiking, scope="channel_set")
    assert h_iv_spiking["raw_metrics"]["current_steps"][:4] == [0.0, 10.0, 20.0, 30.0]
    assert 100.0 < h_iv_spiking["raw_metrics"]["rin_aggregate_mohm"] < 180.0
    assert h_iv_spiking["raw_metrics"]["iv_r_squared"] > 0.95
    assert h_iv_spiking["raw_metrics"]["rectification_index"] is None
    assert h_iv_spiking["raw_metrics"]["_iv_fit_x"][1] < 100.0

    # 4. RMP cross-sweep SD and drift across all_trials and channel_set, plus gap-free noise SD
    h_rmp_all = execute_recording_analysis(rec_passive, "rmp_analysis", ch_passive, scope="all_trials")
    h_rmp_set = execute_recording_analysis(rec_passive, "rmp_analysis", ch_passive, scope="channel_set")
    b_rmp_all = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec_passive], [{"analysis": "rmp_analysis", "scope": "all_trials", "params": {}}]
    )
    assert h_rmp_all["raw_metrics"]["rmp_std"] > 0.0
    assert pytest.approx(h_rmp_all["raw_metrics"]["rmp_std"], rel=1e-5) == h_rmp_set["raw_metrics"]["rmp_std"]
    assert pytest.approx(float(b_rmp_all.iloc[0]["rmp_std"]), rel=1e-4) == h_rmp_set["raw_metrics"]["rmp_std"]
    assert np.isfinite(float(b_rmp_all.iloc[0]["rmp_drift_rate_mv_per_sweep"]))

    h_gap = execute_recording_analysis(rec_gap, "rmp_analysis", ch_gap, scope="first_trial")
    assert h_gap["raw_metrics"]["baseline_noise_sd"] > 0.0

    # 5. Voltage-clamp current channel rejects voltage-only passive analyses and auto-switches capacitance
    for cc_only in ("rmp_analysis", "tau_analysis", "sag_ratio_analysis", "iv_curve_analysis"):
        with pytest.raises(UnitError):
            execute_recording_analysis(rec_vc, cc_only, ch_vc, scope="first_trial")
    h_vc_cap = execute_recording_analysis(rec_vc, "capacitance_analysis", ch_vc, scope="first_trial")
    assert h_vc_cap["raw_metrics"]["mode"] == "Voltage-Clamp"
