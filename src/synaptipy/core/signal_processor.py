"""
Signal processing utilities for Synaptipy.

Includes zero-phase digital filtering (Butterworth, Bessel, Gaussian, notch,
and harmonic comb topologies), baseline conditioning, stimulus-artifact
blanking, and trace quality assessment.

References
----------
- Butterworth, S. (1930). Wireless Engineer, 7, 536-541.
- Thomson, W. E. (1949). Proc. IEE Part III, 96(44), 487-490. doi:10.1049/pi-3.1949.0101
- Welch, P. D. (1967). IEEE Trans. Audio Electroacoust., 15(2), 70-73. doi:10.1109/TAU.1967.1161901
- Colquhoun, D., & Sigworth, F. J. (1995). In Single-Channel Recording (2nd ed., Ch. 19, pp. 483-587).
  Springer. doi:10.1007/978-1-4419-1229-9_19
- Gustafsson, F. (1996). IEEE Trans. Signal Process., 44(4), 988-992. doi:10.1109/78.492552
- Widmann, A., Schroger, E., & Maess, B. (2015). J. Neurosci. Methods, 250, 34-46.
  doi:10.1016/j.jneumeth.2014.08.002
"""

import builtins
import logging
import sys
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from synaptipy.core.constants import BASELINE_DRIFT_THRESHOLD_MV

_ORIG_BUILTIN_IMPORT = builtins.__import__
_CACHED_SCIPY_SIGNAL: Any = None
_CACHED_SCIPY_STATS: Any = None


def _get_scipy() -> Tuple[Any, Any, bool]:
    """Return cached ``(scipy.signal, scipy.stats, has_scipy)`` while honoring ``sys.modules`` and import mocks."""
    global _CACHED_SCIPY_SIGNAL, _CACHED_SCIPY_STATS
    if builtins.__import__ is _ORIG_BUILTIN_IMPORT:
        sig_mod = sys.modules.get("scipy.signal")
        st_mod = sys.modules.get("scipy.stats")
        if (
            _CACHED_SCIPY_SIGNAL is not None
            and _CACHED_SCIPY_STATS is not None
            and sig_mod is _CACHED_SCIPY_SIGNAL
            and st_mod is _CACHED_SCIPY_STATS
        ):
            return _CACHED_SCIPY_SIGNAL, _CACHED_SCIPY_STATS, True
    try:
        import scipy.signal as sig
        import scipy.stats as st

        if builtins.__import__ is _ORIG_BUILTIN_IMPORT:
            _CACHED_SCIPY_SIGNAL = sig
            _CACHED_SCIPY_STATS = st
        return sig, st, True
    except ImportError:
        return None, None, False


log = logging.getLogger(__name__)


def validate_sampling_rate(fs: float, warn_low_rate: bool = True) -> bool:
    """
    Validate sampling rate and warn if suspiciously low.

    Args:
        fs: Sampling rate in Hz.
        warn_low_rate: Emit the <100 Hz kHz-vs-Hz warning (default True for electrical channels).

    Returns:
        True if valid (positive), False otherwise.
    """
    if fs <= 0:
        log.error("Sampling rate must be positive, got %s", fs)
        return False
    if warn_low_rate and fs < 100:
        log.warning("Sampling rate is suspiciously low (<100 Hz). Are you using kHz instead of Hz?")
    return True


def check_trace_quality(data: np.ndarray, sampling_rate: float) -> Dict[str, Any]:  # noqa: C901
    """
    Assess the quality of a recording trace.

    Checks for:
    - Signal-to-Noise Ratio (SNR) estimation
    - Baseline Drift
    - 50/60Hz Line Noise contamination

    Args:
        data: 1D numpy array of the signal (e.g., voltage in mV or current in pA).
        sampling_rate: Sampling rate in Hz.

    Returns:
        Dictionary containing quality metrics and flags.
    """
    if data is None or len(data) == 0:
        return {"is_good": False, "error": "Empty data"}
    if sampling_rate <= 0:
        return {"is_good": False, "error": f"Invalid sampling rate: {sampling_rate}"}

    data = np.ascontiguousarray(data, dtype=np.float64)
    if not np.all(np.isfinite(data)):
        return {
            "is_good": False,
            "error": "Data contains NaN or Inf values",
            "warnings": ["Trace contains non-finite (NaN/Inf) samples"],
            "metrics": {},
        }

    results = {"is_good": True, "warnings": [], "metrics": {}}

    try:
        signal, stats, has_scipy = _get_scipy()
        if not has_scipy:
            results["warnings"].append("Scipy not installed. Detailed quality metrics unavailable.")
            return results

        # 1. Baseline Drift (Linear Trend) & Detrended RMS Noise
        # Fit a line to the data to estimate drift and evaluate residual noise
        x = np.arange(len(data))
        slope, intercept, r_value, p_value, std_err = stats.linregress(x, data)

        # Total drift over the recording
        total_drift = slope * len(data)
        results["metrics"]["drift_slope"] = slope
        results["metrics"]["total_drift"] = total_drift

        # 2. RMS Noise / SNR from the detrended signal
        detrended = data - (slope * x + intercept)
        rms_noise = float(np.sqrt(np.mean(detrended**2)))
        results["metrics"]["rms_noise"] = rms_noise

        # Flag drift if total excursion exceeds BASELINE_DRIFT_THRESHOLD_MV times
        # the detrended RMS noise floor (for true OLS, rms_noise <= std(data) always).
        noise_ref = max(min(rms_noise, float(np.std(data))), 1e-12)
        if abs(total_drift) > BASELINE_DRIFT_THRESHOLD_MV * noise_ref:
            results["warnings"].append(f"Significant baseline drift detected ({total_drift:.2f} units)")

        # 3. Line Noise (50Hz / 60Hz)
        # Ensure <= 1 Hz frequency resolution even at 50-100 kHz sampling rates
        welch_nperseg = min(len(detrended), max(4096, int(round(sampling_rate))))
        welch_nperseg = max(2, welch_nperseg)
        freqs, psd = signal.welch(detrended, fs=sampling_rate, nperseg=welch_nperseg)

        # Check 50Hz and 60Hz bands
        def check_freq_power(target_freq, bandwidth=2.0):
            idx = np.where((freqs >= target_freq - bandwidth) & (freqs <= target_freq + bandwidth))[0]
            if len(idx) == 0:
                return 0.0
            power_in_band = np.mean(psd[idx])

            # Compare to neighboring baseline, EXCLUDING the target band
            base_idx = np.where(
                ((freqs >= target_freq - 10) & (freqs < target_freq - bandwidth))
                | ((freqs > target_freq + bandwidth) & (freqs <= target_freq + 10))
            )[0]
            baseline_power = np.mean(psd[base_idx]) if len(base_idx) > 0 else 1.0

            return power_in_band / baseline_power if baseline_power > 0 else 0.0

        power_ratio_50 = check_freq_power(50.0)
        power_ratio_60 = check_freq_power(60.0)

        results["metrics"]["line_noise_50hz_ratio"] = power_ratio_50
        results["metrics"]["line_noise_60hz_ratio"] = power_ratio_60

        if power_ratio_50 > 10.0:  # Threshold for "significant" peak
            results["warnings"].append("Significant 50Hz line noise detected")
        if power_ratio_60 > 10.0:
            results["warnings"].append("Significant 60Hz line noise detected")

        # 4. Low-Frequency Variance ("wobbly" baseline detection)
        # Apply <1Hz lowpass filter and measure variance of slow drift.
        nyq = 0.5 * sampling_rate
        lf_cutoff = 1.0 / nyq
        if 0 < lf_cutoff < 1 and len(detrended) > 30:
            try:
                sos_lf = signal.butter(2, lf_cutoff, btype="low", output="sos")
                # Use sosfilt (forward-pass) instead of sosfiltfilt.
                # sosfiltfilt calls sosfilt_zi → lfilter_zi → numpy.linalg.solve,
                # which triggers a SIGBUS on macOS ARM with numpy 1.26.x +
                # scipy >= 1.14 (array_api_compat path) when BLAS receives a
                # non-64-byte-aligned internal buffer.  sosfilt never calls
                # lfilter_zi, so the crash path is completely avoided.
                # For a quality-check variance estimate, forward filtering is fine.
                lf_signal = signal.sosfilt(sos_lf, detrended)
                lf_variance = float(np.var(lf_signal))
                results["metrics"]["lf_variance"] = lf_variance

                # Compare to overall noise variance
                hf_variance = float(np.var(detrended - lf_signal))
                if hf_variance > 0 and lf_variance > 2.0 * hf_variance:
                    results["warnings"].append(
                        f"Low-frequency instability detected "
                        f"(LF var={lf_variance:.4f} > 2x HF var={hf_variance:.4f})"
                    )
            except Exception as lf_err:
                log.debug("LF variance check skipped: %s", lf_err)
        else:
            results["metrics"]["lf_variance"] = None

    except (ValueError, TypeError, RuntimeError) as e:
        log.error(f"Error during trace quality check: {e}")
        results["is_good"] = False
        results["error"] = str(e)

    return results


def _compute_sos_zi_safe(sos: np.ndarray) -> np.ndarray:
    """Compute exact steady-state SOS initial conditions without numpy.linalg.solve.

    Avoids the misaligned BLAS matrix call inside scipy.signal.sosfilt_zi on
    macOS ARM64 by solving each Direct-Form II Transposed biquad analytically.
    """
    n_sections = sos.shape[0]
    zi = np.zeros((n_sections, 2), dtype=np.float64)
    scale = 1.0
    for idx in range(n_sections):
        b0, b1, b2, a0, a1, a2 = sos[idx]
        if abs(a0) > 1e-15 and a0 != 1.0:
            b0, b1, b2 = b0 / a0, b1 / a0, b2 / a0
            a1, a2 = a1 / a0, a2 / a0
        denom = 1.0 + a1 + a2
        if abs(denom) > 1e-12:
            y_ss = scale * (b0 + b1 + b2) / denom
            z1 = b2 * scale - a2 * y_ss
            z0 = b1 * scale - a1 * y_ss + z1
            zi[idx, 0] = z0
            zi[idx, 1] = z1
            scale = y_ss
        else:
            scale = 0.0
    return zi


def _sosfiltfilt_safe(sos: np.ndarray, data: np.ndarray) -> np.ndarray:
    """Zero-phase SOS filter that avoids numpy.linalg.solve (SIGBUS on macOS ARM).

    Uses analytical biquad steady-state initial conditions and odd-reflection
    boundary padding around ``scipy.signal.sosfilt`` so non-zero DC resting
    potentials (e.g., -70 mV) produce zero boundary step transients without
    invoking BLAS ``linalg.solve``.
    """
    scipy_signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        return data
    x = np.ascontiguousarray(data, dtype=np.float64)
    n_samples = x.shape[0]
    if n_samples <= 1:
        return x.copy()
    sos_arr = np.ascontiguousarray(sos, dtype=np.float64)
    zi_base = _compute_sos_zi_safe(sos_arr)

    padlen = min(3 * (2 * sos_arr.shape[0] + 1), n_samples - 1)
    if padlen > 0:
        left_ext = 2.0 * x[0] - x[padlen:0:-1]
        right_ext = 2.0 * x[-1] - x[-2 : -padlen - 2 : -1]
        x_pad = np.ascontiguousarray(np.concatenate((left_ext, x, right_ext)), dtype=np.float64)
    else:
        x_pad = x

    y_fwd, _ = scipy_signal.sosfilt(sos_arr, x_pad, zi=zi_base * x_pad[0])
    del x_pad
    y_rev = np.ascontiguousarray(y_fwd[::-1], dtype=np.float64)
    del y_fwd
    y_bwd, _ = scipy_signal.sosfilt(sos_arr, y_rev, zi=zi_base * y_rev[0])
    del y_rev
    y_full = y_bwd[::-1]
    y_slice = y_full[padlen : padlen + n_samples] if padlen > 0 else y_full
    out = np.ascontiguousarray(y_slice, dtype=np.float64)
    del y_bwd, y_full
    return out


def _validate_filter_input(data: np.ndarray, fs: float, order: int = 5) -> tuple:
    """
    Common validation for all filter functions.

    Returns:
        (is_valid, data_or_error_msg)
        If valid: (True, data)
        If invalid: (False, original_data) - caller should return this unchanged
    """
    # Empty data check
    if data is None or len(data) == 0:
        log.warning("Empty data provided to filter. Returning unchanged.")
        return False, data if data is not None else np.array([])

    # Sampling rate check
    if not np.isfinite(fs) or fs <= 0:
        log.error(f"Sampling rate must be finite and positive, got {fs}")
        return False, data

    # Order validation
    if order < 1 or order > 10:
        log.warning(f"Filter order {order} outside recommended range [1, 10]. Clamping.")
        order = max(1, min(10, order))

    # NaN/Inf check in a single vectorized pass
    if not np.all(np.isfinite(data)):
        log.warning("Data contains NaN or Inf values. Returning unchanged.")
        return False, data

    # Minimum length check for filtfilt (needs at least 3*order samples)
    min_length = 3 * order + 1
    if len(data) < min_length:
        log.warning(f"Data too short ({len(data)} samples) for filter order {order}. Need at least {min_length}.")
        return False, data

    return True, data


def _design_iir_sos(signal_mod: Any, order: int, wn: Any, btype: str, filter_type: str) -> np.ndarray:
    """Design a Butterworth or -3 dB magnitude-normalized Bessel SOS filter."""
    ftype = str(filter_type or "butterworth").strip().lower()
    if ftype == "bessel":
        # Patch-clamp standard (Colquhoun & Sigworth, 1995): specify Bessel cutoff at -3 dB ("mag").
        return signal_mod.bessel(order, wn, btype=btype, analog=False, output="sos", norm="mag")
    return signal_mod.butter(order, wn, btype=btype, analog=False, output="sos")


def bandpass_filter(
    data: np.ndarray,
    lowcut: float,
    highcut: float,
    fs: float,
    order: int = 5,
    filter_type: str = "butterworth",
) -> np.ndarray:
    """
    Apply a zero-phase bandpass filter (Butterworth, Bessel, or Gaussian) to the data.
    Uses Second Order Sections (SOS) for IIR numerical stability.
    """
    signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot apply bandpass filter.")
        return data

    # Validate input
    is_valid, result = _validate_filter_input(data, fs, order)
    if not is_valid:
        return result

    # Clamp order
    order = max(1, min(10, order))

    nyq = 0.5 * fs
    low = lowcut / nyq
    high = highcut / nyq

    # Bounds check
    if low <= 0 or low >= 1:
        log.warning(f"Low cutoff {lowcut} Hz out of bounds for fs={fs} Hz. Returning original.")
        return data
    if high <= 0 or high >= 1:
        log.warning(f"High cutoff {highcut} Hz out of bounds for fs={fs} Hz. Returning original.")
        return data
    if low >= high:
        log.warning(f"Low cutoff {lowcut} Hz >= high cutoff {highcut} Hz. Returning original.")
        return data

    try:
        if str(filter_type or "").strip().lower() == "gaussian":
            hp_stage = highpass_filter(data, cutoff=lowcut, fs=fs, order=order, filter_type="gaussian")
            return lowpass_filter(hp_stage, cutoff=highcut, fs=fs, order=order, filter_type="gaussian")
        sos = _design_iir_sos(signal, order, [low, high], "band", filter_type)
        return _sosfiltfilt_safe(sos, data)
    except Exception as e:
        log.error(f"Bandpass filter failed: {e}")
        return data


def lowpass_filter(
    data: np.ndarray,
    cutoff: float,
    fs: float,
    order: int = 5,
    filter_type: str = "butterworth",
) -> np.ndarray:
    """
    Apply a zero-phase lowpass filter (Butterworth, Bessel, or Gaussian).
    Uses Second Order Sections (SOS) for IIR numerical stability.
    """
    signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot apply lowpass filter.")
        return data

    # Validate input
    is_valid, result = _validate_filter_input(data, fs, order)
    if not is_valid:
        return result

    # Clamp order
    order = max(1, min(10, order))

    nyq = 0.5 * fs
    normal_cutoff = cutoff / nyq

    if normal_cutoff <= 0 or normal_cutoff >= 1:
        log.warning(f"Cutoff {cutoff} Hz out of bounds for fs={fs} Hz. Returning original.")
        return data

    try:
        if str(filter_type or "").strip().lower() == "gaussian":
            import scipy.ndimage as ndimage

            # -3 dB Gaussian sigma in samples: sigma_f = cutoff / sqrt(2 * ln(2))
            sigma_samples = float(fs) / (2.0 * np.pi * float(cutoff)) * np.sqrt(np.log(2.0))
            return ndimage.gaussian_filter1d(np.asarray(data, dtype=np.float64), sigma=max(sigma_samples, 1e-6))
        sos = _design_iir_sos(signal, order, normal_cutoff, "low", filter_type)
        return _sosfiltfilt_safe(sos, data)
    except Exception as e:
        log.error(f"Lowpass filter failed: {e}")
        return data


def highpass_filter(
    data: np.ndarray,
    cutoff: float,
    fs: float,
    order: int = 5,
    filter_type: str = "butterworth",
) -> np.ndarray:
    """
    Apply a zero-phase highpass filter (Butterworth, Bessel, or Gaussian).
    Uses Second Order Sections (SOS) for numerical stability.
    """
    signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot apply highpass filter.")
        return data

    # Validate input
    is_valid, result = _validate_filter_input(data, fs, order)
    if not is_valid:
        return result

    # Clamp order
    order = max(1, min(10, order))

    nyq = 0.5 * fs
    normal_cutoff = cutoff / nyq

    # Bounds check
    if normal_cutoff <= 0 or normal_cutoff >= 1:
        log.warning(f"Cutoff {cutoff} Hz out of bounds for fs={fs} Hz. Returning original.")
        return data

    try:
        if str(filter_type or "").strip().lower() == "gaussian":
            import scipy.ndimage as ndimage

            # Exact -3 dB complement sigma: 1 - exp(-2*pi^2*sigma_s^2*(fc/fs)^2) = 1/sqrt(2)
            x_arr = np.asarray(data, dtype=np.float64)
            sigma_hp = float(fs) / (np.sqrt(2.0) * np.pi * float(cutoff)) * np.sqrt(-np.log(1.0 - 1.0 / np.sqrt(2.0)))
            lp = ndimage.gaussian_filter1d(x_arr, sigma=max(sigma_hp, 1e-6))
            return x_arr - lp
        sos = _design_iir_sos(signal, order, normal_cutoff, "high", filter_type)
        return _sosfiltfilt_safe(sos, data)
    except Exception as e:
        log.error(f"Highpass filter failed: {e}")
        return data


def notch_filter(data: np.ndarray, freq: float, Q: float, fs: float) -> np.ndarray:
    """
    Apply a notch filter to remove a specific frequency.
    Uses SOS format via zpk2sos for numerical stability.

    Args:
        data: Input signal array
        freq: Notch frequency in Hz
        Q: Quality factor (higher = narrower notch)
        fs: Sampling frequency in Hz

    Returns:
        Filtered data, or original data if filtering fails
    """
    signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot apply notch filter.")
        return data

    # Validate input (order=2 for notch is standard)
    is_valid, result = _validate_filter_input(data, fs, order=2)
    if not is_valid:
        return result

    nyq = 0.5 * fs
    freq_norm = freq / nyq

    # Bounds check
    if freq_norm <= 0 or freq_norm >= 1:
        log.warning(f"Notch frequency {freq} Hz out of bounds for fs={fs} Hz. Returning original.")
        return data

    # Q factor validation
    if Q <= 0:
        log.warning(f"Q factor must be positive, got {Q}. Using Q=30.")
        Q = 30.0

    try:
        # Get zpk representation and convert to SOS for stability
        b, a = signal.iirnotch(freq_norm, Q)
        # Convert to zpk then to sos for stability
        z, p, k = signal.tf2zpk(b, a)
        sos = signal.zpk2sos(z, p, k)
        y = _sosfiltfilt_safe(sos, data)
        return y
    except Exception as e:
        log.error(f"Notch filter failed: {e}")
        return data


def _filtfilt_comb_safe(signal_mod: Any, b: np.ndarray, a: np.ndarray, data: np.ndarray) -> np.ndarray:
    """Zero-phase sparse IIR comb filter preserving DC without companion-matrix root finding.

    ``scipy.signal.iircomb`` returns sparse polynomials of degree ``N = fs / f0`` (e.g.
    degree 1000 at 50 kHz / 50 Hz) whose notch comb transfer function also zeroes 0 Hz.
    Evaluating ``lfilter(b, a, ...)`` directly on the mean-centered, odd-reflected trace
    avoids ``tf2zpk`` degree-N polynomial root overflow and preserves DC resting potential.
    """
    x = np.ascontiguousarray(data, dtype=np.float64)
    n_samples = x.shape[0]
    if n_samples <= 1:
        return x.copy()
    dc_mean = float(np.mean(x))
    x_ac = x - dc_mean
    comb_order = max(len(b), len(a)) - 1
    padlen = min(3 * max(comb_order, 1), n_samples - 1)
    if padlen > 0:
        left_ext = 2.0 * x_ac[0] - x_ac[padlen:0:-1]
        right_ext = 2.0 * x_ac[-1] - x_ac[-2 : -padlen - 2 : -1]
        x_pad = np.ascontiguousarray(np.concatenate((left_ext, x_ac, right_ext)), dtype=np.float64)
    else:
        x_pad = x_ac
    y_fwd = signal_mod.lfilter(b, a, x_pad)
    y_bwd = signal_mod.lfilter(b, a, np.ascontiguousarray(y_fwd[::-1], dtype=np.float64))[::-1]
    y_ac = y_bwd[padlen : padlen + n_samples] if padlen > 0 else y_bwd
    y_ac = y_ac - float(np.mean(y_ac))
    return np.ascontiguousarray(y_ac + dc_mean, dtype=np.float64)


def comb_filter(data: np.ndarray, freq: float, Q: float, fs: float) -> np.ndarray:
    """
    Apply an IIR comb filter to remove a fundamental frequency and its harmonics.
    Useful for line noise (e.g., 50Hz or 60Hz).

    Args:
        data: Input signal array
        freq: Fundamental frequency to remove in Hz (e.g., 50 or 60)
        Q: Quality factor (higher = narrower notches)
        fs: Sampling frequency in Hz

    Returns:
        Filtered data, or original data if filtering fails
    """
    signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot apply comb filter.")
        return data

    # Validate input (order=2 equivalent validation)
    is_valid, result = _validate_filter_input(data, fs, order=2)
    if not is_valid:
        return result

    nyq = 0.5 * fs
    freq_norm = freq / nyq

    if not np.isfinite(freq_norm) or freq_norm <= 0 or freq_norm >= 1:
        log.warning(f"Comb fundamental frequency {freq} Hz out of bounds for fs={fs} Hz. Returning original.")
        return data

    if not np.isfinite(Q) or Q <= 0:
        log.warning(f"Q factor must be positive, got {Q}. Using Q=30.")
        Q = 30.0

    # scipy.signal.iircomb requires fs to be an exact integer multiple of freq
    # (fails for e.g. 60 Hz at 10/20/25/50/100 kHz); delegate non-integer ratios
    # directly to constant-bandwidth cascaded harmonic notch filters.
    ratio = float(fs) / float(freq)
    if abs(ratio - round(ratio)) > 1e-6:
        return multi_harmonic_notch(data, fundamental_hz=freq, fs=fs, max_harmonics=None, Q=Q)

    try:
        # scipy.signal.iircomb removes harmonics of the base frequency; evaluate directly
        # via sparse difference equation without degree-N companion-matrix root finding.
        b, a = signal.iircomb(freq, Q, ftype="notch", fs=fs)
        return _filtfilt_comb_safe(signal, b, a, data)
    except Exception as e:
        log.error(f"Comb filter failed: {e}")
        return data


def subtract_baseline_mode(data: np.ndarray, decimals: Optional[int] = None) -> np.ndarray:
    """
    Subtract baseline using the mode of the distribution of values.

    Args:
        data: Input signal array
        decimals: Number of decimal places to round to for mode calculation.
                 If None, it tries to infer a reasonable precision or defaults to 1.

    Returns:
        Data with baseline subtracted (aligned to 0)
    """
    if data is None or len(data) == 0:
        return data

    _, stats, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot use mode for baseline subtraction. Using median.")
        return subtract_baseline_median(data)

    # Infer decimals if not provided? For now default to 1 as per original behavior if None
    # Better yet, let's keep it explicit.
    if decimals is None:
        decimals = 1

    # Round data to bin values
    rounded_data = np.round(data, decimals)

    # Calculate mode
    try:
        # scipy.stats.mode returns (mode_array, count_array)
        # Using keepdims=False for scalar result in newer scipy
        # But older scipy might not have keepdims, or return array.
        mode_result = stats.mode(rounded_data, axis=None, keepdims=False)

        if np.isscalar(mode_result.mode):
            baseline_offset = mode_result.mode
        elif np.ndim(mode_result.mode) == 0:
            baseline_offset = mode_result.mode.item()
        else:
            baseline_offset = mode_result.mode[0]

    except (ValueError, TypeError, IndexError) as e:
        log.warning(f"Mode calculation failed: {e}. Fallback to median.")
        baseline_offset = np.median(data)

    log.debug(f"Baseline subtraction (Mode): Calculated offset = {baseline_offset}")
    return data - baseline_offset


def subtract_baseline_mean(data: np.ndarray) -> np.ndarray:
    """Subtract the mean of the entire signal."""
    if data is None or len(data) == 0:
        return data
    return data - np.mean(data)


def subtract_baseline_median(data: np.ndarray) -> np.ndarray:
    """Subtract the median of the entire signal."""
    if data is None or len(data) == 0:
        return data
    return data - np.median(data)


def subtract_baseline_linear(data: np.ndarray) -> np.ndarray:
    """
    Subtract a linear trend (detrend) from the signal.
    Useful for removing drift.
    """
    if data is None or len(data) == 0:
        return data

    signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot detrend.")
        return data

    return signal.detrend(data, type="linear")


def subtract_baseline_region(data: np.ndarray, t: np.ndarray, start_t: float, end_t: float) -> np.ndarray:
    """
    Subtract the mean value calculated from a specific time window.

    Args:
        data: Signal array
        t: Time vector (must be same length as data)
        start_t: Start time of baseline window
        end_t: End time of baseline window
    """
    if data is None or len(data) == 0 or t is None or len(t) == 0:
        return data

    mask = (t >= start_t) & (t <= end_t)
    if not np.any(mask):
        log.warning(f"Baseline region {start_t}-{end_t} contains no data points. Returning original.")
        return data

    baseline_offset = np.mean(data[mask])
    log.debug(f"Baseline subtraction (Region {start_t}-{end_t}): Calculated offset = {baseline_offset:.4f}")
    return data - baseline_offset


def blank_artifact(  # noqa: C901
    data: np.ndarray,
    time_vector: np.ndarray,
    onset_time: float,
    duration_ms: float,
    method: str = "hold",
) -> np.ndarray:
    """
    Suppress a stimulus artifact by replacing a time window.

    Three interpolation modes are available:

    * ``"hold"`` — replace the artifact window with the last pre-artifact
      sample value (sample-and-hold).
    * ``"zero"`` — set the artifact window to zero.
    * ``"linear"`` — linearly interpolate between the pre- and
      post-artifact boundary values.

    Args:
        data: 1-D signal array.
        time_vector: 1-D time array (same length as *data*), in seconds.
        onset_time: Start of the artifact window, in seconds.
        duration_ms: Duration of the artifact window, in milliseconds.
        method: Interpolation mode — ``"hold"``, ``"zero"``, or
            ``"linear"``.  Default ``"hold"``.

    Returns:
        Copy of *data* with the artifact window replaced.

    Raises:
        ValueError: If *method* is not one of the recognised modes.
    """
    valid_methods = ("hold", "zero", "linear")
    if method not in valid_methods:
        raise ValueError(f"Unknown artifact blanking method '{method}'. " f"Choose from {valid_methods}.")

    if data is None or len(data) == 0:
        return data

    result = data.copy()
    duration_s = duration_ms / 1000.0
    end_time = onset_time + duration_s

    # Find sample indices for the artifact window
    mask = (time_vector >= onset_time) & (time_vector < end_time)
    if not np.any(mask):
        return result

    idx_start = int(np.argmax(mask))
    idx_end = idx_start + int(np.sum(mask))

    if method == "zero":
        result[idx_start:idx_end] = 0.0

    elif method == "hold":
        if idx_start > 0:
            hold_value = result[idx_start - 1]
        elif idx_end < len(result):
            hold_value = result[idx_end]
        else:
            hold_value = 0.0
        result[idx_start:idx_end] = hold_value

    elif method == "linear":
        n_samples = idx_end - idx_start
        if n_samples > 0:
            has_pre = idx_start > 0
            has_post = idx_end < len(result)
            if has_pre and has_post:
                pre_value = result[idx_start - 1]
                post_value = result[idx_end]
                result[idx_start:idx_end] = np.linspace(pre_value, post_value, n_samples + 2)[1:-1]
            elif has_pre:
                result[idx_start:idx_end] = result[idx_start - 1]
            elif has_post:
                result[idx_start:idx_end] = result[idx_end]
            else:
                result[idx_start:idx_end] = 0.0

    log.debug(
        "Artifact blanked: onset=%.4fs, duration=%.2fms, method=%s, " "samples=%d",
        onset_time,
        duration_ms,
        method,
        idx_end - idx_start,
    )
    return result


def find_artifact_windows(data: np.ndarray, fs: float, slope_threshold: float, padding_ms: float = 2.0) -> np.ndarray:
    """
    Identify time windows containing high-slope artifacts.

    Algorithm:
    1. Calculate absolute gradient of the data.
    2. Threshold gradient to find high-slope points.
    3. Dilate the boolean mask by `padding_ms` to capture the artifact tail/ringing.

    Args:
        data: Signal array.
        fs: Sampling rate in Hz.
        slope_threshold: Threshold for the absolute gradient (e.g. pA/sample or mV/sample).
        padding_ms: Time to expand the mask around detected peaks (in milliseconds).

    Returns:
        Boolean mask of the same shape as `data`, where True indicates an artifact.
    """
    if data is None or len(data) == 0:
        return np.array([], dtype=bool)

    # Convert per-sample gradient to physical units/ms (invariant across sampling rates;
    # at fs=1000 Hz, scale_to_ms == 1.0 so legacy unit tests remain identical).
    scale_to_ms = (float(fs) / 1000.0) if (fs is not None and fs > 0) else 1.0

    # Lazily import scipy
    _, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot perform artifact dilation.")
        grad = np.abs(np.gradient(data)) * scale_to_ms
        return grad > slope_threshold

    import scipy.ndimage as ndimage

    # 1. Gradient in physical units/ms
    grad = np.abs(np.gradient(data)) * scale_to_ms

    # 2. Threshold
    mask = grad > slope_threshold

    # 3. Dilation
    if padding_ms > 0:
        # Interpret padding_ms as Post-Padding (artifact tail).
        # We allow a small fixed Pre-Padding to cover the rising edge.
        post_padding_samples = int((padding_ms / 1000.0) * fs)

        # Small fixed pre-padding (0.25 ms or 2 samples minimum)
        pre_padding_ms = 0.25
        pre_padding_samples = int((pre_padding_ms / 1000.0) * fs)
        pre_padding_samples = max(2, pre_padding_samples)

        # Create asymmetric structure
        # Size = 2 * max_reach + 1 to keep center aligned
        max_reach = max(pre_padding_samples, post_padding_samples)
        structure_len = 2 * max_reach + 1
        structure = np.zeros(structure_len, dtype=bool)

        center = max_reach

        # Left side of kernel (negative offsets) -> Looks at future (right) -> Dilates LEFT (Pre-padding)
        # Right side of kernel (positive offsets) -> Looks at past (left) -> Dilates RIGHT (Post-padding)
        start_idx = center - pre_padding_samples
        end_idx = center + post_padding_samples + 1
        structure[start_idx:end_idx] = True

        mask = ndimage.binary_dilation(mask, structure=structure)

    return mask


# ---------------------------------------------------------------------------
# Power Spectral Density
# ---------------------------------------------------------------------------


def compute_psd(
    data: np.ndarray,
    sampling_rate: float,
    nperseg: Optional[int] = None,
    window: str = "hann",
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute Power Spectral Density (PSD) using Welch's method.

    Args:
        data: 1D signal array.
        sampling_rate: Sampling rate in Hz.
        nperseg: FFT segment length. Defaults to ``min(len(data), 4096)``.
        window: Window function name passed to :func:`scipy.signal.welch` (default ``"hann"``).

    Returns:
        Tuple ``(frequencies, psd)`` where *frequencies* is in Hz and *psd* is
        in (data_units)^2/Hz.  Both arrays are 1-D float64.  On failure or
        missing scipy an empty-array pair is returned.
    """
    scipy_signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot compute PSD.")
        return np.array([]), np.array([])

    if data is None or len(data) == 0:
        return np.array([]), np.array([])

    data = np.ascontiguousarray(data, dtype=np.float64)
    seg = int(nperseg) if nperseg else min(len(data), 4096)
    seg = max(seg, 2)  # welch requires at least 2 samples per segment

    try:
        freqs, psd = scipy_signal.welch(data, fs=sampling_rate, nperseg=seg, window=window)
        return freqs.astype(np.float64), psd.astype(np.float64)
    except Exception as exc:
        log.error("PSD computation failed: %s", exc)
        return np.array([]), np.array([])


# ---------------------------------------------------------------------------
# Multi-harmonic notch (convenience wrapper around comb_filter)
# ---------------------------------------------------------------------------


def multi_harmonic_notch(  # noqa: C901
    data: np.ndarray,
    fundamental_hz: float,
    fs: float,
    max_harmonics: Optional[int] = None,
    Q: float = 30.0,
) -> np.ndarray:
    """Strip a fundamental frequency and its harmonics using cascaded notch filters.

    Applies a discrete notch at *fundamental_hz*, *2 * fundamental_hz*,
    *3 * fundamental_hz*, …, up to the Nyquist limit (or *max_harmonics*,
    whichever comes first).

    Prefer :func:`comb_filter` (IIR comb via :func:`scipy.signal.iircomb`) when
    the scipy version supports it.  This function falls back to cascaded
    :func:`notch_filter` calls, which is always available.

    Args:
        data: Input signal array.
        fundamental_hz: Fundamental line-noise frequency to remove (e.g. 50 or 60).
        fs: Sampling rate in Hz.
        max_harmonics: Maximum number of harmonics to remove including the
            fundamental.  ``None`` means remove all harmonics below Nyquist.
        Q: Quality factor for each notch (higher = narrower).  Default 30.

    Returns:
        Filtered signal, or original data if filtering is impossible.
    """
    scipy_signal, _, has_scipy = _get_scipy()
    if not has_scipy:
        log.warning("Scipy not available. Cannot apply multi-harmonic notch.")
        return data

    if data is None or len(data) == 0:
        return data

    if not np.isfinite(fundamental_hz) or not np.isfinite(fs) or fundamental_hz <= 0 or fs <= 0:
        log.warning("Invalid fundamental_hz or fs for multi_harmonic_notch.")
        return data

    is_valid, validated = _validate_filter_input(data, fs, order=2)
    if not is_valid:
        return validated

    if not np.isfinite(Q) or Q <= 0:
        log.warning("Q factor must be positive, got %s. Using Q=30.", Q)
        Q = 30.0

    # Try the efficient IIR comb approach first when all harmonics below Nyquist are requested.
    nyq = 0.5 * fs
    freq_norm = fundamental_hz / nyq
    if max_harmonics is None and 0 < freq_norm < 1:
        ratio = float(fs) / float(fundamental_hz)
        if abs(ratio - round(ratio)) <= 1e-6:
            try:
                b, a = scipy_signal.iircomb(fundamental_hz, Q, ftype="notch", fs=fs)
                return _filtfilt_comb_safe(scipy_signal, b, a, data)
            except Exception as exc:
                log.debug("iircomb unavailable or failed (%s); falling back to cascaded notch.", exc)

    # Cascaded notch fallback: scale Q linearly with harmonic number (Q_k = k * Q)
    # so -3 dB notch bandwidth df = f_k / Q_k = f_0 / Q remains constant across harmonics.
    result = np.copy(data)
    harmonic = 1
    while True:
        freq = harmonic * fundamental_hz
        if not np.isfinite(freq) or freq >= nyq:
            break
        if max_harmonics is not None and harmonic > max_harmonics:
            break
        result = notch_filter(result, freq, Q * harmonic, fs)
        harmonic += 1

    return result


# ---------------------------------------------------------------------------
# Validated operating range checks
# ---------------------------------------------------------------------------

VALIDATED_CONDITIONS = {
    "sampling_rate_hz": (10_000, 200_000),
    "temperature_c": (18, 37),
    "physiological_temperature_c": (32, 37),
    "room_temperature_c": (18, 25),
    "min_duration_s": 0.1,
    "cell_types": ["cortical pyramidal", "hippocampal pyramidal", "interneurons"],
    "species": ["mouse", "rat", "invertebrate (with adjusted kinetic windows)"],
    "recording_mode": ["whole-cell current-clamp", "whole-cell voltage-clamp"],
}


def validate_recording_conditions(
    sampling_rate: float,
    temperature_c: Optional[float] = None,
    duration_s: Optional[float] = None,
) -> List[str]:
    """
    Check recording parameters against Synaptipy's standard electrophysiological operating ranges.

    Returns a list of warning messages for conditions outside standard ranges.
    Warnings do not prevent analysis but inform the user when kinetic parameters
    may need adjustment.

    Standard operating ranges:

    - Sampling rate: 10-200 kHz for intracellular electrophysiology
    - Temperature: 32-37 C physiological mammalian standard (e.g. 34 +/- 1 C slice ACSF),
      and 18-25 C room-temperature option (e.g. invertebrate or unheated slice recordings)
    - Duration: >= 100 ms (minimum for passive membrane time-constant estimation)
    """
    log = logging.getLogger(__name__)
    warnings: List[str] = []

    if sampling_rate < 10_000:
        msg = (
            f"Sampling rate ({sampling_rate/1000:.1f} kHz) is below 10 kHz. "
            "Fast AP kinetics and Rs blanking typically require >=10 kHz in patch-clamp recordings. "
            "Consider increasing rs_artifact_blanking_ms."
        )
        warnings.append(msg)
        log.warning(msg)
    elif sampling_rate > 250_000:
        msg = (
            f"Sampling rate ({sampling_rate/1000:.1f} kHz) exceeds 250 kHz. "
            "Standard intracellular acquisition spans 10-200 kHz. Very high rates may benefit "
            "from derivative pre-filtering."
        )
        warnings.append(msg)
        log.warning(msg)

    if temperature_c is not None:
        if temperature_c > 38:
            msg = (
                f"Temperature ({temperature_c} C) exceeds physiological mammalian range (>38 C). "
                "Kinetics scale ~2-3x per 10 C (Q10). Verify bath temperature metadata and "
                "consider narrower AHP windows or lower refractory periods."
            )
            warnings.append(msg)
            log.warning(msg)
        elif temperature_c < 18:
            msg = (
                f"Temperature ({temperature_c} C) is below typical range (<18 C). "
                "For cold-adapted invertebrate or ectothermic preparations, consider wider "
                "AHP windows and longer refractory periods."
            )
            warnings.append(msg)
            log.warning(msg)

    if duration_s is not None and duration_s < 0.1:
        msg = (
            f"Recording duration ({duration_s*1000:.1f} ms) is very short. "
            "Passive property analysis requires >=100 ms for reliable tau estimation."
        )
        warnings.append(msg)
        log.warning(msg)

    return warnings


from synaptipy.core.artifact_subtraction import (  # noqa: E402,F401
    find_onset_with_wavelet,
    fit_exp2_tukey_bisquare,
    interpolate_to_spline,
    subtract_stimulus_artifacts_analyseppr,
)
