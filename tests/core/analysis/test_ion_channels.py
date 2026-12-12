# tests/core/analysis/test_ion_channels.py
# -*- coding: utf-8 -*-
"""
Unit, analytical accuracy, exporter, and provenance tests for Synaptipy's
voltage-clamp Ion Channels module and Global Reference / Blocker subtraction.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

import numpy as np
import pytest

import synaptipy.core.analysis  # noqa: F401
from synaptipy.application.services.methods_generator import MethodsGenerator
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.ion_channels import (
    analyze_dynamic_kinetics,
    analyze_nonstationary_noise,
    analyze_recovery_from_inactivation,
    analyze_steady_state_inactivation,
    analyze_step_activation,
    analyze_tail_currents,
    analyze_unitary_and_pharmacology,
    analyze_use_dependence,
    analyze_voltage_ramp,
    analyze_wash_in_diary_and_hill,
    apply_clamp_corrections,
    apply_pn_subpulse_sweeps,
    boltzmann_activation,
    double_boltzmann_activation,
    double_boltzmann_inactivation,
    ghk_driving_term,
)
from synaptipy.core.analysis.preprocessing import (
    find_standalone_reference_partners,
    resolve_reference_file_path,
    subtract_reference_trace,
)
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.processing_pipeline import SignalProcessingPipeline
from synaptipy.infrastructure.exporters.csv_exporter import CSVExporter
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

FS = 20_000.0


def _make_step_sweeps(v_steps: np.ndarray, g_vals: np.ndarray, e_rev_mv: float, leak_ns: float = 0.0):
    """Build synthetic step sweeps (0..0.16 s, step at 0.025..0.125 s) and matching DAC waves."""
    t = np.arange(0.0, 0.16, 1.0 / FS)
    mask = (t >= 0.025) & (t <= 0.125)
    sweeps = []
    cmds = []
    for v_s, g_s in zip(v_steps, g_vals):
        cmd = np.full_like(t, -80.0)
        cmd[mask] = v_s
        tr = leak_ns * (-80.0) * np.ones_like(t)
        tr[mask] = g_s * (v_s - e_rev_mv) + leak_ns * v_s
        sweeps.append(tr)
        cmds.append(cmd)
    return sweeps, [t] * len(sweeps), cmds


# ---------------------------------------------------------------------------
# 1. Step Activation: Single/Double Boltzmann, Boltzmann-GHK, Leak, Kinetics
# ---------------------------------------------------------------------------


def test_step_activation_single_boltzmann_and_linear_leak_recovery():
    v_steps = np.arange(-120.0, 85.0, 10.0)
    g_true = boltzmann_activation(v_steps, 42.0, -26.0, 6.2)
    # 0.5 nS linear leak -> R_leak = 2.0 GOhm (fit over -120..-95 mV where active Boltzmann foot < 1e-4)
    sweeps, times, cmds = _make_step_sweeps(v_steps, g_true, e_rev_mv=60.0, leak_ns=0.5)

    res = analyze_step_activation(
        sweeps,
        times,
        FS,
        _command_trials=cmds,
        _command_units="mV",
        measure_mode="steady_state_mean",
        leak_mode="linear_subthreshold",
        leak_v_min_mv=-120.0,
        leak_v_max_mv=-95.0,
        e_rev_mode="auto_zero_crossing",
        fit_v_min_mv=-90.0,
        fit_v_max_mv=40.0,
    )
    assert "error" not in res
    assert res["v_cmd_source_used"] == "dac_protocol"
    assert res["r_leak_gohm"] == pytest.approx(2.0, rel=0.02)
    assert res["e_rev_mv"] == pytest.approx(60.0, abs=1.5)
    assert res["g_max"] == pytest.approx(42.0, rel=0.02)
    assert res["v_half_mv"] == pytest.approx(-26.0, abs=0.5)
    assert res["slope_k_mv"] == pytest.approx(6.2, rel=0.03)
    assert res["boltzmann_r2"] > 0.999


def test_step_activation_double_boltzmann_and_cm_density_and_na_units():
    v_steps = np.arange(-100.0, 55.0, 5.0)
    g_true = double_boltzmann_activation(v_steps, 15.0, -45.0, 4.5, 25.0, -5.0, 6.5)
    sweeps_pa, times, _ = _make_step_sweeps(v_steps, g_true, e_rev_mv=-85.0)
    # Supply sweeps in nanoamperes (nA) with Cm=20 pF normalization
    sweeps_na = [tr * 1e-3 for tr in sweeps_pa]

    res = analyze_step_activation(
        sweeps_na,
        times,
        FS,
        channel_units="nA",
        measure_mode="outward_peak",
        v_cmd_source="manual",
        start_v_mv=-100.0,
        step_v_mv=5.0,
        e_rev_mode="fixed_nernst",
        fixed_e_rev_mv=-85.0,
        fit_model="double_boltzmann",
        normalize_cm=True,
        cm_pf=20.0,
        fit_v_min_mv=-100.0,
        fit_v_max_mv=50.0,
    )
    assert "error" not in res
    assert res["i_unit"] == "pA/pF"
    assert res["g_unit"] == "nS/pF"
    # Total G_max = (15 + 25) nS / 20 pF = 2.0 nS/pF
    assert res["g_max"] == pytest.approx(2.0, rel=0.03)
    assert res["v_half_1_mv"] == pytest.approx(-45.0, abs=2.0)
    assert res["v_half_2_mv"] == pytest.approx(-5.0, abs=2.0)


def test_step_activation_boltzmann_ghk_and_step_kinetics_models():
    t = np.arange(0.0, 0.14, 1.0 / FS)
    mask = (t >= 0.025) & (t <= 0.115)
    ts = (t[mask] - 0.025) * 1000.0  # ms
    v_steps = np.arange(-80.0, 45.0, 10.0)
    sweeps = []
    for v_s in v_steps:
        p_o = boltzmann_activation(np.array([v_s]), 1.0, -14.0, 5.5)[0]
        i_pk = float(30.0 * p_o * ghk_driving_term(np.array([v_s]), z_ion=2, c_in_mm=0.0001, c_out_mm=2.0)[0])
        env = ((1.0 - np.exp(-ts / 1.2)) ** 3) * (0.15 + 0.85 * np.exp(-ts / 18.0))
        env_norm = env / max(float(np.max(env)), 1e-9)
        tr = np.zeros_like(t)
        tr[mask] = i_pk * env_norm
        sweeps.append(tr)

    res = analyze_step_activation(
        sweeps,
        [t] * len(sweeps),
        FS,
        measure_mode="inward_peak",
        v_cmd_source="manual",
        start_v_mv=-80.0,
        step_v_mv=10.0,
        fit_model="boltzmann_ghk",
        fit_step_kinetics=True,
        kinetic_model="hh_mph",
        hh_power=3,
        artifact_blanking_ms=0.0,
    )
    assert "error" not in res
    assert res["v_half_mv"] == pytest.approx(-14.0, abs=0.8)
    assert res["slope_k_mv"] == pytest.approx(5.5, rel=0.05)
    assert np.isfinite(res["peak_step_tau_inact_ms"])
    # True steady-state / peak ratio of env_norm = 0.15 / max((1-exp(-t/1.2))^3 * (0.15 + 0.85*exp(-t/18))) ~= 20.6%
    assert res["peak_persistent_pct"] == pytest.approx(21.0, abs=3.0)


def test_clamp_corrections_rs_warning_ljp_and_pn_subpulse():
    v_cmd = np.array([-60.0, -30.0, -10.0, 10.0])
    i_pa = np.array([-50.0, -1200.0, -3500.0, -1500.0])
    # Uncomp Rs = 10 MOhm * (1 - 0.70) = 3.0 MOhm -> max |I * Rs_uncomp| = 3500 * 3e-3 = 10.5 mV > 5.0 mV!
    corr = apply_clamp_corrections(
        v_cmd,
        i_pa,
        ljp_mv=12.0,
        apply_rs_correction=True,
        rs_mohm=10.0,
        rs_comp_pct=70.0,
    )
    assert corr["max_rs_error_mv"] == pytest.approx(10.5)
    assert any("5.0 mV" in w for w in corr["warnings"])
    # At sweep 2: V_m = -10 - 12 = -22 mV; V_corr = -22 - (-3500 * 3e-3) = -11.5 mV
    assert corr["v_true_mv"][2] == pytest.approx(-11.5)

    # Verify P/N sub-pulse leak helper (20-sample holding baseline at 0.0 pA followed by passive step)
    sub = np.concatenate([np.zeros(20), np.array([10.0, 20.0, 30.0] * 10)])
    main = np.concatenate([np.zeros(20), np.array([40.0, 80.0, 190.0] * 10)])  # 4 * sub + [0, 0, 70]
    cleaned, warn = apply_pn_subpulse_sweeps([sub, sub, main], pn_sweep_count=2, pn_scale_factor=4.0)
    assert warn == ""
    assert len(cleaned) == 1
    np.testing.assert_allclose(cleaned[0][20:23], np.array([0.0, 0.0, 70.0]))

    # Edge guard: fewer than 4 sweeps in activation
    err = analyze_step_activation([sub, sub], [np.arange(3) / FS] * 2, FS)
    assert "error" in err


# ---------------------------------------------------------------------------
# 2. Steady-State Inactivation (Single/Double + Pedestal + Window Current)
# ---------------------------------------------------------------------------


def test_inactivation_double_boltzmann_and_window_current():
    t = np.arange(0.0, 0.28, 1.0 / FS)
    pre_m = (t >= 0.025) & (t < 0.22)
    test_m = (t >= 0.222) & (t <= 0.26)
    v_pre = np.arange(-120.0, 15.0, 5.0)
    h_true = double_boltzmann_inactivation(v_pre, 0.55, -72.0, 5.0, -38.0, 6.0, 0.08)
    sweeps, sec_v = [], []
    for vp, hv in zip(v_pre, h_true):
        vc = np.full_like(t, -90.0)
        vc[pre_m] = vp
        vc[test_m] = -10.0
        tr = np.zeros_like(t)
        tr[test_m] = -1500.0 * hv
        sweeps.append(tr)
        sec_v.append(vc)

    res = analyze_steady_state_inactivation(
        sweeps,
        [t] * len(sweeps),
        FS,
        command_voltage_data=sec_v,
        fit_model="double_boltzmann",
        allow_pedestal=True,
        show_window_current=True,
        act_v_half_mv=-60.0,
        act_k_mv=6.0,
    )
    assert "error" not in res
    assert res["v_cmd_source_used"] == "recorded_channel"
    assert res["non_inactivating_pct"] == pytest.approx(8.0, abs=2.5)
    assert res["boltzmann_r2"] > 0.998
    assert np.isfinite(res["window_peak_v_mv"])
    assert res["window_peak_prob"] > 0.05
    assert res["window_area_mv"] > 0.5
    assert len(res["_win_prob"]) == 400


# ---------------------------------------------------------------------------
# 3. Dynamic Kinetics: Tail Currents, Recovery (Auto & Bi-Exp), Use-Dependence
# ---------------------------------------------------------------------------


def test_dynamic_kinetics_constant_and_variable_tail_currents():
    t = np.arange(0.0, 0.22, 1.0 / FS)
    tail_m = (t >= 0.125) & (t <= 0.20)
    dt_tail = (t[tail_m] - 0.125) * 1000.0

    # 3a. Constant-V_tail activation G-V (V_0.5 = -30 mV, k = 7 mV)
    v_steps = np.arange(-100.0, 40.0, 10.0)
    p_act = boltzmann_activation(v_steps, 1.0, -30.0, 7.0)
    const_sweeps = []
    for p_v in p_act:
        tr = np.zeros_like(t)
        tr[tail_m] = -600.0 * p_v * np.exp(-dt_tail / 16.0)
        const_sweeps.append(tr)

    res_const = analyze_dynamic_kinetics(
        const_sweeps,
        [t] * len(const_sweeps),
        FS,
        protocol_mode="tail_currents",
        tail_mode="constant_tail_gv",
        v_cmd_source="manual",
        start_v_mv=-100.0,
        step_v_mv=10.0,
    )
    assert res_const["v_half_mv"] == pytest.approx(-30.0, abs=0.5)
    assert res_const["slope_k_mv"] == pytest.approx(7.0, rel=0.03)
    assert res_const["mean_tau_deact_ms"] == pytest.approx(16.0, rel=0.03)

    # 3b. Variable-V_tail deactivation Tau(V) & tail E_rev (-80 mV)
    v_tails = np.arange(-110.0, -30.0, 10.0)
    var_sweeps = []
    for vt in v_tails:
        tau_v = 8.0 + 0.15 * (vt + 110.0)
        tr = np.zeros_like(t)
        tr[tail_m] = 18.0 * (vt - (-80.0)) * np.exp(-dt_tail / tau_v)
        var_sweeps.append(tr)

    res_var = analyze_tail_currents(
        var_sweeps,
        [t] * len(var_sweeps),
        tail_mode="variable_tail_deact",
        v_cmd_source="manual",
        start_v_mv=-110.0,
        step_v_mv=10.0,
    )
    assert res_var["e_rev_tail_mv"] == pytest.approx(-80.0, abs=0.5)
    assert res_var["min_tau_deact_ms"] < res_var["max_tau_deact_ms"]


def test_dynamic_kinetics_auto_tracked_biexponential_recovery_and_use_dependence():
    t = np.arange(0.0, 0.35, 1.0 / FS)
    dts_ms = [2.0, 4.0, 8.0, 15.0, 25.0, 45.0, 80.0, 130.0, 190.0]
    sweeps, cmds = [], []
    for dt_ms in dts_ms:
        cmd = np.full_like(t, -90.0)
        p1 = (t >= 0.025) & (t <= 0.085)
        p2_s = 0.085 + dt_ms * 1e-3
        p2 = (t >= p2_s) & (t <= p2_s + 0.025)
        cmd[p1] = -10.0
        cmd[p2] = -10.0
        rec_frac = 1.0 - 0.65 * np.exp(-dt_ms / 6.0) - 0.35 * np.exp(-dt_ms / 55.0)
        tr = np.zeros_like(t)
        tr[p1] = -900.0
        tr[p2] = -900.0 * rec_frac
        sweeps.append(tr)
        cmds.append(cmd)

    res_rec = analyze_recovery_from_inactivation(
        sweeps,
        [t] * len(sweeps),
        _command_trials=cmds,
        _command_units="mV",
        auto_track_pulses=True,
        recovery_fit_model="bi_exp",
        artifact_blanking_ms=0.1,
    )
    assert res_rec["pulse_tracking_source"] == "command_epochs"
    assert res_rec["tau_recovery_fast_ms"] == pytest.approx(6.0, rel=0.15)
    assert res_rec["tau_recovery_slow_ms"] == pytest.approx(55.0, rel=0.15)
    assert res_rec["recovery_r2"] > 0.999

    # Intra-sweep pulse train use-dependence (10 pulses at 20 Hz decaying to 40%)
    t_tr = np.arange(0.0, 0.65, 1.0 / FS)
    tr_wave = np.zeros_like(t_tr)
    for n_idx in range(10):
        t0 = 0.05 + n_idx / 20.0
        pm = (t_tr >= t0) & (t_tr <= t0 + 0.015)
        amp_ratio = 0.40 + 0.60 * np.exp(-n_idx / 3.0)
        tr_wave[pm] = -800.0 * amp_ratio

    res_ud = analyze_use_dependence(
        [tr_wave],
        [t_tr],
        train_layout="intra_sweep_train",
        train_start_s=0.05,
        train_freq_hz=20.0,
        train_pulse_dur_s=0.015,
        train_pulse_count=10,
    )
    assert res_ud["pulse_count_analyzed"] == 10
    assert res_ud["steady_state_ratio_in_i1"] == pytest.approx(0.40 + 0.60 * np.exp(-9.0 / 3.0), rel=0.05)
    assert res_ud["use_dependent_block_pct"] > 50.0


# ---------------------------------------------------------------------------
# 4. Continuous Voltage Ramp
# ---------------------------------------------------------------------------


def test_voltage_ramp_continuous_iv_gv_with_leak_subtraction():
    t = np.arange(0.0, 0.60, 1.0 / FS)
    ramp_m = (t >= 0.05) & (t <= 0.55)
    cmd = np.full_like(t, -110.0)
    cmd[ramp_m] = np.linspace(-110.0, 50.0, int(np.sum(ramp_m)))
    g_r = boltzmann_activation(cmd, 30.0, -22.0, 6.8)
    # Active current + 0.4 nS passive ohmic leak (R_leak = 2.5 GOhm)
    tr = 0.4 * cmd
    tr[ramp_m] += g_r[ramp_m] * (cmd[ramp_m] - (-80.0))

    res = analyze_voltage_ramp(
        [tr],
        [t],
        FS,
        _command_trials=[cmd],
        _command_units="mV",
        subtract_holding_baseline=False,
        ramp_start_s=0.05,
        ramp_end_s=0.55,
        artifact_blanking_ms=0.5,
        leak_mode="linear_subthreshold",
        leak_v_min_mv=-108.0,
        leak_v_max_mv=-70.0,
        e_rev_mode="fixed_nernst",
        fixed_e_rev_mv=-80.0,
        fit_boltzmann_on_ramp=True,
    )
    assert "error" not in res
    assert res["r_leak_gohm"] == pytest.approx(2.5, rel=0.03)
    assert res["g_max"] == pytest.approx(30.0, rel=0.03)
    assert res["v_half_mv"] == pytest.approx(-22.0, abs=0.6)
    assert res["slope_k_mv"] == pytest.approx(6.8, rel=0.04)


# ---------------------------------------------------------------------------
# 5. Unitary & Pharmacology: Wash-In + Hill, Drift-Immune NSFA, Multi-Level Patch
# ---------------------------------------------------------------------------


def test_wash_in_diary_and_hill_ic50_recovery():
    t = np.arange(0.0, 0.12, 1.0 / FS)
    step_m = (t >= 0.025) & (t <= 0.10)
    concs = [0.0, 0.1, 0.3, 1.0, 3.0, 10.0, 30.0]
    ic50_true, nh_true = 1.2, 1.4
    sweeps = []
    t_starts = []
    epoch_tokens = []
    sw_counter = 1
    for c_val in concs:
        resp_amp = -100.0 - 900.0 / (1.0 + (c_val / ic50_true) ** nh_true) if c_val > 0 else -1000.0
        start_sw = sw_counter
        for _ in range(3):
            tr = np.full_like(t, -15.0)
            tr[step_m] += resp_amp
            sweeps.append(tr)
            t_starts.append(float((sw_counter - 1) * 10.0))
            sw_counter += 1
        epoch_tokens.append(f"{c_val}:{start_sw}-{sw_counter - 1}")

    res = analyze_wash_in_diary_and_hill(
        sweeps,
        [t] * len(sweeps),
        _trial_t_starts_s=t_starts,
        dose_epochs=", ".join(epoch_tokens),
        measure_mode="inward_peak",
    )
    assert res["diary_time_source"] == "recorded_t_starts"
    assert res["ic50_um"] == pytest.approx(ic50_true, rel=0.03)
    assert res["hill_slope"] == pytest.approx(nh_true, rel=0.05)
    assert res["hill_r2"] > 0.999


def test_nonstationary_noise_cancels_rundown_drift_and_single_channel_deadtime():
    rng = np.random.default_rng(123)
    t = np.arange(0.0, 0.12, 1.0 / FS)
    mask = (t >= 0.025) & (t <= 0.11)
    po = 0.85 * np.exp(-(t[mask] - 0.025) / 0.020)
    sweeps = []
    for k in range(180):
        # Inject slow linear baseline drift across sweeps that standard variance would distort,
        # while pairwise-difference variance (Heinemann & Conti, 1992) cancels it cleanly
        open_n = rng.binomial(60, po)
        tr = np.full_like(t, -0.4 * k) + rng.normal(0.0, 0.1, size=t.size)
        tr[mask] += -1.8 * open_n
        sweeps.append(tr)

    res_ns = analyze_nonstationary_noise(
        sweeps, [t] * len(sweeps), artifact_blanking_ms=0.0, patch_voltage_mv=-20.0, fixed_e_rev_mv=70.0
    )
    assert res_ns["unitary_current_pa"] == pytest.approx(-1.8, rel=0.05)
    assert res_ns["unitary_conductance_ps"] == pytest.approx(20.0, rel=0.05)
    assert res_ns["channel_count_n"] == pytest.approx(60.0, rel=0.08)

    # Single-channel patch with brief 1-sample sub-deadtime glitch that must be merged
    t_sc = np.arange(0.0, 1.5, 1.0 / FS)
    states = np.zeros(t_sc.size, dtype=int)
    for k_ev in range(40):
        i0 = 400 + k_ev * 700
        states[i0 : i0 + 180] = 1
    # Inject a 1-sample (50 us) false flicker inside closed region, shorter than
    # t_d = 0.179 / 1000 Hz = 179 us (4 samples)
    states[200] = 1
    sc_wave = 2.5 * states.astype(float) + rng.normal(0.0, 0.12, size=t_sc.size)

    res_sc = analyze_unitary_and_pharmacology(
        [sc_wave],
        [t_sc],
        FS,
        sub_mode="single_channel_patch",
        channel_polarity="outward",
        baseline_start_s=0.0,
        baseline_end_s=0.0,
        response_start_s=0.0,
        response_end_s=1.5,
        filter_cutoff_hz=1000.0,
        patch_voltage_mv=40.0,
        fixed_e_rev_mv=-60.0,
    )
    assert res_sc["unitary_current_pa"] == pytest.approx(2.5, rel=0.03)
    assert res_sc["unitary_conductance_ps"] == pytest.approx(25.0, rel=0.03)
    # Exactly 40 true openings (1-sample glitch at sample 200 absorbed by dead-time filter)
    open_levels = res_sc["_raw_arrays"]["state_level"]
    assert int(np.sum(open_levels == 1)) == 40


# ---------------------------------------------------------------------------
# 6. Global Reference / Blocker Subtraction, NeoAdapter VC Units, Exporters
# ---------------------------------------------------------------------------


def test_reference_subtraction_modes_manifest_and_neo_vc_dac_units(tmp_path):
    ctrl = np.array([10.0, -50.0, -120.0, 5.0])
    ref_trials = [np.array([10.0, -10.0, -20.0, 5.0]), np.array([10.0, -14.0, -24.0, 5.0])]

    diff_k = subtract_reference_trace(ctrl, ref_trials, trial_index=0, mode="sweep_by_sweep")
    np.testing.assert_allclose(diff_k, np.array([0.0, -40.0, -100.0, 0.0]))

    diff_mean = subtract_reference_trace(ctrl, ref_trials, trial_index=0, mode="reference_mean")
    np.testing.assert_allclose(diff_mean, np.array([0.0, -38.0, -98.0, 0.0]))

    pipe = SignalProcessingPipeline()
    pipe.add_step({"type": "reference", "reference_trials": ref_trials, "mode": "sweep_by_sweep"})
    np.testing.assert_allclose(pipe.process(ctrl, FS, trial_index=1), np.array([0.0, -36.0, -96.0, 0.0]))

    # CSV pair manifest resolution + standalone partner filtering
    f_ctrl = tmp_path / "rec01_before.abf"
    f_blk = tmp_path / "rec01_after_ttx.abf"
    f_ctrl.write_text("x", encoding="utf-8")
    f_blk.write_text("x", encoding="utf-8")
    manifest = tmp_path / "pairs.csv"
    manifest.write_text("control_file,reference_file\nrec01_before.abf,rec01_after_ttx.abf\n", encoding="utf-8")

    resolved = resolve_reference_file_path(
        f_ctrl, [f_ctrl, f_blk], control_token="", reference_token="", pair_manifest_csv=str(manifest)
    )
    assert resolved == f_blk.resolve()
    excluded = find_standalone_reference_partners(
        [f_ctrl, f_blk],
        [
            {
                "analysis": "reference_subtraction",
                "params": {"control_token": "", "reference_token": "", "pair_manifest_csv": str(manifest)},
            }
        ],
    )
    assert f_blk.resolve() in excluded and f_ctrl.resolve() not in excluded

    # NeoAdapter._detect_dac_command_units distinguishes VC (mV on pA channel) from CC (pA on mV channel)
    ch_vc = Channel("0", "Im", "pA", FS, [ctrl])
    ch_cc = Channel("1", "Vm", "mV", FS, [ctrl])
    mock_reader_vc = MagicMock()
    mock_reader_vc._axon_info = {"ProtocolSection": {"nExperimentType": 0}}
    targets_vc, units_vc = NeoAdapter._detect_dac_command_units(mock_reader_vc, [ch_vc, ch_cc])
    assert targets_vc == [ch_vc] and units_vc == "mV"

    mock_reader_cc = MagicMock()
    mock_reader_cc._axon_info = {"ProtocolSection": {"nExperimentType": 1}}
    targets_cc, units_cc = NeoAdapter._detect_dac_command_units(mock_reader_cc, [ch_vc, ch_cc])
    assert targets_cc == [ch_cc] and units_cc == "pA"


def test_csv_nwb_exporters_and_methods_generator_for_ion_channels(tmp_path):
    v_steps = np.arange(-80.0, 40.0, 15.0)
    g_true = boltzmann_activation(v_steps, 30.0, -25.0, 6.0)
    sweeps, times, cmds = _make_step_sweeps(v_steps, g_true, e_rev_mv=60.0)

    rec = Recording(source_file=tmp_path / "ion_export_cell.abf")
    rec.sampling_rate = FS
    rec.duration = float(times[0][-1])
    rec.session_start_time_dt = datetime.now(timezone.utc)
    ch = Channel("0", "Im", "pA", FS, sweeps)
    ch.current_data_trials = cmds
    ch.current_units = "mV"
    rec.channels = {"0": ch}
    rec.add_preprocessing_step(
        "reference_subtraction", {"reference_file": "ion_export_ttx.abf", "mode": "sweep_by_sweep"}
    )

    df = BatchAnalysisEngine(max_workers=1).run_batch(
        [rec],
        [{"analysis": "ion_activation", "scope": "channel_set", "params": {"fixed_e_rev_mv": 60.0}}],
    )
    assert len(df) == 1
    rows = df.to_dict("records")

    # 1. CSV summary + <stem>_curves.csv + Prism export
    csv_out = tmp_path / "ion_summary.csv"
    csv_exp = CSVExporter()
    assert csv_exp.export_analysis_results(rows, csv_out)
    curves_csv = tmp_path / "ion_summary_curves.csv"
    assert curves_csv.exists()
    curves_txt = curves_csv.read_text(encoding="utf-8")
    assert "voltage_mv" in curves_txt and "conductance" in curves_txt
    assert csv_exp.export_to_prism_format(rows, csv_out, metric="v_half_mv")

    # 2. NWB 2.x export + pynwb validation + DynamicTables in /processing/analysis and /processing/preprocessing
    nwb_out = tmp_path / "ion_export.nwb"
    meta = {
        "session_description": "Voltage-clamp ion channel validation",
        "identifier": str(uuid.uuid4()),
        "session_start_time": rec.session_start_time_dt,
        "subject_id": "MOUSE_VC_01",
        "species": "Mus musculus",
        "device_name": "Axopatch 200B",
        "device_description": "Patch-clamp amplifier",
    }
    NWBExporter().export(rec, nwb_out, meta, analysis_results=rows)
    assert nwb_out.exists()

    from pynwb import NWBHDF5IO
    from pynwb import validate as pynwb_validate

    with NWBHDF5IO(str(nwb_out), "r") as io:
        errors = pynwb_validate(io=io)
        assert not errors, f"NWB schema validation errors: {errors}"
        nwb_read = io.read()
        assert "analysis" in nwb_read.processing
        ana_mod = nwb_read.processing["analysis"]
        assert "Im_ion_activation" in ana_mod.data_interfaces
        assert "scalar_metrics" in ana_mod.data_interfaces
        assert "preprocessing" in nwb_read.processing
        pre_tbl = nwb_read.processing["preprocessing"].data_interfaces["preprocessing_steps"]
        assert "reference_subtraction" in list(pre_tbl["operation"].data[:])

    # 3. MethodsGenerator primary literature citations
    mg = MethodsGenerator()
    para = mg.generate_methods_paragraph(
        [
            {"name": "ion_activation", "parameters": {"fit_model": "boltzmann_ghk"}},
            {"name": "ion_unitary_pharmacology", "parameters": {"sub_mode": "nonstationary_noise"}},
            {"name": "reference_subtraction", "parameters": {"mode": "sweep_by_sweep"}},
        ]
    )
    assert "Hodgkin & Huxley, 1952" in para
    assert "Goldman, 1943" in para
    assert "Heinemann & Conti, 1992" in para
    assert "Sigworth & Sine, 1987" in para

    # Verify AnalysisRegistry exposes all 5 leaf methods under ion_channels aggregator
    parent_meta = AnalysisRegistry.get_metadata("ion_channels")
    assert set(parent_meta["method_selector"].values()) == {
        "ion_activation",
        "ion_inactivation",
        "ion_dynamic_kinetics",
        "ion_voltage_ramp",
        "ion_unitary_pharmacology",
    }
    assert AnalysisRegistry.get_function("ion_channels")() == {}


def test_models_edge_cases_and_all_step_kinetic_branches():
    from synaptipy.core.analysis.ion_channels.models import (
        compute_r_squared,
        compute_window_current_metrics,
        double_boltzmann_inactivation,
        fit_boltzmann_activation,
        fit_boltzmann_ghk_current,
        fit_boltzmann_inactivation,
        fit_hill_equation,
        fit_nonstationary_parabola,
        fit_step_gating_kinetics,
    )

    assert np.isnan(compute_r_squared(np.array([1.0]), np.array([1.0])))
    assert compute_r_squared(np.array([2.0, 2.0, 2.0]), np.array([2.0, 2.0, 2.0])) == 1.0
    assert compute_r_squared(np.array([2.0, 2.0, 2.0]), np.array([2.0, 3.0, 2.0])) == 0.0

    assert not fit_boltzmann_activation(np.array([-60.0, -40.0]), np.array([1.0, 2.0]))["fit_valid"]
    assert not fit_boltzmann_activation(np.arange(5, dtype=float), np.arange(5, dtype=float), double=True)["fit_valid"]
    assert not fit_boltzmann_ghk_current(np.array([-50.0, -30.0]), np.array([-10.0, -20.0]))["fit_valid"]
    assert not fit_boltzmann_inactivation(np.array([-80.0, -60.0]), np.array([1.0, 0.5]))["fit_valid"]
    assert not fit_boltzmann_inactivation(np.arange(5, dtype=float), np.ones(5), double=True)["fit_valid"]

    v_in = np.linspace(-120.0, 0.0, 20)
    h_dbl = double_boltzmann_inactivation(v_in, 0.65, -75.0, 5.0, -40.0, 7.0, 0.05)
    fit_hd = fit_boltzmann_inactivation(v_in, h_dbl, double=True)
    assert fit_hd["fit_valid"] and fit_hd["r_squared"] > 0.99

    degen_win = compute_window_current_metrics(float("nan"), 6.0, -55.0, 6.0)
    assert np.isnan(degen_win["window_area_mv"])

    # Short / zero-peak traces
    assert np.isnan(fit_step_gating_kinetics(np.arange(4) * 1e-3, np.zeros(4))["tau_act_ms"])
    assert np.isnan(fit_step_gating_kinetics(np.arange(20) * 1e-3, np.zeros(20))["tau_act_ms"])

    # Bi-exponential post-peak inactivation decay
    t_st = np.arange(0.0, 0.080, 1.0 / 20_000.0)
    s_bi = -1000.0 * (0.65 * np.exp(-t_st / 0.004) + 0.30 * np.exp(-t_st / 0.022) + 0.05)
    res_bi = fit_step_gating_kinetics(t_st, s_bi, polarity="inward", kinetic_model="bi_decay")
    assert pytest.approx(res_bi["tau_inact_fast_ms"], rel=0.15) == 4.0
    assert pytest.approx(res_bi["tau_inact_slow_ms"], rel=0.15) == 22.0

    # Mono-exponential post-peak inactivation decay
    s_mono = -800.0 * (0.90 * np.exp(-t_st / 0.009) + 0.10)
    res_mono = fit_step_gating_kinetics(t_st, s_mono, polarity="inward", kinetic_model="mono_decay")
    assert pytest.approx(res_mono["tau_inact_fast_ms"], rel=0.05) == 9.0

    # Non-inactivating delayed-rectifier outward rising step
    s_rise = 500.0 * (1.0 - np.exp(-t_st / 0.006))
    res_rise = fit_step_gating_kinetics(t_st, s_rise, polarity="outward", kinetic_model="mono_decay")
    assert pytest.approx(res_rise["tau_act_ms"], rel=0.05) == 6.0

    assert not fit_hill_equation(np.array([0.0, 1.0]), np.array([100.0, 50.0]))["fit_valid"]
    assert not fit_nonstationary_parabola(np.array([1.0, 1.0, 1.0]), np.array([0.1, 0.1, 0.1]))["fit_valid"]

    # Non-convergence resilience across every nonlinear optimizer in models.py
    from unittest.mock import patch

    v_grid = np.linspace(-90.0, 30.0, 12)
    y_grid = np.linspace(0.0, 10.0, 12)
    with patch("synaptipy.core.analysis.ion_channels.models.curve_fit", side_effect=RuntimeError("no conv")):
        assert not fit_boltzmann_activation(v_grid, y_grid)["fit_valid"]
        assert not fit_boltzmann_activation(v_grid, y_grid, double=True)["fit_valid"]
        assert not fit_boltzmann_ghk_current(v_grid, -y_grid - 1.0)["fit_valid"]
        assert not fit_boltzmann_inactivation(v_grid, y_grid / 10.0)["fit_valid"]
        assert not fit_boltzmann_inactivation(v_grid, y_grid / 10.0, double=True)["fit_valid"]
        assert not fit_hill_equation(np.array([0.0, 1.0, 3.0, 10.0]), np.array([100.0, 70.0, 40.0, 10.0]))["fit_valid"]
        assert not fit_nonstationary_parabola(np.linspace(1.0, 20.0, 8), np.linspace(0.5, 5.0, 8))["fit_valid"]
        assert np.isnan(fit_step_gating_kinetics(t_st, s_bi, kinetic_model="hh_mph")["tau_act_ms"])
        assert np.isnan(fit_step_gating_kinetics(t_st, s_bi, kinetic_model="bi_decay")["tau_inact_fast_ms"])
        assert np.isnan(fit_step_gating_kinetics(t_st, s_rise, polarity="outward")["tau_act_ms"])


def test_conditioning_gating_kinetics_and_unitary_branches():
    from synaptipy.core.analysis.ion_channels.conditioning import (
        apply_pn_subpulse_sweeps,
        apply_subthreshold_linear_leak,
        estimate_reversal_potential,
        extract_window_currents,
        normalize_sweep_lists,
        resolve_command_waveforms,
    )
    from synaptipy.core.analysis.ion_channels.gating import (
        analyze_steady_state_inactivation,
        analyze_step_activation,
        analyze_voltage_ramp,
    )
    from synaptipy.core.analysis.ion_channels.kinetics import (
        _detect_two_pulse_windows_from_cmd,
        analyze_dynamic_kinetics,
    )
    from synaptipy.core.analysis.ion_channels.unitary import (
        analyze_unitary_and_pharmacology,
        parse_dose_epoch_spec,
    )

    # 1-D and 2-D ndarray normalization + ABF epoch reconstruction
    t_1d = np.arange(200) / 10_000.0
    sw_1, tm_1 = normalize_sweep_lists(np.ones(200), t_1d, "nA")
    assert len(sw_1) == 1 and pytest.approx(float(sw_1[0][0])) == 1000.0
    sw_2, tm_2 = normalize_sweep_lists(np.ones((3, 200)), np.tile(t_1d, (3, 1)), "pA")
    assert len(sw_2) == 3 and len(tm_2) == 3

    abf_ep = [
        {
            "nEpochType": 1,
            "fEpochInitLevel": -80.0,
            "fEpochLevelInc": 0.0,
            "lEpochInitDuration": 40,
            "lEpochDurationInc": 0,
        },
        {
            "nEpochType": 1,
            "fEpochInitLevel": -60.0,
            "fEpochLevelInc": 10.0,
            "lEpochInitDuration": 120,
            "lEpochDurationInc": 0,
        },
    ]
    waves_ep, src_ep, _ = resolve_command_waveforms(
        3, tm_2, v_source="auto", abf_epochs=abf_ep, abf_holding_level=-80.0
    )
    assert src_ep == "abf_epochs" and len(waves_ep) == 3

    # Out-of-bounds & abs_peak window extraction + leak / P/N / E_rev warnings
    amps_empty, _, _ = extract_window_currents(sw_1, tm_1, (0.0, 0.001), (5.0, 6.0), measure_mode="abs_peak")
    assert np.isnan(amps_empty[0])
    amps_abs, _, _ = extract_window_currents(
        [np.array([0.0, -5.0, 12.0, -3.0])],
        [np.array([0.0, 0.01, 0.02, 0.03])],
        (0.0, 0.005),
        (0.005, 0.035),
        artifact_blanking_ms=0.0,
        measure_mode="abs_peak",
    )
    assert pytest.approx(float(amps_abs[0])) == 12.0
    assert not apply_subthreshold_linear_leak(np.array([-50.0, -40.0]), np.array([-10.0, -20.0]))["leak_applied"]
    _, pn_warn = apply_pn_subpulse_sweeps(sw_2, pn_sweep_count=4)
    assert "skipped" in pn_warn
    erev_fb, erev_w = estimate_reversal_potential(
        np.array([-60.0, -40.0]), np.array([-100.0, -200.0]), fixed_e_rev_mv=55.0
    )
    assert erev_fb == 55.0 and erev_w

    # Gating: P/N subpulse activation (both valid and skipped), double_boltzmann inactivation, ramp guardrails
    assert "error" in analyze_step_activation(sw_2, tm_2, 10_000.0)
    t_g = np.arange(0.0, 0.12, 1.0 / 10_000.0)
    step_m = (t_g >= 0.025) & (t_g < 0.095)
    pn_sub = [np.where(step_m, 5.0, 0.0) for _ in range(2)]
    v_main = np.arange(-80.0, 50.0, 15.0)
    main_sw = [np.where(step_m, 20.0 + (25.0 / (1.0 + np.exp((-25.0 - v) / 6.0))) * (v - 60.0), 0.0) for v in v_main]
    all_pn_sw = pn_sub + main_sw
    all_pn_cmd = [np.full_like(t_g, -90.0)] * 2 + [np.where(step_m, v, -90.0) for v in v_main]
    act_pn = analyze_step_activation(
        all_pn_sw,
        [t_g] * len(all_pn_sw),
        10_000.0,
        _command_trials=all_pn_cmd,
        _command_units="mV",
        leak_mode="pn_subpulse",
        pn_sub_sweeps=2,
        pn_scale=4.0,
        response_start_s=0.025,
        response_end_s=0.090,
        measure_mode="steady_state_mean",
        e_rev_mode="fixed_nernst",
        fixed_e_rev_mv=60.0,
    )
    assert pytest.approx(act_pn["g_max"], rel=2e-2) == 25.0
    act_pn_skip = analyze_step_activation(
        main_sw[:4],
        [t_g] * 4,
        10_000.0,
        leak_mode="pn_subpulse",
        pn_sub_sweeps=6,
        response_start_s=0.025,
        response_end_s=0.090,
    )
    assert "warnings" in act_pn_skip

    assert "error" in analyze_steady_state_inactivation(sw_2, tm_2, 10_000.0)
    t_in = np.arange(0.0, 0.28, 1.0 / 10_000.0)
    m_test = (t_in >= 0.222) & (t_in < 0.26)
    v_pre = np.linspace(-120.0, -10.0, 10)
    in_sw = [
        np.where(
            m_test, -900.0 * (0.6 / (1.0 + np.exp((v + 75.0) / 5.0)) + 0.4 / (1.0 + np.exp((v + 40.0) / 7.0))), 0.0
        )
        for v in v_pre
    ]
    res_in_dbl = analyze_steady_state_inactivation(
        in_sw,
        [t_in] * len(in_sw),
        10_000.0,
        v_cmd_source="manual",
        prepulse_start_v_mv=-120.0,
        prepulse_step_v_mv=float(v_pre[1] - v_pre[0]),
        fit_model="double_boltzmann",
    )
    assert res_in_dbl["boltzmann_r2"] > 0.99

    assert "error" in analyze_voltage_ramp([], [], 10_000.0)
    assert "error" in analyze_voltage_ramp(sw_1, tm_1, 10_000.0, ramp_start_s=0.5, ramp_end_s=0.1)
    assert "error" in analyze_voltage_ramp(
        sw_1, tm_1, 10_000.0, ramp_start_s=0.0, ramp_end_s=0.0002, artifact_blanking_ms=0.0
    )
    rmp_warn = analyze_voltage_ramp(
        [np.linspace(-50.0, 150.0, 2000)],
        [np.linspace(0.0, 1.2, 2000)],
        2000.0,
        v_cmd_source="manual",
        ramp_v_start_mv=-40.0,
        ramp_v_end_mv=60.0,
        leak_mode="linear_subthreshold",
        leak_v_min_mv=-110.0,
        leak_v_max_mv=-80.0,
    )
    assert "warnings" in rmp_warn

    # Kinetics: command detection edge cases, bi_exp manual recovery, intra-sweep use-dependence
    assert _detect_two_pulse_windows_from_cmd(np.zeros(10), np.zeros(10)) is None
    assert _detect_two_pulse_windows_from_cmd(np.zeros(100), np.linspace(0, 1, 100)) is None
    one_pulse_cmd = np.where((t_g >= 0.03) & (t_g < 0.06), 10.0, -80.0)
    assert _detect_two_pulse_windows_from_cmd(one_pulse_cmd, t_g) is None

    assert "error" in analyze_dynamic_kinetics([], [], 10_000.0)
    assert "error" in analyze_dynamic_kinetics(sw_2, tm_2, 10_000.0, protocol_mode="tail_currents")
    assert "error" in analyze_dynamic_kinetics(
        [np.zeros(200)] * 4,
        [t_1d] * 4,
        10_000.0,
        protocol_mode="tail_currents",
        tail_start_s=0.005,
        tail_end_s=0.015,
    )
    assert "error" in analyze_dynamic_kinetics(
        [np.zeros(200)] * 4,
        [t_1d] * 4,
        10_000.0,
        protocol_mode="tail_currents",
        tail_start_s=0.5,
        tail_end_s=0.6,
    )
    tail_warn_fit = analyze_dynamic_kinetics(
        [np.where(t_1d >= 0.010, -10.0 * (i + 1) * np.exp(-(t_1d - 0.010) / 0.003), 0.0) for i in range(4)],
        [t_1d] * 4,
        10_000.0,
        protocol_mode="tail_currents",
        tail_mode="constant_tail_gv",
        response_start_s=0.002,
        response_end_s=0.010,
        tail_start_s=0.010,
        tail_end_s=0.019,
        fit_v_min_mv=100.0,
        fit_v_max_mv=120.0,
    )
    assert "warnings" in tail_warn_fit
    assert "error" in analyze_dynamic_kinetics(
        [np.zeros(200)] * 4, [t_1d] * 4, 10_000.0, protocol_mode="recovery_inactivation"
    )
    assert "error" in analyze_dynamic_kinetics(sw_2, tm_2, 10_000.0, protocol_mode="recovery_inactivation")
    t_rec = np.arange(0.0, 0.35, 1.0 / 10_000.0)
    rec_bi_sw = []
    for idx_r in range(8):
        dt_ms = 3.0 + idx_r * 18.0
        p1_m = (t_rec >= 0.025) & (t_rec < 0.085)
        p2_on = 0.085 + dt_ms * 1e-3
        p2_m = (t_rec >= p2_on) & (t_rec < p2_on + 0.025)
        frac = 1.0 - 0.6 * np.exp(-dt_ms / 8.0) - 0.4 * np.exp(-dt_ms / 45.0)
        tr = np.zeros_like(t_rec)
        tr[p1_m], tr[p2_m] = 600.0, 600.0 * frac
        rec_bi_sw.append(tr)
    res_rec_bi = analyze_dynamic_kinetics(
        rec_bi_sw,
        [t_rec] * 8,
        10_000.0,
        protocol_mode="recovery_inactivation",
        auto_track_pulses=False,
        pulse1_start_s=0.025,
        pulse1_duration_s=0.060,
        pulse2_duration_s=0.025,
        initial_delta_t_ms=3.0,
        step_delta_t_ms=18.0,
        measure_mode="outward_peak",
        recovery_fit_model="bi_exp",
    )
    assert res_rec_bi["pulse_tracking_source"] == "manual_schedule"
    assert np.isfinite(res_rec_bi["tau_recovery_fast_ms"])

    t_tr = np.arange(0.0, 0.70, 1.0 / 10_000.0)
    intra_tr = np.zeros_like(t_tr)
    for p_i in range(6):
        ps = 0.05 + p_i * 0.10
        intra_tr[(t_tr >= ps) & (t_tr < ps + 0.02)] = -500.0 * (0.5 + 0.5 * np.exp(-p_i / 2.0))
    res_intra = analyze_dynamic_kinetics(
        [intra_tr],
        [t_tr],
        10_000.0,
        protocol_mode="use_dependence",
        train_layout="intra_sweep_train",
        train_start_s=0.05,
        train_freq_hz=10.0,
        train_pulse_dur_s=0.02,
        train_pulse_count=6,
        measure_mode="abs_peak",
    )
    assert res_intra["pulse_count_analyzed"] == 6
    assert "error" in analyze_dynamic_kinetics([np.zeros_like(t_tr)], [t_tr], 10_000.0, protocol_mode="use_dependence")

    # Unitary & Pharmacology guardrails and multi-level outward single-channel patch
    epochs = parse_dose_epoch_spec("0:1+2, 1:3-4, invalid_tok, bad:1-2, 3:xyz", 5)
    assert epochs == [(0.0, [0, 1]), (1.0, [2, 3])]
    assert "error" in analyze_unitary_and_pharmacology([], [], 10_000.0)
    assert "error" in analyze_unitary_and_pharmacology(sw_1, tm_1, 10_000.0, sub_mode="wash_in_diary_hill")
    diary_warn = analyze_unitary_and_pharmacology(
        [np.full(200, -100.0), np.full(200, -80.0)],
        [t_1d, t_1d],
        10_000.0,
        sub_mode="wash_in_diary_hill",
        response_start_s=0.005,
        response_end_s=0.018,
        dose_epochs="0:1, 1:2",
        _trial_t_starts_s=[0.0, 10.0],
    )
    assert diary_warn["diary_time_source"] == "recorded_t_starts" and "warnings" in diary_warn

    assert "error" in analyze_unitary_and_pharmacology(sw_2, tm_2, 10_000.0, sub_mode="nonstationary_noise")
    assert "error" in analyze_unitary_and_pharmacology(
        [np.ones(200)] * 5,
        [t_1d] * 5,
        10_000.0,
        sub_mode="nonstationary_noise",
        response_start_s=0.001,
        response_end_s=0.002,
    )
    assert "error" in analyze_unitary_and_pharmacology(
        [np.ones(200)] * 5,
        [t_1d] * 5,
        10_000.0,
        sub_mode="nonstationary_noise",
        response_start_s=0.002,
        response_end_s=0.018,
        artifact_blanking_ms=0.0,
    )
    assert "error" in analyze_unitary_and_pharmacology(
        [np.ones(30)],
        [np.arange(30) / 10_000.0],
        10_000.0,
        sub_mode="single_channel_patch",
        response_end_s=0.0,
    )
    assert "error" in analyze_unitary_and_pharmacology(
        sw_1,
        tm_1,
        10_000.0,
        sub_mode="single_channel_patch",
        response_start_s=5.0,
        response_end_s=6.0,
    )
    rng = np.random.default_rng(99)
    t_out = np.arange(2000) / 10_000.0
    lvls = rng.choice([0.0, 2.0, 4.0], size=2000, p=[0.5, 0.35, 0.15])
    sc_out = analyze_unitary_and_pharmacology(
        [lvls + rng.normal(0.0, 0.12, size=2000)],
        [t_out],
        10_000.0,
        sub_mode="single_channel_patch",
        response_end_s=0.0,
        channel_polarity="outward",
        max_open_levels=2,
    )
    assert sc_out["unitary_current_pa"] > 1.0


def test_all_registered_preprocessors_and_nwb_multisweep_roundtrip(tmp_path, qtbot):
    from synaptipy.application.gui.dialogs.protocol_map_dialog import ProtocolMapDialog
    from synaptipy.core.analysis.preprocessing import (
        find_standalone_reference_partners,
        resolve_reference_file_path,
        run_bandpass_processor,
        run_baseline_subtraction_processor,
        run_comb_processor,
        run_detrend_processor,
        run_highpass_processor,
        run_lowpass_processor,
        run_notch_processor,
        run_reference_subtraction_processor,
        subtract_reference_trace,
    )
    from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
    from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

    fs = 10_000.0
    t = np.arange(1000) / fs
    sig = 5.0 + 0.5 * t + np.sin(2.0 * np.pi * 20.0 * t) + 0.3 * np.sin(2.0 * np.pi * 50.0 * t)

    # Exercise all 8 registered preprocessors and edge branches
    assert np.allclose(run_baseline_subtraction_processor(sig, t, fs, method="none"), sig)
    assert np.allclose(run_baseline_subtraction_processor(sig, t, fs, method="constant", offset_value=5.0), sig - 5.0)
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="linear")).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="region", start_t=0.0, end_t=0.02)).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="mode", start_t=0.0, end_t=0.02)).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="median", start_t=0.0, end_t=0.02)).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="mode", start_t=5.0, end_t=6.0)).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="median", start_t=5.0, end_t=6.0)).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="mode")).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="median")).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="mean", start_t=0.0, end_t=0.02)).all()
    assert np.isfinite(run_baseline_subtraction_processor(sig, t, fs, method="mean")).all()

    assert np.isfinite(run_lowpass_processor(sig, t, fs, cutoff=500.0)).all()
    assert np.isfinite(run_highpass_processor(sig, t, fs, cutoff=2.0)).all()
    assert np.isfinite(run_bandpass_processor(sig, t, fs, low_cut=2.0, high_cut=500.0)).all()
    assert np.isfinite(run_notch_processor(sig, t, fs, freq=50.0, q_factor=30.0)).all()
    assert np.isfinite(run_comb_processor(sig, t, fs, freq=50.0, q_factor=30.0, max_harmonics=3)).all()
    assert np.isfinite(run_detrend_processor(sig, t, fs, method="linear")).all()
    assert np.isfinite(run_detrend_processor(sig, t, fs, method="constant")).all()

    # Reference subtraction edge cases & manifest/explicit/folder resolution
    assert subtract_reference_trace(np.array([]), [sig]).size == 0
    assert np.allclose(subtract_reference_trace(sig, []), sig)
    short_ref = subtract_reference_trace(np.ones(10), [np.full(6, 0.5)], mode="reference_mean")
    assert pytest.approx(float(short_ref[0])) == 0.5 and pytest.approx(float(short_ref[-1])) == 1.0
    assert np.allclose(run_reference_subtraction_processor(sig, t, fs), sig)

    ctrl_f = tmp_path / "cellA_ctrl.abf"
    blk_f = tmp_path / "cellA_ttx.abf"
    ctrl_f.write_bytes(b"ctrl")
    blk_f.write_bytes(b"ttx")
    assert resolve_reference_file_path(ctrl_f, explicit_reference_file=str(blk_f)) == blk_f.resolve()
    assert resolve_reference_file_path(ctrl_f, None, control_token="_ctrl", reference_token="_ttx") == blk_f.resolve()
    assert resolve_reference_file_path(ctrl_f, pair_manifest_csv=str(tmp_path / "missing.csv")) is None
    assert find_standalone_reference_partners([ctrl_f], [{"analysis": "reference_subtraction"}]) == set()

    # NWB multi-sweep voltage-clamp round-trip through NeoAdapter
    v_steps = np.array([-80.0, -50.0, -20.0, 10.0, 40.0])
    sweeps, times, cmds = _make_step_sweeps(v_steps, boltzmann_activation(v_steps, 20.0, -25.0, 6.0), e_rev_mv=60.0)
    nwb_rt = tmp_path / "vc_roundtrip.nwb"
    rec_src = Recording(source_file=nwb_rt)
    rec_src.sampling_rate = FS
    ch_src = Channel("0", "Im_VC", "pA", FS, sweeps)
    ch_src.current_data_trials = cmds
    ch_src.current_units = "mV"
    rec_src.channels = {"0": ch_src}
    NWBExporter().export(
        rec_src,
        nwb_rt,
        {
            "session_description": "VC multi-sweep roundtrip",
            "identifier": str(uuid.uuid4()),
            "session_start_time": datetime.now(timezone.utc),
            "subject_id": "mouse_rt",
            "device_description": "Patch-clamp amplifier",
        },
    )
    rec_loaded = NeoAdapter().read_recording(nwb_rt)
    assert len(rec_loaded.channels) == 2
    ch_loaded = rec_loaded.channels["0"]
    assert ch_loaded.name == "Im_VC" and ch_loaded.num_trials == 5
    assert len(ch_loaded.current_data_trials) == 5 and ch_loaded.current_units == "mV"
    assert pytest.approx(float(np.max(ch_loaded.current_data_trials[-1])), abs=0.1) == 40.0

    # ProtocolMapDialog voltage_step manual steps, detected evidence selection, validation, and row removal
    from unittest.mock import patch

    from PySide6 import QtWidgets

    rec_loaded.protocol_map.add(
        ProtocolAssignment(
            protocol_family="recorded_evidence",
            trial_indices=(0, 1, 2),
            label="Detected VC command",
            source=ProtocolSource.RECORDED,
            parameters={"auto_detected": True},
            is_analysis_segment=False,
        )
    )
    dlg = ProtocolMapDialog(rec_loaded, current_trial=0)
    qtbot.addWidget(dlg)
    assert dlg.detected_evidence.count() >= 2
    dlg.detected_evidence.setCurrentIndex(dlg.detected_evidence.count() - 1)
    assert dlg.label.text() == "Detected VC command"
    dlg.detected_evidence.setCurrentIndex(0)
    with patch.object(QtWidgets.QMessageBox, "warning", return_value=QtWidgets.QMessageBox.StandardButton.Ok):
        dlg.trials.setText("4-2")
        dlg._add()
        dlg.trials.setText("99")
        dlg._add()
        dlg.trials.setText("1, , 2")
        dlg.start.setValue(0.1)
        dlg.end.setValue(0.0)
        dlg._add()
    dlg.start.setValue(0.0)
    dlg.end.setValue(0.0)
    dlg.family.setCurrentText("voltage_step")
    dlg.trials.setText("1-5")
    dlg.manual_steps.setChecked(True)
    dlg.verified.setChecked(True)
    dlg._add()
    added = [a for a in rec_loaded.protocol_map.assignments if a.protocol_family == "voltage_step"]
    assert len(added) == 1 and added[0].parameters.get("voltage_steps") == "manual"
    before_cnt = len(rec_loaded.protocol_map.assignments)
    dlg.table.clearSelection()
    dlg.table.setCurrentCell(-1, -1)
    dlg._remove()
    dlg.table.selectRow(0)
    dlg._remove()
    assert len(rec_loaded.protocol_map.assignments) == before_cnt - 1
