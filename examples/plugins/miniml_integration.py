# -*- coding: utf-8 -*-
"""
Synaptipy Plugin for miniML Event Detection
https://github.com/delvendahl/miniML

This file is a **GUI plugin template** for Synaptipy's @AnalysisRegistry
system. It is NOT a standalone script. Drop it (or a copy) into
~/.synaptipy/plugins/ and enable "Enable Custom Plugins" in
Edit > Preferences to have it appear as a tab in the Analyser.

miniML is NOT a pip-installable package. It must be cloned from GitHub and
its core/ directory must be reachable from Python.

Setup (3 steps):
    1. Clone miniML once (outside the Synaptipy directory):
           git clone https://github.com/delvendahl/miniML.git ~/PycharmProjects/miniML

    2. Install miniML Python dependencies into your Synaptipy Python 3.13 environment:
           conda activate synaptipy
           pip install "tensorflow>=2.20" tf-keras h5py scikit-learn ruptures==1.1.10

    3. In the Analyser "miniML Events" tab:
       - Paste the full path to the miniML core/ directory into "miniML core/ Path"
         e.g. /Users/you/PycharmProjects/miniML/core
       - Paste the full path to your .h5 model file into "Model Path (.h5)"
         e.g. /Users/you/PycharmProjects/miniML/models/GC_mEPSC_model.h5
       - Click Run Analysis.

miniML class API (as of commit 9bab948):
    MiniTrace(data, sampling_interval=<1/fs in seconds>)
    EventDetection(data=trace, event_direction='negative'|'positive',
                   model_path=<str>, model_threshold=<float>, batch_size=<int>)
    detector.detect_events()   # populates event_locations (sample indices)
    trace.sampling             # sampling interval in seconds (= 1/fs)
"""

import contextlib
import io
import logging
import os
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from synaptipy.application.headless.settings import read_headless_settings, write_headless_settings
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.core.analysis.synaptic_events import (
    _OPTIONAL_EVENT_TTL_CHANNEL,
    _SHARED_EVENT_BASELINE_SPIKE_UI_PARAMS,
    SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    _merge_reconstructed_spiked_events,
    build_blanked_spike_overlays,
    build_spike_exclusion_mask,
    characterize_detected_events,
    compute_baseline_curves_for_events,
    interpolate_masked_transients,
    prepare_artifact_corrected_trace_and_masks,
    resolve_optional_event_stim_onsets,
)
from synaptipy.shared.error_handling import AnalysisNotConfigured

log = logging.getLogger(__name__)
_loaded_miniml_core_path: Optional[str] = None
_SETTINGS_CORE_KEY = "plugins/miniml/core_path"
_SETTINGS_MODEL_KEY = "plugins/miniml/model_path"


def _read_qsettings_miniml_paths() -> Tuple[str, str]:
    """Read persisted miniML paths from QSettings only when PySide6.QtCore is already loaded."""
    if "PySide6.QtCore" not in sys.modules:
        return "", ""
    try:
        from PySide6.QtCore import QSettings

        from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION

        settings = QSettings(APP_NAME, SETTINGS_SECTION)
        core_q = str(settings.value(_SETTINGS_CORE_KEY, "", type=str) or "").strip()
        model_q = str(settings.value(_SETTINGS_MODEL_KEY, "", type=str) or "").strip()
        return core_q, model_q
    except (OSError, RuntimeError, TypeError, ValueError, ImportError):
        return "", ""


def _load_saved_miniml_paths() -> Tuple[str, str]:
    """Return persisted ``(core_path, model_path)`` from headless settings, QSettings, or local clone."""
    core_default = ""
    model_default = ""
    try:
        miniml_cfg = read_headless_settings().get("plugins", {}).get("miniml", {})
        if isinstance(miniml_cfg, dict):
            core_default = str(miniml_cfg.get("core_path", "") or "").strip()
            model_default = str(miniml_cfg.get("model_path", "") or "").strip()
    except (OSError, RuntimeError, TypeError, ValueError, ImportError):
        pass

    if not core_default or not model_default:
        core_q, model_q = _read_qsettings_miniml_paths()
        core_default = core_default or core_q
        model_default = model_default or model_q

    if not core_default:
        for cand in (
            Path.home() / "PycharmProjects" / "miniML" / "core",
            Path.home() / "miniML" / "core",
        ):
            if (cand / "miniML.py").is_file():
                core_default = str(cand)
                break
    return core_default, model_default


def _save_miniml_paths(core_path: str, model_path: str) -> None:
    """Persist validated miniML directory and model file paths in headless settings and QSettings."""
    try:
        write_headless_settings(
            {
                "plugins": {
                    "miniml": {
                        "core_path": core_path,
                        "model_path": model_path,
                    }
                }
            }
        )
    except (OSError, RuntimeError, TypeError, ValueError, ImportError):
        pass

    if "PySide6.QtCore" in sys.modules:
        try:
            from PySide6.QtCore import QSettings

            from synaptipy.shared.constants import APP_NAME, SETTINGS_SECTION

            settings = QSettings(APP_NAME, SETTINGS_SECTION)
            settings.setValue(_SETTINGS_CORE_KEY, core_path)
            settings.setValue(_SETTINGS_MODEL_KEY, model_path)
        except (OSError, RuntimeError, TypeError, ValueError, ImportError):
            pass


def _normalize_core_dir(raw_core_path: str) -> str:
    """Expand ``~`` and auto-descend into ``core/`` if the user selected the miniML repository root."""
    cleaned = os.path.expanduser(str(raw_core_path or "").strip())
    if not cleaned:
        return ""
    p = Path(cleaned)
    if (p / "miniML.py").is_file():
        return str(p.resolve())
    if (p / "core" / "miniML.py").is_file():
        return str((p / "core").resolve())
    return os.path.abspath(cleaned)


class _StreamToLogger(io.TextIOBase):
    """Redirect a stream (stdout/stderr) to a Python logger line by line."""

    def __init__(self, logger: logging.Logger, level: int = logging.INFO) -> None:
        super().__init__()
        self._logger = logger
        self._level = level
        self._buf = ""

    def write(self, s: str) -> int:
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            stripped = line.rstrip()
            if stripped:
                self._logger.log(self._level, "%s", stripped)
        return len(s)

    def flush(self) -> None:
        if self._buf.strip():
            self._logger.log(self._level, "%s", self._buf.rstrip())
            self._buf = ""


def _evict_stale_miniml_modules(previous_dir: str) -> None:
    """Remove cached miniML modules and old sys.path entry when switching core_path."""
    prev_norm = os.path.normcase(os.path.abspath(previous_dir))
    sys.path[:] = [p for p in sys.path if os.path.normcase(os.path.abspath(p)) != prev_norm]
    prefix_with_sep = prev_norm + os.sep
    for mod_name in list(sys.modules.keys()):
        mod_obj = sys.modules.get(mod_name)
        mod_file = getattr(mod_obj, "__file__", None) if mod_obj is not None else None
        from_prev = bool(mod_file and os.path.normcase(os.path.abspath(mod_file)).startswith(prefix_with_sep))
        if mod_name == "miniML" or mod_name.startswith(("miniML.", "miniML_")) or from_prev:
            sys.modules.pop(mod_name, None)


def _ensure_numpy_miniml_compat() -> None:
    """Restore removed NumPy 2.4+ aliases required by upstream miniML modules."""
    if not hasattr(np, "trapz") and hasattr(np, "trapezoid"):
        setattr(np, "trapz", np.trapezoid)
    if not hasattr(np, "in1d") and hasattr(np, "isin"):
        setattr(np, "in1d", np.isin)


def _import_miniml(miniml_core_path: str):
    """Lazily import miniML classes after adding core/ to sys.path.

    Returns (MiniTrace, EventDetection) or raises ImportError.
    """
    global _loaded_miniml_core_path

    core_path = _normalize_core_dir(miniml_core_path)
    if not core_path:
        raise ImportError(
            "miniML core/ path is empty. "
            "Paste the path to the miniML/core/ directory "
            "(the folder containing miniML.py) into the 'miniML core/ Path' field."
        )
    resolved_core = os.path.abspath(core_path)
    existing_mod = sys.modules.get("miniML")
    existing_file = getattr(existing_mod, "__file__", None) if existing_mod is not None else None
    existing_dir = os.path.abspath(os.path.dirname(existing_file)) if existing_file else _loaded_miniml_core_path
    if existing_dir is not None and os.path.normcase(existing_dir) != os.path.normcase(resolved_core):
        _evict_stale_miniml_modules(existing_dir)

    # TensorFlow >= 2.16 ships Keras 3 by default; .h5 models saved under
    # Keras 2 require the tf_keras compatibility layer. Setting this env var
    # before TF imports redirects tf.keras -> tf_keras (Keras 2 API).
    os.environ.setdefault("TF_USE_LEGACY_KERAS", "1")
    _ensure_numpy_miniml_compat()
    if core_path in sys.path:
        sys.path.remove(core_path)
    sys.path.insert(0, core_path)
    try:
        import importlib

        miniml_mod = importlib.import_module("miniML")
        MiniTrace = miniml_mod.MiniTrace
        EventDetection = miniml_mod.EventDetection
        _loaded_miniml_core_path = resolved_core
    except Exception as exc:
        raise ImportError(
            f"Could not import miniML from '{core_path}': {type(exc).__name__}: {exc}. "
            "Make sure the path points to the miniML/core/ directory "
            "(the folder that contains miniML.py and miniML_functions.py)."
        ) from exc
    return MiniTrace, EventDetection


def _locate_event_peaks(
    data: np.ndarray,
    ev_locs: np.ndarray,
    valid_mask: np.ndarray,
    direction: str,
    window_size: int,
    sampling_interval: float,
    time_start: float,
    time: Optional[np.ndarray] = None,
):
    """Map validated onset indices to amplitude-peak times and data values."""
    valid_locs = ev_locs[valid_mask]
    if valid_locs.size == 0:
        return [], []
    max_search = max(5, int(0.015 / sampling_interval)) if sampling_interval > 0 else max(1, window_size // 2)
    half_win = min(max(1, window_size // 2), max_search)
    find_extremum = np.argmin if direction == "negative" else np.argmax
    peak_indices = np.empty(len(valid_locs), dtype=np.int64)
    for k, onset in enumerate(valid_locs):
        next_onset = int(valid_locs[k + 1]) if k + 1 < len(valid_locs) else len(data)
        end_idx = min(int(onset) + half_win, max(int(onset) + 1, next_onset), len(data))
        seg = data[int(onset) : end_idx]
        peak_indices[k] = onset + find_extremum(seg) if len(seg) > 0 else onset
    if time is not None and len(time) == len(data):
        ev_times = np.asarray(time, dtype=float)[peak_indices].tolist()
    else:
        ev_times = (peak_indices * sampling_interval + time_start).tolist()
    ev_peaks = data[peak_indices].tolist()
    return ev_times, ev_peaks


def _compute_event_scores(detector: Any, ev_locs: np.ndarray, valid_mask: np.ndarray):
    """Extract per-event confidence scores from the detector if available."""
    if hasattr(detector, "event_scores") and len(detector.event_scores) == len(ev_locs):
        scores_arr = np.asarray(detector.event_scores)[valid_mask]
        if len(scores_arr) > 0:
            return (
                scores_arr.tolist(),
                round(float(np.mean(scores_arr)), 4),
                round(float(np.min(scores_arr)), 4),
            )
    return None, None, None


def _validate_miniml_inputs(
    data: Optional[np.ndarray],
    time: Optional[np.ndarray],
    sampling_rate: float,
    model_path: str,
) -> Optional[str]:
    """Validate array shapes, sampling rate, and model path; return error string or None."""
    if data is None or data.size == 0:
        return "Empty data array provided."
    if sampling_rate is None or not np.isfinite(sampling_rate) or sampling_rate <= 0:
        return "sampling_rate must be a positive finite value."
    if time is None or len(time) != len(data):
        return (
            f"Time and data length mismatch: len(time)={0 if time is None else len(time)} " f"vs len(data)={len(data)}."
        )
    if not model_path.strip():
        return "No model path provided. Paste the full path to your .h5 model file into the 'Model Path' field."
    expanded_model = os.path.expanduser(model_path.strip())
    if os.path.sep in expanded_model or expanded_model.startswith("."):
        if not os.path.isfile(expanded_model):
            return f"Model file not found: '{expanded_model}'."
    return None


def _build_minitrace(mini_trace_cls: Any, data: np.ndarray, sampling_interval: float, y_unit: str = "") -> Any:
    """Instantiate MiniTrace across legacy (`sampling`) and current (`sampling_interval`) APIs."""
    try:
        return mini_trace_cls(data=data, sampling_interval=sampling_interval, y_unit=y_unit)
    except TypeError:
        try:
            return mini_trace_cls(data=data, sampling_interval=sampling_interval)
        except TypeError:
            return mini_trace_cls(data=data, sampling=sampling_interval)


def _extract_event_positions_and_amplitudes(
    detector: Any,
    data: np.ndarray,
    time: np.ndarray,
    ev_locs: np.ndarray,
    valid_mask: np.ndarray,
    direction: str,
    window_size: int,
    sampling_interval: float,
) -> Tuple[List[float], List[float], List[float]]:
    """Return ``(ev_times_s, raw_trace_peaks, baseline_subtracted_amplitudes)``."""
    peak_locs = getattr(detector, "event_peak_locations", None)
    if peak_locs is not None and len(peak_locs) == len(ev_locs):
        pk_arr = np.asarray(peak_locs, dtype=np.int64)[valid_mask]
        pk_arr = np.clip(pk_arr, 0, max(0, len(data) - 1))
        ev_times = np.asarray(time, dtype=float)[pk_arr].tolist() if len(pk_arr) > 0 else []
        ev_peaks = data[pk_arr].astype(float).tolist() if len(pk_arr) > 0 else []
    else:
        ev_times, ev_peaks = _locate_event_peaks(
            data, ev_locs, valid_mask, direction, window_size, sampling_interval, float(time[0]), time=time
        )

    stats = getattr(detector, "event_stats", None)
    stat_amps = getattr(stats, "amplitudes", None) if stats is not None else None
    if stat_amps is not None and len(stat_amps) == int(np.sum(valid_mask)):
        ev_amps = np.asarray(stat_amps, dtype=float).tolist()
    elif len(ev_peaks) > 0:
        valid_onsets = ev_locs[valid_mask]
        pre_n = max(5, int(round(0.005 / max(sampling_interval, 1e-6))))
        ev_amps = []
        for k, pk_val in enumerate(ev_peaks):
            on_i = int(valid_onsets[k]) if k < len(valid_onsets) else 0
            b0 = max(0, on_i - pre_n)
            base = float(np.median(data[b0 : max(b0 + 1, on_i)])) if len(data) > 0 else 0.0
            ev_amps.append(float(pk_val) - base)
    else:
        ev_amps = []
    return ev_times, ev_peaks, ev_amps


def _extract_optional_kinetics_ms(detector: Any) -> Tuple[Optional[float], Optional[float]]:
    """Extract mean rise time (ms) and mean half-decay time (ms) from ``detector.event_stats`` if present."""
    stats = getattr(detector, "event_stats", None)
    if stats is None:
        return None, None
    mean_rise_ms = None
    mean_halfdecay_ms = None
    for attr_name, target in (("risetimes", "rise"), ("halfdecays", "decay")):
        vals = getattr(stats, attr_name, None)
        if vals is not None and len(vals) > 0:
            arr = np.asarray(vals, dtype=float)
            finite = arr[np.isfinite(arr)]
            if finite.size > 0:
                val_ms = round(float(np.mean(finite)) * 1000.0, 4)
                if target == "rise":
                    mean_rise_ms = val_ms
                else:
                    mean_halfdecay_ms = val_ms
    return mean_rise_ms, mean_halfdecay_ms


def run_miniml_detection(  # noqa: C901
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    threshold: float = 0.5,
    direction: str = "negative",
    model_path: str = "",
    miniml_core_path: str = "",
    batch_size: int = 512,
    window_size: int = 600,
    rel_prom_cutoff: float = 0.25,
    convolve_win: int = 0,
    gradient_convolve_win: int = 0,
    channel_units: str = "pA",
    baseline_mode: str = "Individual (Pre-Event)",
    baseline_window_ms: float = 5.0,
    extend_to_baseline: bool = True,
    ignore_spikes: bool = False,
    spike_cutoff: float = -20.0,
    spike_pad_ms: float = 8.0,
    spiked_event_mode: str = "Spike Tail Subtracted (Fit to Baseline)",
    spike_pad_mode: str = "Auto (Derivative Knee)",
    stim_onsets: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Run miniML inference on a single trial and return baseline-subtracted event metrics."""
    validation_err = _validate_miniml_inputs(data, time, sampling_rate, model_path)
    if validation_err is not None:
        return {"error": validation_err}

    active_model = os.path.expanduser(model_path.strip())
    resolved_core = _normalize_core_dir(miniml_core_path)

    try:
        MiniTrace, EventDetection = _import_miniml(resolved_core)
    except ImportError as exc:
        return {"error": str(exc)}

    _save_miniml_paths(resolved_core, active_model)
    log.info("miniML: libraries imported from '%s'", resolved_core)

    spike_mask, n_spikes, spike_eps = (
        build_spike_exclusion_mask(
            data,
            sampling_rate,
            spike_cutoff=spike_cutoff,
            polarity=direction,
            post_spike_ms=spike_pad_ms,
            spike_pad_mode=spike_pad_mode,
        )
        if ignore_spikes
        else (np.zeros(len(data), dtype=bool), 0, [])
    )
    infer_data = interpolate_masked_transients(data, spike_mask) if (ignore_spikes and n_spikes > 0) else data

    try:
        sampling_interval = 1.0 / sampling_rate  # seconds per sample
        trace = _build_minitrace(MiniTrace, infer_data, sampling_interval, y_unit=str(channel_units or ""))
        log.info(
            "miniML: trace - %.3f s at %.0f Hz (%d samples)",
            float(time[-1] - time[0]),
            sampling_rate,
            data.size,
        )
        detector = EventDetection(
            data=trace,
            event_direction=direction,
            model_path=active_model,
            model_threshold=threshold,
            batch_size=batch_size,
            window_size=window_size,
        )
        log.info(
            "miniML: running inference (batch=%d, threshold=%.2f, direction=%s)...",
            batch_size,
            threshold,
            direction,
        )
        _stdout_capture = _StreamToLogger(log, logging.INFO)
        _stderr_capture = _StreamToLogger(log, logging.WARNING)
        detect_kwargs: Dict[str, Any] = {
            "eval": True,
            "rel_prom_cutoff": rel_prom_cutoff,
        }
        if int(convolve_win) > 0:
            detect_kwargs["convolve_win"] = int(convolve_win)
        if int(gradient_convolve_win) > 0:
            detect_kwargs["gradient_convolve_win"] = int(gradient_convolve_win)
        with contextlib.redirect_stdout(_stdout_capture), contextlib.redirect_stderr(_stderr_capture):
            detector.detect_events(**detect_kwargs)
        _stdout_capture.flush()
        _stderr_capture.flush()
        log.info(
            "miniML: inference done - %d raw locations",
            len(getattr(detector, "event_locations", [])),
        )
    except Exception as e:
        log.error("miniML detection failed:\n%s", traceback.format_exc())
        return {"error": f"miniML inference error: {str(e)}"}

    raw_locs = getattr(detector, "event_locations", None)
    ev_locs = np.asarray(raw_locs if raw_locs is not None else [], dtype=np.int64)
    valid_mask = (ev_locs >= 0) & (ev_locs < len(data))
    if ignore_spikes and n_spikes > 0 and len(ev_locs) > 0:
        valid_mask = valid_mask & (~spike_mask[np.clip(ev_locs, 0, len(data) - 1)])
    ev_times, ev_peaks, ev_amps = _extract_event_positions_and_amplitudes(
        detector, infer_data, time, ev_locs, valid_mask, direction, window_size, sampling_interval
    )
    mean_rise_ms, mean_halfdecay_ms = _extract_optional_kinetics_ms(detector)

    duration = float(time[-1] - time[0]) if len(time) > 1 else 0.0
    freq = float(len(ev_times)) / duration if duration > 0 else 0.0
    model_label = active_model.replace("\\", "/").split("/")[-1]

    if len(ev_amps) > 0:
        amps_arr = np.asarray(ev_amps, dtype=float)
        finite_amps = amps_arr[np.isfinite(amps_arr)]
        mean_amp = round(float(np.mean(finite_amps)), 4) if finite_amps.size > 0 else None
        std_amp = round(float(np.std(finite_amps)), 4) if finite_amps.size > 0 else None
    else:
        mean_amp = None
        std_amp = None

    if len(ev_times) >= 2:
        iei_arr = np.diff(np.array(ev_times)) * 1000.0
        mean_iei = round(float(np.mean(iei_arr)), 4)
        std_iei = round(float(np.std(iei_arr)), 4)
    else:
        mean_iei = None
        std_iei = None

    ev_scores, mean_score, min_score = _compute_event_scores(detector, ev_locs, valid_mask)
    u_norm = str(channel_units or "pA").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    amp_suffix = "mV" if u_norm in ("mv", "v", "uv") else "pA"

    pk_idx_arr = (
        np.clip(np.searchsorted(time, np.asarray(ev_times, dtype=float)), 0, max(0, len(data) - 1)).astype(int)
        if len(ev_times) > 0
        else np.array([], dtype=int)
    )
    if ignore_spikes and n_spikes > 0 and len(pk_idx_arr) > 0:
        keep_pk = ~spike_mask[pk_idx_arr]
        pk_idx_arr = pk_idx_arr[keep_pk]
        ev_times = [t_v for t_v, k_b in zip(ev_times, keep_pk) if k_b]
        ev_peaks = [float(data[p_i]) for p_i in pk_idx_arr]
        ev_amps = [a_v for a_v, k_b in zip(ev_amps, keep_pk) if k_b]

    sp_low = str(spiked_event_mode or "").strip().lower()
    do_reconstruct = ignore_spikes and ("exclude" not in sp_low and "subthreshold only" not in sp_low)
    if do_reconstruct and spike_eps:
        pk_idx_arr, bl_bundle, rec_map = _merge_reconstructed_spiked_events(
            data,
            time,
            sampling_rate,
            pk_idx_arr,
            spike_eps,
            direction,
            baseline_mode,
            stim_onsets,
            spike_mask,
            pre_stim_ms=baseline_window_ms,
            removal_mode=spiked_event_mode,
        )
    else:
        rec_map = {}
        bl_bundle = compute_baseline_curves_for_events(
            data=data,
            time=time,
            sampling_rate=sampling_rate,
            peak_indices=pk_idx_arr,
            polarity=direction,
            baseline_mode=baseline_mode,
            stim_onsets_s=stim_onsets,
            pre_stim_ms=baseline_window_ms,
            spike_episodes=spike_eps,
            exclusion_mask=(spike_mask if ignore_spikes else None),
        )
    bl_bundle["_removal_mode"] = spiked_event_mode
    char = characterize_detected_events(
        data=data,
        time=time,
        sampling_rate=sampling_rate,
        peak_indices=pk_idx_arr,
        polarity=direction,
        local_baselines=bl_bundle["local_baselines"],
        baseline_curves=bl_bundle["baseline_curves"],
        stim_onsets_s=stim_onsets,
        exclusion_mask=(spike_mask if ignore_spikes else None),
        extend_to_baseline=bool(extend_to_baseline or ignore_spikes),
        reconstructed_map=rec_map,
        baseline_bundle=bl_bundle,
    )
    blanked_ov = build_blanked_spike_overlays(
        data,
        time,
        spike_eps if ignore_spikes else None,
        rec_map,
        sampling_rate=sampling_rate,
        polarity=direction,
        spike_cutoff=spike_cutoff,
        stim_onsets_s=stim_onsets,
        baseline_bundle=bl_bundle,
        removal_mode=spiked_event_mode,
        event_onsets_s=char["arrays"]["event_onset_times_s"],
    )
    if do_reconstruct and rec_map:
        ev_times = list(char["arrays"]["event_times"])
        ev_peaks = list(char["arrays"]["event_peaks"])
        ev_amps = list(char["arrays"]["event_local_amplitudes"])
        freq = float(len(ev_times)) / duration if duration > 0 else 0.0
    cs = char["summary"]
    eff_rise_ms = (
        mean_rise_ms
        if mean_rise_ms is not None
        else (round(float(cs["mean_rise_time_ms"]), 4) if np.isfinite(cs["mean_rise_time_ms"]) else None)
    )

    metrics: Dict[str, Any] = {
        "Event_Count": len(ev_times),
        "Spikes_Ignored_Count": n_spikes if ignore_spikes else 0,
        "Resting_Baseline": round(float(bl_bundle["resting_baseline"]), 4),
        "Frequency_Hz": round(freq, 2),
        "Model_Used": model_label,
        f"Mean_Amplitude_{amp_suffix}": mean_amp,
        f"Std_Amplitude_{amp_suffix}": std_amp,
        "Mean_Rise_Time_ms": eff_rise_ms,
        "Mean_Tau_Rise_ms": round(float(cs["mean_tau_rise_ms"]), 4) if np.isfinite(cs["mean_tau_rise_ms"]) else None,
        "Mean_Decay_Time_ms": (
            round(float(cs["mean_decay_time_ms"]), 4) if np.isfinite(cs["mean_decay_time_ms"]) else None
        ),
        "Mean_Tau_Decay_ms": (
            round(float(cs["mean_tau_decay_ms"]), 4) if np.isfinite(cs["mean_tau_decay_ms"]) else None
        ),
        "Mean_Half_Decay_ms": mean_halfdecay_ms,
        "Mean_FWHM_ms": round(float(cs["mean_fwhm_ms"]), 4) if np.isfinite(cs["mean_fwhm_ms"]) else None,
        "Mean_AUC": round(float(cs["mean_auc"]), 4) if np.isfinite(cs["mean_auc"]) else None,
        "Total_AUC": round(float(cs["total_auc"]), 4) if np.isfinite(cs["total_auc"]) else None,
        "Mean_IEI_ms": mean_iei,
        "Std_IEI_ms": std_iei,
        "Mean_Score": mean_score,
        "Min_Score": min_score,
        **char["arrays"],
        **blanked_ov,
        "event_amplitudes": list(ev_amps),
    }
    warnings_list: List[str] = []
    if len(ev_times) == 0:
        warnings_list.append(
            "0 events detected above threshold. Verify Direction ('negative' for inward EPSC/IPSC, "
            "'positive' for depolarizing EPSP) and ensure the selected .h5 model matches this recording type."
        )

    return {
        "module_used": "miniml_events",
        "metrics": metrics,
        "warnings": warnings_list,
        "_stim_onsets": (stim_onsets.tolist() if stim_onsets is not None and len(stim_onsets) > 0 else None),
        "_event_times": ev_times,
        "_event_peaks": ev_peaks,
        "_event_scores": ev_scores,
        "_event_amplitudes": ev_amps,
        "_baseline_curve_x": bl_bundle["_baseline_curve_x"],
        "_baseline_curve_y": bl_bundle["_baseline_curve_y"],
        "_baseline_calc_windows": bl_bundle.get("_baseline_calc_windows"),
        "_event_window_starts_s": char["overlays"]["_event_window_starts_s"],
        "_event_window_ends_s": char["overlays"]["_event_window_ends_s"],
        "_event_int_x": char["overlays"]["_event_int_x"],
        "_event_int_y": char["overlays"]["_event_int_y"],
        "_event_int_base": char["overlays"]["_event_int_base"],
        "_event_fit_times": char["overlays"]["_event_fit_times"],
        "_event_fit_values": char["overlays"]["_event_fit_values"],
        **blanked_ov,
    }


_DEFAULT_CORE_PATH, _DEFAULT_MODEL_PATH = _load_saved_miniml_paths()


@AnalysisRegistry.register(
    name="miniml_events",
    label="miniML Events",
    expects_list=False,
    supported_channel_units=("pA", "nA", "uA", "A", "mV", "V", "uV"),
    requires_secondary_channel=_OPTIONAL_EVENT_TTL_CHANNEL,
    run_button=True,
    ui_params=[
        {
            "name": "miniml_core_path",
            "label": "miniML core/ Path:",
            "type": "dirpath",
            "default": _DEFAULT_CORE_PATH,
            "placeholder": "/path/to/miniML/core",
            "tooltip": (
                "Path to the miniML/core/ directory (or miniML repo root). "
                "Clone miniML from https://github.com/delvendahl/miniML"
            ),
        },
        {
            "name": "model_path",
            "label": "Model Path (.h5):",
            "type": "filepath",
            "default": _DEFAULT_MODEL_PATH,
            "placeholder": "/path/to/miniML/models/GC_lstm_model.h5",
            "tooltip": (
                "Path to the miniML Keras model file (.h5). "
                "Model files live in the miniML/models/ directory of the cloned repo."
            ),
        },
        {
            "name": "threshold",
            "label": "Prediction Threshold:",
            "type": "float",
            "default": 0.5,
            "min": 0.0,
            "max": 1.0,
            "decimals": 2,
            "tooltip": "miniML score cutoff [0, 1]. Higher = fewer false positives.",
        },
        {
            "name": "direction",
            "label": "Direction:",
            "type": "choice",
            "choices": ["negative", "positive"],
            "default": "negative",
            "default_by_clamp_mode": {"voltage_clamp": "negative", "current_clamp": "positive"},
            "tooltip": "negative = inward currents/IPSPs; positive = depolarizing EPSPs/outward currents.",
        },
        *_SHARED_EVENT_BASELINE_SPIKE_UI_PARAMS,
        {
            "name": "batch_size",
            "label": "Batch Size:",
            "type": "int",
            "default": 512,
            "min": 1,
            "max": 4096,
            "tooltip": "Inference batch size (miniML default: 512). Reduce if out of memory.",
        },
        {
            "name": "window_size",
            "label": "Window Size (samples):",
            "type": "int",
            "default": 600,
            "min": 1,
            "max": 10000,
            "tooltip": "Detection window size",
        },
        {
            "name": "rel_prom_cutoff",
            "label": "Rel. Prominence Cutoff:",
            "type": "float",
            "default": 0.25,
            "min": 0.0,
            "max": 1.0,
            "decimals": 3,
            "tooltip": "Sensitivity for overlapping events (miniML default: 0.25)",
        },
        {
            "name": "convolve_win",
            "label": "Convolve Window:",
            "type": "int",
            "default": 0,
            "min": 0,
            "max": 1000,
            "tooltip": "Smoothing window in samples (0 = automatic miniML rate-adaptive filter).",
        },
        {
            "name": "gradient_convolve_win",
            "label": "Gradient Convolve Window:",
            "type": "int",
            "default": 0,
            "min": 0,
            "max": 1000,
            "tooltip": "Gradient smoothing window in samples (0 = automatic miniML rate-adaptive filter).",
        },
        *SHARED_ARTIFACT_REJECTION_UI_PARAMS,
    ],
    plots=[
        {"type": "vlines", "data": "_stim_onsets"},
        {"type": "blanked_spike_overlay"},
        {
            "type": "fill_between",
            "x": "_event_int_x",
            "y1": "_event_int_y",
            "y2": "_event_int_base",
        },
        {
            "type": "baseline_curve_overlay",
            "times_key": "_baseline_curve_x",
            "values_key": "_baseline_curve_y",
        },
        {
            "type": "trace_overlay",
            "start_time": "_event_window_starts_s",
            "end_time": "_event_window_ends_s",
        },
        {
            "type": "event_fit_overlay",
            "times_key": "_event_fit_times",
            "values_key": "_event_fit_values",
        },
        {
            "type": "markers",
            "x": "_event_times",
            "y": "_event_peaks",
            "role": "primary",
            "symbol": "o",
            "tooltip": "miniML Detected Events",
        },
        {"type": "artifact_overlay"},
    ],
)
def run_miniml_events_wrapper(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Synaptipy registry wrapper for miniML event detection."""
    core_path_str = str(kwargs.get("miniml_core_path", "") or "").strip()
    model_path_str = str(kwargs.get("model_path", "") or "").strip()
    if not core_path_str or not model_path_str:
        missing_parts = []
        if not core_path_str:
            missing_parts.append("'miniML core/ Path'")
        if not model_path_str:
            missing_parts.append("'Model Path (.h5)'")
        raise AnalysisNotConfigured(
            f"miniML Events needs {' and '.join(missing_parts)} configured on the left before running."
        )

    stim_arr, stim_warnings = resolve_optional_event_stim_onsets(time, kwargs)
    direction = str(kwargs.get("direction", "negative"))
    work_data, _, art_mask, _, _, art_diag = prepare_artifact_corrected_trace_and_masks(
        data, time, sampling_rate, direction, kwargs, stim_onsets_s=stim_arr
    )
    out = run_miniml_detection(
        data=work_data,
        time=time,
        sampling_rate=sampling_rate,
        threshold=kwargs.get("threshold", 0.5),
        direction=kwargs.get("direction", "negative"),
        batch_size=kwargs.get("batch_size", 512),
        model_path=model_path_str,
        miniml_core_path=core_path_str,
        window_size=kwargs.get("window_size", 600),
        rel_prom_cutoff=kwargs.get("rel_prom_cutoff", 0.25),
        convolve_win=int(kwargs.get("convolve_win", 0)),
        gradient_convolve_win=int(kwargs.get("gradient_convolve_win", 0)),
        channel_units=str(kwargs.get("channel_units", "pA") or "pA"),
        baseline_mode=str(kwargs.get("baseline_mode", "Individual (Pre-Event)")),
        baseline_window_ms=float(kwargs.get("baseline_window_ms", 5.0)),
        extend_to_baseline=bool(kwargs.get("extend_to_baseline", True)),
        ignore_spikes=bool(kwargs.get("ignore_spikes", False)),
        spike_cutoff=float(kwargs.get("spike_cutoff", -20.0)),
        spike_pad_ms=float(kwargs.get("spike_pad_ms", 8.0)),
        spiked_event_mode=str(kwargs.get("spiked_event_mode", "Spike Tail Subtracted (Fit to Baseline)")),
        spike_pad_mode=str(kwargs.get("spike_pad_mode", "Auto (Derivative Knee)")),
        stim_onsets=stim_arr,
    )
    if art_mask is not None or art_diag:
        target_m = out["metrics"] if isinstance(out.get("metrics"), dict) else out
        target_m["artifact_mask"] = art_mask
        target_m.update(art_diag)
    if stim_warnings:
        out["warnings"] = list(out.get("warnings", [])) + stim_warnings
    return out
