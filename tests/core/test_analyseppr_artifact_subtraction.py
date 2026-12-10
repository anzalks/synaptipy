# tests/core/test_analyseppr_artifact_subtraction.py
# -*- coding: utf-8 -*-
"""
Mathematical and end-to-end equivalence tests for the AnalysePPR stimulus-artefact
subtraction and wavelet-variance onset solvers.
"""

import numpy as np

from synaptipy.core.analysis.evoked_responses import (
    run_opto_sync_wrapper,
    run_ppr_wrapper,
    run_stimulus_train_stp_wrapper,
)
from synaptipy.core.analysis.synaptic_events import (
    run_event_detection_template_wrapper,
    run_event_detection_threshold_wrapper,
)
from synaptipy.core.artifact_subtraction import (
    SYM4_HI_D,
    SYM4_LO_D,
    calibrate_sampling_dt_from_artifacts,
    evaluate_exp2,
    find_onset_with_wavelet,
    fit_exp2_tukey_bisquare,
    interpolate_to_spline,
    matlab_movmedian,
    prominence_local_minima,
    subtract_stimulus_artifacts_analyseppr,
    sym4_appcoef,
    sym4_wavedec,
)
from synaptipy.core.processing_pipeline import SignalProcessingPipeline, apply_trace_corrections


def _synthetic_biphasic_artifact(t_rel_s: np.ndarray, scale: float = 1.0, polarity: int = -1) -> np.ndarray:
    """Realistic biphasic electrical stimulus artefact (+fast spike followed by slow bi-exp capacitive tail)."""
    out = np.zeros_like(t_rel_s, dtype=np.float64)
    pos = t_rel_s >= -0.00015
    tr = t_rel_s[pos]
    # Fast biphasic spike (~0.25 ms)
    fast = 340.0 * np.exp(-((tr - 0.00005) ** 2) / (2.0 * (0.00006**2))) - 95.0 * np.exp(
        -((tr - 0.00022) ** 2) / (2.0 * (0.00008**2))
    )
    # Slow two-component capacitive tail decaying over ~25 ms
    tail_mask = tr >= 0.00020
    t_tail = np.maximum(0.0, tr - 0.00020)
    slow = np.where(tail_mask, -48.0 * np.exp(-t_tail / 0.0018) - 16.0 * np.exp(-t_tail / 0.0140), 0.0)
    wave = scale * (fast + slow)
    if polarity == 1:
        wave = -wave
    out[pos] = wave
    return out


def _synthetic_epsc(t_rel_s: np.ndarray, onset_s: float, amp_pa: float, tau_r: float = 0.0006, tau_d: float = 0.0045):
    """Bi-exponential inward EPSC starting at ``onset_s`` with peak amplitude ``-abs(amp_pa)``."""
    out = np.zeros_like(t_rel_s, dtype=np.float64)
    active = t_rel_s >= onset_s
    dt = t_rel_s[active] - onset_s
    raw = np.exp(-dt / tau_d) - np.exp(-dt / tau_r)
    pk = float(np.max(raw)) if raw.size > 0 and float(np.max(raw)) > 0 else 1.0
    out[active] = -abs(float(amp_pa)) * (raw / pk)
    return out


def test_sym4_filter_bank_orthogonality_vanishing_moments_and_perfect_reconstruction():
    """Verify exact IEEE Symlet-4 filter bank orthogonality, 4 vanishing moments, and 5-level reconstruction."""
    assert np.isclose(np.dot(SYM4_LO_D, SYM4_LO_D), 1.0, atol=1e-14)
    assert np.isclose(np.dot(SYM4_HI_D, SYM4_HI_D), 1.0, atol=1e-14)
    assert np.isclose(np.sum(SYM4_LO_D), np.sqrt(2.0), atol=1e-14)
    assert np.isclose(np.dot(SYM4_LO_D, SYM4_HI_D), 0.0, atol=1e-14)

    # Shift orthogonality <h[n], h[n - 2m]> = 0 for m = 1, 2, 3
    for shift in (2, 4, 6):
        assert np.isclose(np.dot(SYM4_LO_D[:-shift], SYM4_LO_D[shift:]), 0.0, atol=1e-14)

    # All 4 vanishing moments on high-pass wavelet filter (p = 0, 1, 2, 3)
    k = np.arange(8, dtype=np.float64)
    for p in range(4):
        assert abs(float(np.sum((k**p) * SYM4_HI_D))) < 1e-10

    # 5-level wavedec -> appcoef(scale=0) exact signal reconstruction
    rng = np.random.default_rng(42)
    sig = np.sin(np.linspace(0.0, 6.0 * np.pi, 517)) + 0.25 * rng.standard_normal(517)
    coeffs, lengths = sym4_wavedec(sig, level=5)
    rec0 = sym4_appcoef(coeffs, lengths, scale=0)
    assert rec0.shape == sig.shape
    assert np.max(np.abs(rec0 - sig)) < 1e-12


def test_interpolate_to_spline_exact_cubic_reproduction():
    """Not-a-knot cubic spline resampling reproduces an exact cubic polynomial to machine precision."""
    x = np.linspace(0.0, 1.0, 50)
    cubic_fn = lambda u: 2.5 * (u**3) - 1.8 * (u**2) + 0.7 * u - 4.2  # noqa: E731
    y = cubic_fn(x)

    y_up = interpolate_to_spline(y, 500)
    x_up = np.linspace(0.0, 1.0, 500)
    assert np.max(np.abs(y_up - cubic_fn(x_up))) < 1e-12

    mat = np.vstack([y, -2.0 * y])
    mat_up = interpolate_to_spline(mat, 500)
    assert mat_up.shape == (2, 500)
    assert np.max(np.abs(mat_up[1] - (-2.0 * cubic_fn(x_up)))) < 1e-12


def test_find_onset_with_wavelet_primary_and_fallback_paths():
    """Verify sym4 wavelet onset detection on both high-SNR (>3*std) and low-SNR (20% rise fallback) curves."""
    rng = np.random.default_rng(7)
    n_up = 5000  # 50 ms at 10 kHz * 10x upsampling
    t = np.arange(n_up, dtype=np.float64)

    # Primary >3*std path: pre-minloc artefact bump at 0..80, biological variance rising at 180
    var_curve = 0.05 * np.abs(rng.standard_normal(n_up))
    var_curve[20:70] += 8.0  # residual fast artefact before minloc=90
    ev_env = np.where(t >= 180, 15.0 * (np.exp(-(t - 180) / 600.0) - np.exp(-(t - 180) / 90.0)), 0.0)
    var_curve += np.maximum(0.0, ev_env)

    onset_idx = find_onset_with_wavelet(var_curve, scale=3, minloc=90, smoothing_win=30)
    assert 90 <= onset_idx <= 260

    # Fallback 20%-rise path: broad sustained plateau where 3 * global_std exceeds peak
    broad = np.where(t >= 150, 4.0, 0.0)
    onset_fb = find_onset_with_wavelet(broad, scale=3, minloc=60, smoothing_win=15)
    assert 60 <= onset_fb <= 220

    # Verify shrinking-edge movmedian matches MATLAB window semantics
    mm = matlab_movmedian(np.array([10.0, 2.0, 3.0, 100.0, 4.0]), 3)
    assert np.allclose(mm, [6.0, 3.0, 3.0, 4.0, 52.0])
    mins = prominence_local_minima(np.array([0.0, 5.0, -8.0, 1.0, -2.0, 3.0, -12.0, 0.0]), max_num_extrema=2)
    assert list(mins) == [2, 6]


def test_fit_exp2_tukey_bisquare_rejects_synaptic_outliers_and_recovers_tail():
    """IRLS leverage-adjusted Tukey bisquare bounded exp2 solver ignores biological outlier bursts."""
    t = np.arange(1, 2501, dtype=np.float64)
    true_params = {"a": -44.0, "b": -1.0 / 160.0, "c": -14.0, "d": -1.0 / 1400.0}
    y_true = evaluate_exp2(true_params, t)

    rng = np.random.default_rng(123)
    y_noisy = y_true + 0.08 * rng.standard_normal(t.size)
    # Contaminate 12% of points with a huge -90 pA biological EPSC outlier deflection
    y_noisy[250:550] -= 90.0 * np.sin(np.linspace(0.0, np.pi, 300))

    fitted = fit_exp2_tukey_bisquare(t, y_noisy, upper=(0.0, 0.0, 0.0, 0.0))
    assert fitted["a"] <= 0.0 and fitted["b"] <= 0.0
    assert fitted["c"] <= 0.0 and fitted["d"] <= 0.0

    y_hat = evaluate_exp2(fitted, t)
    rmse = float(np.sqrt(np.mean((y_hat - y_true) ** 2)))
    assert rmse < 0.6, f"Expected robust bisquare RMSE < 0.6 pA despite -90 pA EPSC contamination, got {rmse:.3f}"


def test_analyseppr_end_to_end_multisweep_train_recovers_amplitudes_ppr_and_rescaling():
    """Full AnalysePPR pipeline recovers true EPSC amplitudes, PPR, and access-resistance drift on 20 Hz trains."""
    rng = np.random.default_rng(2026)
    fs = 20_000.0
    n_samples = int(0.45 * fs)  # 450 ms
    time = np.arange(n_samples, dtype=np.float64) / fs
    stim_onsets = np.array([0.05 + k * 0.05 for k in range(5)], dtype=np.float64)  # 5 pulses at 20 Hz
    holding_pa = -35.0

    n_sweeps = 10
    true_scales = np.linspace(1.00, 0.80, n_sweeps)  # 20% access-resistance drift across sweeps
    mean_amps = np.array([60.0, 87.0, 78.0, 70.0, 65.0])  # True PPR R2/R1 = 1.45

    raw_sweeps = np.zeros((n_sweeps, n_samples), dtype=np.float64)
    pure_bio_sweeps = np.full((n_sweeps, n_samples), holding_pa, dtype=np.float64)

    for sw in range(n_sweeps):
        bio = np.full(n_samples, holding_pa, dtype=np.float64) + 0.35 * rng.standard_normal(n_samples)
        art = np.zeros(n_samples, dtype=np.float64)
        for p_i, t_on in enumerate(stim_onsets):
            amp_trial = max(15.0, mean_amps[p_i] * (1.0 + 0.22 * rng.standard_normal()))
            # Monosynaptic EPSC starts 1.6 ms after stimulus peak — right on top of the -38 pA capacitive tail!
            bio += _synthetic_epsc(time - t_on, onset_s=0.0016, amp_pa=amp_trial)
            art += _synthetic_biphasic_artifact(time - t_on, scale=true_scales[sw], polarity=-1)
        pure_bio_sweeps[sw] = bio
        raw_sweeps[sw] = bio + art

    # Test DT calibration helper
    cal = calibrate_sampling_dt_from_artifacts(np.nanmedian(raw_sweeps - holding_pa, axis=0), 1.0 / fs, 0.05, 20.0, 5)
    assert abs(cal["correction_pct"]) < 1.0

    out = subtract_stimulus_artifacts_analyseppr(
        data=raw_sweeps,
        time=time,
        sampling_rate=fs,
        stim_onsets_s=stim_onsets,
        upsampling=10,
        artefact_polarity="auto",
        pass2_correction=True,
    )
    assert out["applied"] is True
    corr = out["corrected_data"]
    diag = out["diagnostics"]
    assert diag["polarity"] == -1
    assert 0.5 <= diag["event_onset_ms_from_peak"] <= 3.5

    # Check relative access-resistance rescaling recovery across sweeps
    est_scales = diag["rescaling_per_sweep"] / diag["rescaling_per_sweep"][0]
    assert np.max(np.abs(est_scales - true_scales)) < 0.06

    # Check EPSC peak recovery across all pulses & sweeps compared to pure biological ground truth
    err_with_analyseppr = []
    err_without_subtraction = []
    for sw in range(n_sweeps):
        for t_on in stim_onsets:
            win = (time >= t_on + 0.0012) & (time <= t_on + 0.015)
            true_pk = float(np.min(pure_bio_sweeps[sw, win]) - holding_pa)
            corr_pk = float(np.min(corr[sw, win]) - holding_pa)
            raw_pk = float(np.min(raw_sweeps[sw, win]) - holding_pa)
            err_with_analyseppr.append(abs(corr_pk - true_pk))
            err_without_subtraction.append(abs(raw_pk - true_pk))

    assert float(np.median(err_with_analyseppr)) < 3.0
    assert float(np.median(err_without_subtraction)) > 15.0


def test_wrappers_and_pipeline_integration_with_analyseppr():
    """Verify PPR, STP, Evoked, Event Detection, and Processing Pipeline wrappers run AnalysePPR cleanly."""
    rng = np.random.default_rng(99)
    fs = 20_000.0
    n_samples = int(0.30 * fs)
    time = np.arange(n_samples, dtype=np.float64) / fs
    onsets = np.array([0.05, 0.10, 0.15], dtype=np.float64)

    ens = np.zeros((6, n_samples), dtype=np.float64)
    for sw in range(6):
        tr = 0.25 * rng.standard_normal(n_samples)
        for p_i, t_on in enumerate(onsets):
            amp = (50.0 * (1.4 if p_i == 1 else 1.1)) * (1.0 + 0.2 * rng.standard_normal())
            tr += _synthetic_epsc(time - t_on, onset_s=0.0015, amp_pa=amp)
            tr += _synthetic_biphasic_artifact(time - t_on, scale=1.0, polarity=-1)
        ens[sw] = tr

    sweep0 = ens[0]

    # 1. Paired-Pulse Ratio wrapper
    ppr_res = run_ppr_wrapper(
        sweep0,
        time,
        fs,
        use_ttl=False,
        n_pulses=2,
        stim1_onset_s=0.05,
        stim2_onset_s=0.10,
        polarity="negative",
        reject_artifacts=True,
        artifact_rejection_method="AnalysePPR + Pass-2 Residual",
        _ensemble_traces=ens,
    )
    assert ppr_res["metrics"]["ppr_error"] is None
    assert ppr_res["metrics"]["artifact_method_applied"] == "analyseppr_pass2"
    assert ppr_res["metrics"]["artifact_mask"] is not None
    assert ppr_res["metrics"]["_artifact_cleaned_trace"] is not None

    # 2. Stimulus Train (STP) wrapper
    stp_res = run_stimulus_train_stp_wrapper(
        sweep0,
        time,
        fs,
        use_ttl=False,
        stim_start_s=0.05,
        stim_frequency_hz=20.0,
        n_pulses=3,
        polarity="negative",
        reject_artifacts=True,
        _ensemble_traces=ens,
    )
    assert stp_res["metrics"]["artifact_method_applied"] == "analyseppr"
    assert stp_res["metrics"]["valid_pulse_count"] == 3

    # 3. Evoked wrapper
    ev_res = run_opto_sync_wrapper(
        sweep0,
        time,
        fs,
        use_ttl=False,
        stim_start_s=0.05,
        stim_frequency_hz=20.0,
        n_pulses=3,
        event_detection_type="Window Peak",
        response_polarity="min",
        reject_artifacts=True,
        _ensemble_traces=ens,
    )
    assert ev_res["metrics"]["artifact_method_applied"] == "analyseppr"
    assert ev_res["metrics"]["event_count"] == 3

    # 4. Event Detection (Threshold & Template) with auto-detected stimulus artefacts
    th_res = run_event_detection_threshold_wrapper(
        sweep0,
        time,
        fs,
        threshold=15.0,
        direction="negative",
        reject_artifacts=True,
        _ensemble_traces=ens,
    )
    assert th_res["metrics"]["artifact_method_applied"] == "analyseppr"
    assert th_res["metrics"]["event_count"] == 3

    tp_res = run_event_detection_template_wrapper(
        sweep0,
        time,
        fs,
        threshold_sd=4.0,
        direction="negative",
        reject_artifacts=True,
        _ensemble_traces=ens,
    )
    assert tp_res["metrics"]["artifact_method_applied"] == "analyseppr"
    assert tp_res["metrics"]["event_count"] >= 3

    # 5. SignalProcessingPipeline & apply_trace_corrections
    pipe = SignalProcessingPipeline()
    pipe.add_step({"type": "artifact", "method": "analyseppr_pass2", "stim_onsets_s": onsets, "ensemble_traces": ens})
    cleaned_pipe = pipe.process(sweep0, fs, time_vector=time)
    assert float(np.max(np.abs(cleaned_pipe))) < 120.0  # +340 pA fast artefact spike removed

    cleaned_corr = apply_trace_corrections(
        sweep0,
        time,
        fs,
        artifact_interp_steps=[{"method": "analyseppr", "stim_onsets_s": onsets, "ensemble_traces": ens}],
    )
    assert float(np.max(np.abs(cleaned_corr))) < 120.0
