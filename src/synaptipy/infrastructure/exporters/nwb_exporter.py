# src/synaptipy/infrastructure/exporters/nwb_exporter.py
# -*- coding: utf-8 -*-
"""
Exporter for saving Recording data to the NWB:N 2.0 format.
Uses metadata extracted by NeoAdapter and stored in data_model objects.
"""

__author__ = "Anzal K Shahul"
__copyright__ = "Copyright 2024-, Anzal K Shahul"
__maintainer__ = "Anzal K Shahul"
__email__ = "anzalks@ncbs.res.in"

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# Ensure pynwb is installed: pip install pynwb
try:  # noqa: C901
    from pynwb import NWBHDF5IO, NWBFile, TimeSeries
    from pynwb.icephys import (
        CurrentClampSeries,
        CurrentClampStimulusSeries,
        IntracellularElectrode,
        PatchClampSeries,
        VoltageClampSeries,
        VoltageClampStimulusSeries,
    )

    try:
        from hdmf.backends.hdf5.h5_utils import H5DataIO as _H5DataIO
        from hdmf.common import DynamicTable

        H5_DATA_IO_CLS: Any = _H5DataIO
        HDMF_AVAILABLE = True
    except ImportError:
        H5_DATA_IO_CLS = None
        HDMF_AVAILABLE = False

    PYNWB_AVAILABLE = True
except ImportError:
    # Define sentinel classes if pynwb not installed, so rest of file can be parsed.
    # The export() method checks PYNWB_AVAILABLE and raises ExportError before
    # any of these classes would be instantiated.
    log_fallback = logging.getLogger(__name__)
    log_fallback.warning(
        "pynwb library not found. NWB Export functionality will be disabled. " "Install it with: pip install pynwb"
    )
    PYNWB_AVAILABLE = False
    HDMF_AVAILABLE = False
    H5_DATA_IO_CLS = None

    class NWBHDF5IO:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class NWBFile:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class TimeSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class PatchClampSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class CurrentClampSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class VoltageClampSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class CurrentClampStimulusSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class VoltageClampStimulusSeries:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")

    class IntracellularElectrode:  # type: ignore[no-redef]
        """Sentinel: pynwb not installed."""

        def __init__(self, *args, **kwargs):
            raise ImportError("pynwb is required for NWB export. Install with: pip install pynwb")


# Import from our package structure using relative paths
try:
    from ...core.data_model import Channel, Recording
    from ...shared.error_handling import ExportError
except ImportError:
    # Fallback for standalone execution or if package structure isn't fully resolved
    log_fallback = logging.getLogger(__name__)
    log_fallback.warning("Could not perform relative imports for data_model/error_handling. Using placeholders.")

    class Recording:  # type: ignore[no-redef]
        """Sentinel: package imports not resolved."""

        pass

    class Channel:  # type: ignore[no-redef]
        """Sentinel: package imports not resolved."""

        pass

    class ExportError(IOError):  # type: ignore[no-redef]
        """Sentinel: package imports not resolved."""

        pass


# Configure logging (use specific logger for this module)
log = logging.getLogger(__name__)

_NWB_NON_METRIC_KEYS = frozenset(
    {
        "metrics",
        "parameters",
        "plot_payload",
        "file",
        "file_name",
        "source_file_name",
        "source_file_path",
        "file_path",
        "group",
        "channel",
        "channel_id",
        "channel_name",
        "channel_units",
        "trial_index",
        "trial_index_used",
        "trial_count",
        "sweep",
        "analysis_type",
        "analysis",
        "analysis_name",
        "scope",
        "sampling_rate",
        "protocol",
        "recording_duration_s",
        "batch_timestamp",
        "timestamp_saved",
        "data_source_used",
        "subject_id",
        "cell_id",
        "protocol_family",
        "protocol_fingerprint",
        "protocol_source",
        "protocol_status",
        "protocol_assignment_id",
        "segment_start_s",
        "segment_end_s",
        "analysis_result_schema_version",
        "analysis_result_warnings",
        "io_time_s",
        "compute_time_s",
        "module_used",
        "schema_version",
        "selected_trial_indices",
        "selected_trial_count",
        "secondary_channel",
        "error",
        "debug_trace",
    }
)


_OPTICAL_EXPORT_UNITS = frozenset(
    {
        "df/f",
        "Δf/f",
        "δf/f",
        "df/f0",
        "Δf/f0",
        "δf/f0",
        "deltaf/f",
        "deltaf/f0",
        "%",
        "% df/f",
        "%df/f",
        "a.u.",
        "au",
        "dimensionless",
        "fluorescence",
    }
)


class NWBExporter:
    """Handles exporting Recording domain objects to NWB files."""

    # ------------------------------------------------------------------
    # Stimulus resolution helpers (3-step fallback)
    # ------------------------------------------------------------------

    @staticmethod
    def _prepare_scaled_float64(data: np.ndarray, scale: float = 1.0) -> np.ndarray:
        """Convert *data* to an owned ``float64`` array scaled by *scale* in a single allocation."""
        if scale == 1.0:
            return np.array(data, dtype=np.float64, copy=True)
        if isinstance(data, np.ndarray) and data.dtype == np.float64:
            return data * scale
        out = np.array(data, dtype=np.float64, copy=True)
        out *= scale
        return out

    @staticmethod
    def _wrap_h5_data_io(data: np.ndarray) -> Any:
        """Wrap traces with >= 1024 samples in chunked lossless gzip ``H5DataIO`` when available."""
        if H5_DATA_IO_CLS is not None and isinstance(data, np.ndarray) and data.ndim >= 1 and data.size >= 1024:
            return H5_DATA_IO_CLS(data=data, chunks=True, compression="gzip", compression_opts=4)
        return data

    @staticmethod
    def _make_stim_series(  # noqa: C901
        cmd_data: np.ndarray,
        cmd_units_raw: str,
        stim_name: str,
        description: str,
        ic_electrode: Any,
        rate: float,
        t_start: float,
        trial_idx: int,
        nwbfile: Any,
    ) -> Optional[Any]:
        """Create and register one NWB stimulus series; return it or None on failure.

        Unit conversion follows NWB best practice (SI: volts / amperes).
        Selects ``CurrentClampStimulusSeries`` for current-units commands and
        ``VoltageClampStimulusSeries`` for voltage-units commands.
        """
        units_lower = str(cmd_units_raw or "").strip().replace("\u00b5", "u").replace("\u03bc", "u").lower()
        scale = 1.0
        if units_lower in ("mv", "millivolt", "millivolts"):
            scale = 1e-3
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("v", "volt", "volts"):
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("uv", "microvolt", "microvolts"):
            scale = 1e-6
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("nv", "nanovolt", "nanovolts"):
            scale = 1e-9
            stim_unit = "volts"
            StimulusClass = VoltageClampStimulusSeries
        elif units_lower in ("a", "amp", "amps", "ampere", "amperes"):
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("ma", "milliampere", "milliamperes"):
            scale = 1e-3
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("ua", "microampere", "microamperes"):
            scale = 1e-6
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("na", "nanoampere", "nanoamperes"):
            scale = 1e-9
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        elif units_lower in ("pa", "picoampere", "picoamperes"):
            scale = 1e-12
            stim_unit = "amperes"
            StimulusClass = CurrentClampStimulusSeries
        else:
            stim_unit = units_lower or "unknown"
            StimulusClass = CurrentClampStimulusSeries  # safe default
        cmd_export = NWBExporter._prepare_scaled_float64(np.asarray(cmd_data), scale=scale)
        try:
            stim = StimulusClass(
                name=stim_name,
                data=NWBExporter._wrap_h5_data_io(cmd_export),
                unit=stim_unit,
                description=description,
                electrode=ic_electrode,
                rate=float(rate) if rate else 1000.0,
                starting_time=t_start,
                gain=1.0,
                sweep_number=np.uint64(trial_idx),
            )
            nwbfile.add_stimulus(stim)
            return stim
        except Exception as exc:
            log.warning("Could not add stimulus series '%s': %s", stim_name, exc)
            return None

    @staticmethod
    def _build_stim_from_abf_epochs(
        epochs: Any,
        trial_idx: int,
        n_samples: int,
        holding_level: float = 0.0,
        pre_epoch_samples: int = 0,
    ) -> Optional[np.ndarray]:
        """Synthesize a command waveform from ABF EpochSections metadata.

        Epoch types: 1 = step, 2 = linear ramp.
        Returns a float64 array of length *n_samples*, or None when the epoch
        data cannot produce a non-zero waveform.
        """
        try:
            if not isinstance(epochs, (list, np.ndarray)) or len(epochs) == 0 or n_samples <= 0:
                return None
            waveform = np.full(n_samples, float(holding_level), dtype=np.float64)
            cursor = max(0, min(int(pre_epoch_samples), n_samples))
            prev_level = float(holding_level)
            for ep in epochs:
                ep_dict = ep if isinstance(ep, dict) else {}
                ep_type = int(ep_dict.get("nEpochType", 0))
                if ep_type == 0:
                    continue
                level = (
                    float(ep_dict.get("fEpochInitLevel", 0.0)) + float(ep_dict.get("fEpochLevelInc", 0.0)) * trial_idx
                )
                dur = int(ep_dict.get("lEpochInitDuration", 0)) + int(ep_dict.get("lEpochDurationInc", 0)) * trial_idx
                if dur <= 0:
                    continue
                end = min(cursor + dur, n_samples)
                seg_len = end - cursor
                if seg_len <= 0:
                    break
                if ep_type == 2 and seg_len > 1:
                    waveform[cursor:end] = np.linspace(prev_level, level, seg_len, dtype=np.float64)
                else:
                    waveform[cursor:end] = level
                prev_level = level
                cursor = end
                if cursor >= n_samples:
                    break
            return waveform if np.any(waveform != 0.0) else None
        except Exception:
            return None

    @staticmethod
    def _resolve_trial_t_start(channel: Any, trial_idx: int) -> float:
        """Return per-trial start time when available, falling back to channel.t_start."""
        t_starts = getattr(channel, "t_starts", None)
        if isinstance(t_starts, (list, tuple, np.ndarray)) and 0 <= trial_idx < len(t_starts):
            try:
                return float(t_starts[trial_idx])
            except (TypeError, ValueError):
                pass
        return float(getattr(channel, "t_start", 0.0) or 0.0)

    @staticmethod
    def _build_stim_from_protocol_map(  # noqa: C901
        recording: Any,
        channel: Any,
        trial_idx: int,
        n_samples: int,
        channel_rate: float,
        t_start: float,
    ) -> Optional[Tuple[np.ndarray, str]]:
        """Synthesize a stimulus waveform from user/session ``ProtocolMap`` assignments for *trial_idx*."""
        if n_samples <= 0 or channel_rate <= 0:
            return None
        proto_map = getattr(recording, "protocol_map", None)
        if proto_map is None and hasattr(recording, "metadata") and isinstance(recording.metadata, dict):
            raw_pm = recording.metadata.get("protocol_map")
            if isinstance(raw_pm, dict):
                try:
                    from ...core.protocols import ProtocolMap

                    proto_map = ProtocolMap.from_dict(raw_pm)
                except Exception:
                    proto_map = None
        if proto_map is None or not hasattr(proto_map, "assignments_for_trial"):
            return None

        assignments = proto_map.assignments_for_trial(trial_idx, include_annotations=True)
        if not assignments:
            return None

        resp_units = str(getattr(channel, "units", "") or "").strip().lower()
        default_units = "mV" if resp_units in ("pa", "picoampere", "picoamperes", "na", "ua", "a", "amperes") else "pA"
        waveform = np.zeros(n_samples, dtype=np.float64)
        stim_units = default_units
        populated = False

        for assignment in assignments:
            a_id = str(getattr(assignment, "assignment_id", "") or "")
            if a_id.startswith("implicit-signal-only-"):
                continue
            params = getattr(assignment, "parameters", None)
            if not isinstance(params, dict):
                continue
            if params.get("auto_detected") and "stimulus_times" not in params and "step_amplitude" not in params:
                continue

            family = str(getattr(assignment, "protocol_family", "") or "").strip().lower()
            explicit_u = params.get("stimulus_units") or params.get("units")
            if explicit_u:
                stim_units = str(explicit_u)
            elif any(k in params for k in ("amplitude_mv", "voltage_mv", "holding_mv")):
                stim_units = "mV"
            elif any(k in params for k in ("amplitude_pa", "current_pa", "holding_pa")):
                stim_units = "pA"

            holding = float(
                params.get(
                    "holding_level",
                    params.get("baseline_level", params.get("holding_pa", params.get("holding_mv", 0.0))),
                )
                or 0.0
            )
            if holding != 0.0 and not populated:
                waveform.fill(holding)

            trial_indices = tuple(getattr(assignment, "trial_indices", ()) or ())
            trial_pos = trial_indices.index(trial_idx) if trial_idx in trial_indices else trial_idx

            t_seg0 = getattr(assignment, "start_time", None)
            if t_seg0 is None:
                t_seg0 = params.get("stim_start_s", params.get("start_time"))
            t_seg1 = getattr(assignment, "end_time", None)
            if t_seg1 is None:
                t_seg1 = params.get("stim_end_s", params.get("end_time"))

            i0 = 0 if t_seg0 is None else max(0, min(n_samples, int(round((float(t_seg0) - t_start) * channel_rate))))
            i1 = (
                n_samples
                if t_seg1 is None
                else max(i0, min(n_samples, int(round((float(t_seg1) - t_start) * channel_rate))))
            )

            # Case A: Step or linear ramp assignment
            has_step_key = any(
                k in params
                for k in (
                    "step_amplitude",
                    "amplitude",
                    "amplitude_pa",
                    "amplitude_mv",
                    "current_pa",
                    "voltage_mv",
                    "step_levels",
                    "trial_amplitudes",
                    "ramp_end_level",
                )
            )
            if family in ("current_step", "voltage_step", "step", "ramp") or (
                has_step_key and family not in ("single_stim", "paired_pulse", "stimulus_train", "optogenetic")
            ):
                amp: Optional[float] = None
                for tbl_key in ("trial_amplitudes", "step_levels"):
                    tbl = params.get(tbl_key)
                    if isinstance(tbl, dict):
                        if trial_idx in tbl:
                            amp = float(tbl[trial_idx])
                        elif str(trial_idx) in tbl:
                            amp = float(tbl[str(trial_idx)])
                    elif isinstance(tbl, (list, tuple)) and 0 <= trial_pos < len(tbl):
                        amp = float(tbl[trial_pos])
                if amp is None:
                    raw_base = None
                    for k_amp in (
                        "step_amplitude",
                        "amplitude_pa",
                        "amplitude_mv",
                        "current_pa",
                        "voltage_mv",
                        "amplitude",
                    ):
                        if k_amp in params and params[k_amp] is not None:
                            raw_base = float(params[k_amp])
                            break
                    if raw_base is not None:
                        inc = float(params.get("step_increment", params.get("level_increment", 0.0)) or 0.0)
                        amp = raw_base + trial_pos * inc

                if i1 > i0:
                    is_ramp = (
                        family == "ramp"
                        or str(params.get("waveform", "")).lower() == "ramp"
                        or "ramp_end_level" in params
                    )
                    if is_ramp:
                        r_start = float(params.get("ramp_start_level", holding))
                        r_end = float(params.get("ramp_end_level", holding + (amp or 0.0)))
                        waveform[i0:i1] = np.linspace(r_start, r_end, i1 - i0, dtype=np.float64)
                        populated = True
                    elif amp is not None:
                        waveform[i0:i1] = holding + amp
                        populated = True
                continue

            # Case B: Discrete pulse / paired-pulse / stimulus-train / optogenetic timings
            onsets: List[float] = []
            raw_times = params.get("stimulus_times", params.get("stim_onsets_s"))
            if isinstance(raw_times, (list, tuple, np.ndarray)) and len(raw_times) > 0:
                onsets = [float(x) for x in raw_times]
            elif family == "paired_pulse" or "isi_ms" in params or "isi_s" in params:
                t_first = float(t_seg0 if t_seg0 is not None else params.get("first_onset_s", 0.0))
                isi_s = float(params["isi_s"]) if "isi_s" in params else float(params.get("isi_ms", 50.0)) / 1000.0
                onsets = [t_first, t_first + max(0.0, isi_s)]
            elif family == "stimulus_train" or ("stim_frequency_hz" in params and "n_pulses" in params):
                t_first = float(t_seg0 if t_seg0 is not None else params.get("first_onset_s", 0.0))
                freq = float(params.get("stim_frequency_hz", 10.0))
                n_p = int(params.get("n_pulses", 1))
                if freq > 0 and n_p > 0:
                    onsets = [t_first + k / freq for k in range(n_p)]
            elif family in ("single_stim", "optogenetic") and t_seg0 is not None:
                onsets = [float(t_seg0)]

            if onsets:
                pulse_amp = float(params.get("pulse_amplitude", params.get("amplitude", 1.0)) or 1.0)
                pulse_dur_s = float(params.get("pulse_duration_ms", 1.0) or 1.0) / 1000.0
                if t_seg1 is not None and len(onsets) == 1 and float(t_seg1) > onsets[0]:
                    pulse_dur_s = float(t_seg1) - onsets[0]
                width_n = max(1, int(round(pulse_dur_s * channel_rate)))
                for onset_s in onsets:
                    p0 = int(round((onset_s - t_start) * channel_rate))
                    p1 = min(n_samples, max(p0 + 1, p0 + width_n))
                    if 0 <= p0 < n_samples:
                        waveform[p0:p1] = holding + pulse_amp
                        populated = True

        if populated and np.any(waveform != 0.0):
            return waveform, stim_units
        return None

    @staticmethod
    def _resolve_stimulus_series(
        channel: Any,
        trial_idx: int,
        recording: Any,
        ic_electrode: Any,
        channel_rate: float,
        n_samples: int,
        nwbfile: Any,
        stim_base_override: Optional[str] = None,
    ) -> "Tuple[Optional[Any], str]":
        """Resolve the stimulus series for one trial using a 3-step fallback.

        Attempt 1 - raw digitized command waveform from
            ``channel.current_data_trials[trial_idx]``.
        Attempt 2 - synthetic step/ramp waveform reconstructed from ABF epoch
            metadata stored in ``recording.metadata["abf_epochs"]``.
        Attempt 3 - ``(None, warning_string)`` noting that no waveform is
            available; the caller should append the warning to the response
            trace description.
        """
        base_lbl = stim_base_override or NWBExporter._sanitize_nwb_object_name(
            getattr(channel, "name", "") or "ch", "ch"
        )
        stim_name_base = f"{base_lbl}_stim_trial_{trial_idx:03d}"
        t_start = NWBExporter._resolve_trial_t_start(channel, trial_idx)

        # ------ Attempt 1: raw digitized command waveform ------
        raw_trials = getattr(channel, "current_data_trials", None)
        if raw_trials and trial_idx < len(raw_trials):
            cmd_data = raw_trials[trial_idx]
            if cmd_data is not None and np.asarray(cmd_data).size > 0:
                stim = NWBExporter._make_stim_series(
                    cmd_data,
                    (getattr(channel, "current_units", None) or "pA"),
                    stim_name_base,
                    "Raw digitized command waveform from acquisition hardware.",
                    ic_electrode,
                    channel_rate,
                    t_start,
                    trial_idx,
                    nwbfile,
                )
                if stim is not None:
                    return stim, ""

        # ------ Attempt 2: synthetic from ABF epoch metadata ------
        abf_epochs = None
        holding_level = 0.0
        pre_epoch_samples = 0
        if hasattr(recording, "metadata") and isinstance(recording.metadata, dict):
            abf_epochs = recording.metadata.get("abf_epochs")
            holding_level = float(recording.metadata.get("abf_holding_level", 0.0) or 0.0)
            pre_epoch_samples = int(recording.metadata.get("abf_pre_epoch_samples", 0) or 0)
        if abf_epochs is not None:
            synth = NWBExporter._build_stim_from_abf_epochs(
                abf_epochs,
                trial_idx,
                n_samples,
                holding_level=holding_level,
                pre_epoch_samples=pre_epoch_samples,
            )
            if synth is not None:
                resp_units = (
                    str(getattr(channel, "units", "") or "")
                    .strip()
                    .replace("\u00b5", "u")
                    .replace("\u03bc", "u")
                    .lower()
                )
                is_current_resp = resp_units in (
                    "pa",
                    "picoampere",
                    "picoamperes",
                    "na",
                    "nanoampere",
                    "nanoamperes",
                    "ua",
                    "microampere",
                    "microamperes",
                    "ma",
                    "milliampere",
                    "milliamperes",
                    "a",
                    "amp",
                    "amps",
                    "ampere",
                    "amperes",
                )
                synth_units = "mV" if is_current_resp else "pA"
                stim = NWBExporter._make_stim_series(
                    synth,
                    synth_units,
                    stim_name_base + "_synth",
                    "Synthetic stimulus array reconstructed from protocol metadata.",
                    ic_electrode,
                    channel_rate,
                    t_start,
                    trial_idx,
                    nwbfile,
                )
                if stim is not None:
                    return stim, ""

        # ------ Attempt 2b: synthetic from ProtocolMap metadata ------
        pm_synth = NWBExporter._build_stim_from_protocol_map(
            recording,
            channel,
            trial_idx,
            n_samples,
            channel_rate,
            t_start,
        )
        if pm_synth is not None:
            pm_wave, pm_units = pm_synth
            stim = NWBExporter._make_stim_series(
                pm_wave,
                pm_units,
                stim_name_base + "_protocol",
                "Synthetic stimulus array reconstructed from ProtocolMap metadata.",
                ic_electrode,
                channel_rate,
                t_start,
                trial_idx,
                nwbfile,
            )
            if stim is not None:
                return stim, ""

        # ------ Attempt 3: no stimulus available ------
        warning = "WARNING: No stimulus waveform captured during acquisition; command waveform is unavailable."
        return None, warning

    @staticmethod
    def _add_separated_spike_table_to_pm(
        pm: Any,
        raw: Dict[str, Any],
        chan_label: str,
        analysis_label: str,
        table_counts: Dict[str, int],
    ) -> None:
        """Write an independent ``{chan}_{analysis}_spikes`` DynamicTable when separated spikes exist."""
        sp_times_raw = raw.get("separated_spike_times")
        if sp_times_raw is None:
            return
        sp_times = np.asarray(sp_times_raw, dtype=np.float64)
        if sp_times.ndim != 1 or len(sp_times) == 0:
            return

        base_sp_name = f"{chan_label}_{analysis_label}_spikes"
        sfx = table_counts.get(base_sp_name, 0)
        table_counts[base_sp_name] = sfx + 1
        sp_tbl_name = f"{base_sp_name}_{sfx}" if sfx else base_sp_name
        n_sp = len(sp_times)

        sp_dt = DynamicTable(
            name=sp_tbl_name,
            description=f"Separated suprathreshold spikes for channel={chan_label}, analysis={analysis_label}.",
        )
        sp_dt.add_column(name="time_s", description="Action potential peak time in seconds relative to sweep onset.")
        sp_specs = (
            ("peak_value", raw.get("separated_spike_peaks"), "Raw signal value at spike peak."),
            ("threshold_value", raw.get("separated_spike_thresholds"), "Spike takeoff threshold in channel units."),
            ("amplitude", raw.get("separated_spike_amplitudes"), "Spike peak minus takeoff threshold amplitude."),
            ("half_width_ms", raw.get("separated_spike_half_widths_ms"), "Spike full-width at half-maximum (ms)."),
            ("cut_start_s", raw.get("separated_spike_cut_starts_s"), "Start of excised spike window (s)."),
            ("shoulder_end_s", raw.get("separated_spike_shoulder_ends_s"), "Spike-to-event shoulder timestamp (s)."),
            ("stim_to_peak_ms", raw.get("separated_spike_stim_to_peak_ms"), "Stimulus-to-spike-peak latency (ms)."),
            (
                "falloff_tau_ms",
                raw.get("separated_spike_falloff_taus_ms"),
                "Fitted intrinsic post-shoulder exponential fall-off time constant (ms).",
            ),
            (
                "spike_auc",
                raw.get("separated_spike_aucs"),
                "Spike and fitted exponential fall-off area under the curve (<unit>*ms).",
            ),
        )
        valid_sp_cols: List[Tuple[str, np.ndarray]] = []
        for col_n, raw_col, col_desc in sp_specs:
            if raw_col is None:
                continue
            c_arr = np.asarray(raw_col, dtype=np.float64)
            if c_arr.ndim == 1 and len(c_arr) == n_sp:
                sp_dt.add_column(name=col_n, description=col_desc)
                valid_sp_cols.append((col_n, c_arr))
        for r_i in range(n_sp):
            r_kw = {"time_s": float(sp_times[r_i])}
            for col_n, c_arr in valid_sp_cols:
                r_kw[col_n] = float(c_arr[r_i])
            sp_dt.add_row(**r_kw)
        pm.add(sp_dt)
        log.debug("NWB ProcessingModule: added separated spike table '%s' (%d rows)", sp_tbl_name, n_sp)

    @staticmethod
    def _coerce_nwb_1d_array(val: Any) -> Optional[np.ndarray]:
        """Convert *val* into a non-empty 1-D float64 array for NWB DynamicTable columns, or None."""
        if not isinstance(val, (list, tuple, np.ndarray)):
            return None
        try:
            arr = np.asarray(val, dtype=np.float64)
        except (TypeError, ValueError):
            return None
        return arr if (arr.ndim == 1 and arr.size > 0) else None

    @staticmethod
    def _sanitize_nwb_object_name(raw_name: str, fallback: str = "ch") -> str:
        """Sanitize HDF5/PyNWB object names so ``/`` or control characters never raise ValueError."""
        cleaned = re.sub(r"[/\\\x00-\x1f]+", "_", str(raw_name or "").strip()).strip("_")
        return cleaned or fallback

    @staticmethod
    def _filter_analysis_rows_for_recording(  # noqa: C901
        recording: Recording,
        analysis_results: Any,
        *,
        strict: bool = True,
    ) -> List[Dict[str, Any]]:
        """Filter *analysis_results* rows to those matching ``recording.source_file`` (preventing cross-cell bleed)."""
        raw_rows = analysis_results if isinstance(analysis_results, list) else [analysis_results]
        rows = [r for r in raw_rows if isinstance(r, dict)]
        if not rows:
            return []

        rec_src = getattr(recording, "source_file", None)
        rec_raw_str = str(rec_src or "").strip()
        if not rec_raw_str or rec_raw_str.lower() in ("unknown", "."):
            return rows

        rec_phys_str, rec_proto = rec_raw_str.split("::", 1) if "::" in rec_raw_str else (rec_raw_str, "")
        if not rec_proto:
            rec_proto = str(getattr(recording, "imported_protocol_label", "") or "").strip()
        rec_phys_canon = Path(rec_phys_str).expanduser().resolve(strict=False)
        rec_phys_name = Path(rec_phys_str).name
        rec_valid_names = {rec_phys_name, Path(rec_raw_str).name}
        if rec_proto:
            rec_valid_names.add(f"{rec_phys_name}::{rec_proto}")

        filtered: List[Dict[str, Any]] = []
        for row in rows:
            row_path = row.get("source_file_path") or row.get("file_path")
            row_name = row.get("source_file_name") or row.get("file_name") or row.get("file")
            if not row_path and not row_name:
                filtered.append(row)
                continue

            if row_path:
                rp_str = str(row_path).strip()
                rp_phys, rp_proto = rp_str.split("::", 1) if "::" in rp_str else (rp_str, "")
                if not rp_proto:
                    rp_proto = str(row.get("protocol") or "").strip()
                rp_canon = Path(rp_phys).expanduser().resolve(strict=False)
                if rp_canon != rec_phys_canon:
                    continue
                if rec_proto and rp_proto and rp_proto != rec_proto:
                    continue
                filtered.append(row)
                continue

            rn_str = str(row_name).strip()
            rn_base, rn_proto = rn_str.split("::", 1) if "::" in rn_str else (rn_str, "")
            if rn_str in rec_valid_names or Path(rn_base).name == rec_phys_name:
                if rec_proto and rn_proto and rn_proto != rec_proto:
                    continue
                filtered.append(row)

        if (
            not filtered
            and not strict
            and not Path(rec_phys_str).exists()
            and not any(r.get("source_file_path") or r.get("source_file_name") or r.get("file_path") for r in rows)
            and len({str(r.get("file_name") or r.get("file") or "") for r in rows}) == 1
        ):
            return rows
        return filtered

    @staticmethod
    def _add_curve_or_dwell_table_to_pm(
        pm: Any,
        raw: Dict[str, Any],
        chan_label: str,
        analysis_label: str,
        table_counts: Dict[str, int],
    ) -> None:
        """Write aligned 1-D curve, variance-mean, or single-channel dwell-time arrays into ``/processing/analysis``."""
        arrays = [
            (str(k), arr)
            for k, v in raw.items()
            if not str(k).startswith("_")
            and not str(k).startswith("separated_spike_")
            and (arr := NWBExporter._coerce_nwb_1d_array(v)) is not None
        ]
        if not arrays:
            return

        n_rows = len(arrays[0][1])
        aligned = [(k, a) for k, a in arrays if len(a) == n_rows]
        base_name = NWBExporter._sanitize_nwb_object_name(f"{chan_label}_{analysis_label}", "curve_table")
        suffix = table_counts.get(base_name, 0)
        table_counts[base_name] = suffix + 1
        tbl_name = f"{base_name}_{suffix}" if suffix else base_name

        dt = DynamicTable(
            name=tbl_name,
            description=f"Derived curve or dwell-time table for channel={chan_label}, analysis={analysis_label}.",
        )
        for col_name, _ in aligned:
            dt.add_column(
                name=col_name,
                description=f"Derived 1-D vector '{col_name}' exported by Synaptipy ({analysis_label}).",
            )
        for idx in range(n_rows):
            dt.add_row(**{col_name: float(col_arr[idx]) for col_name, col_arr in aligned})
        pm.add(dt)
        log.debug("NWB ProcessingModule: added curve/dwell table '%s' (%d rows)", tbl_name, n_rows)

    @staticmethod
    def _resolve_channel_for_row(recording: Optional[Recording], chan_label: str) -> Optional[Any]:
        """Locate the ``Channel`` matching *chan_label* by ID or display name."""
        if recording is None or not isinstance(getattr(recording, "channels", None), dict) or not recording.channels:
            return None
        if chan_label in recording.channels:
            return recording.channels[chan_label]
        for ch in recording.channels.values():
            if getattr(ch, "name", None) == chan_label or str(getattr(ch, "id", "")) == chan_label:
                return ch
        return next(iter(recording.channels.values()), None)

    @staticmethod
    def _extract_unit_entries_from_rows(  # noqa: C901
        rows: List[Any], recording: Optional[Recording] = None
    ) -> List[Tuple[str, str, int, np.ndarray]]:
        """Extract ``(channel_name, analysis_name, trial_index, sorted_session_spike_times)`` tuples from *rows*."""
        unit_entries: List[Tuple[str, str, int, np.ndarray]] = []
        for row_idx, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            raw = row.get("_raw_arrays") if isinstance(row.get("_raw_arrays"), dict) else {}
            metrics_d = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
            chan_label = str(row.get("channel_name") or row.get("channel") or row.get("channel_id") or "ch")
            analysis_label = str(
                row.get("analysis") or row.get("analysis_type") or row.get("analysis_name") or "spike_detection"
            )
            raw_trial = row.get("trial_index", row.get("sweep", -1))
            try:
                trial_idx = int(raw_trial) if raw_trial is not None else -1
            except (TypeError, ValueError):
                trial_idx = row_idx

            trial_offset_s = 0.0
            sweep_dur_s = 0.0
            if trial_idx >= 0 and recording is not None:
                ch_obj = NWBExporter._resolve_channel_for_row(recording, chan_label)
                if ch_obj is not None:
                    trial_offset_s = NWBExporter._resolve_trial_t_start(ch_obj, trial_idx)
                    fs_ch = float(getattr(ch_obj, "sampling_rate", 0.0) or 0.0)
                    n_smp = int(getattr(ch_obj, "num_samples", 0) or 0)
                    if fs_ch > 0 and n_smp > 0:
                        sweep_dur_s = n_smp / fs_ch

            primary_sp = raw.get("spike_times") if raw.get("spike_times") is not None else metrics_d.get("spike_times")
            for sp_raw, src_label in (
                (primary_sp, analysis_label),
                (raw.get("separated_spike_times"), f"{analysis_label}_separated_spikes"),
            ):
                if sp_raw is None:
                    continue
                sp_arr = np.asarray(sp_raw, dtype=np.float64).ravel()
                sp_arr = sp_arr[np.isfinite(sp_arr)]
                if sp_arr.size > 0:
                    if trial_offset_s > 0.0 and (sweep_dur_s <= 0.0 or float(np.max(sp_arr)) <= sweep_dur_s + 1e-6):
                        sp_arr = sp_arr + trial_offset_s
                    unit_entries.append((chan_label, src_label, trial_idx, np.sort(sp_arr)))
        return unit_entries

    @staticmethod
    def _populate_units_table(
        nwbfile: Any,
        rows: List[Any],
        recording: Optional[Recording] = None,
    ) -> None:
        """Populate top-level ``nwbfile.units`` whenever *rows* contain detected or separated spike timestamps."""
        unit_entries = NWBExporter._extract_unit_entries_from_rows(rows, recording=recording)
        if not unit_entries:
            return

        try:
            existing_cols = set(getattr(nwbfile.units, "colnames", ()) or ()) if nwbfile.units is not None else set()
            if "channel_name" not in existing_cols:
                nwbfile.add_unit_column(name="channel_name", description="Source recording channel name or identifier.")
            if "analysis_name" not in existing_cols:
                nwbfile.add_unit_column(
                    name="analysis_name", description="SynaptiPy analysis module that detected the spike times."
                )
            if "trial_index" not in existing_cols:
                nwbfile.add_unit_column(
                    name="trial_index",
                    description="Zero-based trial/sweep index (-1 when aggregated across the recording).",
                )
            for ch_lbl, an_lbl, tr_i, sp_t in unit_entries:
                nwbfile.add_unit(
                    spike_times=sp_t,
                    channel_name=ch_lbl,
                    analysis_name=an_lbl,
                    trial_index=int(tr_i),
                )
            log.debug("NWB Units table: populated %d unit row(s).", len(unit_entries))
        except Exception as exc_u:
            log.warning("NWB Units table population failed (non-fatal): %s", exc_u)

    def export(  # noqa: C901
        self,
        recording: Recording,
        output_path: Path,
        session_metadata: Dict[str, Any],
        analysis_results: Optional[Dict[str, Any]] = None,
        subject_id: Optional[str] = None,
        session_start_time: Optional[datetime] = None,
        device_description: Optional[str] = None,
    ):
        """
        Exports the given Recording object to an NWB file.

        Args:
            recording: The Recording object containing data and metadata.
            output_path: The Path object where the .nwb file will be saved.
            session_metadata: A dictionary containing user-provided or default
                              metadata required for NWBFile creation. Expected keys:
                              'session_description', 'identifier', 'session_start_time',
                              plus optional 'experimenter', 'lab', 'institution', 'session_id',
                              and Subject/Device/Electrode info.
            analysis_results: Optional dict (or list of dicts) produced by
                              ``BatchAnalysisEngine.run_batch``.  When provided,
                              discrete-event arrays stored under the
                              ``_raw_arrays`` key are written into an NWB
                              ``ProcessingModule`` as ``DynamicTable`` objects.
                              No analysis computation is re-run.

        Raises:
            ExportError: If any error occurs during the NWB file creation or writing.
        """
        if not PYNWB_AVAILABLE:
            raise ExportError("pynwb library is not installed. Cannot export to NWB.")

        source_file = getattr(recording, "source_file", None)
        log.debug("Starting NWB export for recording from: %s", getattr(source_file, "name", "Unknown Source"))
        log.debug(f"Output path: {output_path}")

        # --- Validate Recording Object ---
        if not isinstance(recording, Recording):
            raise TypeError("Invalid 'recording' object provided to NWBExporter.")
        if not hasattr(recording, "channels") or not isinstance(recording.channels, dict):
            raise ValueError("Recording object is missing 'channels' dictionary or is not a dictionary.")

        # --- Inject required metadata defaults for DANDI compliance ---
        session_metadata = dict(session_metadata)  # avoid mutating caller's dict
        if subject_id:
            session_metadata["subject_id"] = subject_id
        if session_start_time:
            session_metadata["session_start_time"] = session_start_time
        if device_description:
            session_metadata["device_description"] = device_description

        # Subject ID and Species are required by NWB/DANDI validators.
        if not session_metadata.get("subject_id"):
            raise ValueError("NWB export requires a valid 'subject_id' MINDS metadata field.")
        if not session_metadata.get("species"):
            session_metadata.setdefault("species", "unknown species")
            log.warning("NWB export: 'species' not provided; defaulting to 'unknown species'.")
        if not session_metadata.get("device_name"):
            session_metadata.setdefault("device_name", "Generic Amplifier")
            log.warning("NWB export: 'device_name' not provided; defaulting to 'Generic Amplifier'.")
        if not session_metadata.get("device_description"):
            raise ValueError("NWB export requires a valid 'device_description' MINDS metadata field.")

        # --- Validate Metadata & Prepare NWBFile ---
        required_keys = ["session_description", "identifier", "session_start_time", "subject_id", "device_description"]
        missing_keys = [key for key in required_keys if key not in session_metadata or not session_metadata[key]]
        if missing_keys:
            raise ValueError(f"Missing required NWB MINDS session metadata: {missing_keys}")

        start_time = session_metadata["session_start_time"]
        if not isinstance(start_time, datetime):
            raise ValueError(f"session_start_time must be a datetime object, got {type(start_time)}.")

        # Ensure session_start_time is timezone-aware
        if start_time.tzinfo is None or start_time.tzinfo.utcoffset(start_time) is None:
            log.warning("NWB session_start_time is timezone naive. Attempting to localize.")
            try:
                import tzlocal

                local_tz = tzlocal.get_localzone()
                start_time = start_time.replace(tzinfo=local_tz)
            except Exception:
                start_time = start_time.replace(tzinfo=timezone.utc)

        # --- Create Subject Object ---
        subject = None
        # Extract subject specific keys (assuming flattened structure from dialog or specific keys)
        subj_id = session_metadata.get("subject_id")
        if subj_id:
            try:
                from pynwb.file import Subject

                subject = Subject(
                    subject_id=subj_id,
                    species=session_metadata.get("species"),
                    sex=session_metadata.get("sex", "U"),  # Default Unknown
                    age=session_metadata.get("age"),
                    description=session_metadata.get("subject_description"),
                    genotype=session_metadata.get("genotype"),
                    weight=session_metadata.get("weight"),
                )
                log.debug(f"Created NWB Subject object for ID: {subj_id}")
            except Exception as e_subj:
                log.error(f"Failed to create Subject object: {e_subj}")
                # Continue without subject if it fails, or raise? Proceeding is safer for user exp.

        # --- Create NWB File Object ---
        try:
            # Construct notes
            notes_list = []
            if session_metadata.get("notes"):
                notes_list.append(session_metadata["notes"])

            # Append technical details to notes
            source_file_name = getattr(recording, "source_file", Path("Unknown")).name
            notes_list.append(f"Original file: {source_file_name}")
            if getattr(recording, "imported_protocol_label", None):
                notes_list.append(f"Imported protocol label: {recording.imported_protocol_label}")

            # Recording temperature for FAIR / Q10 compliance.
            # Precedence: explicit session_metadata > recording attribute > recording.metadata dict.
            # Do not fabricate a room-temperature value when temperature was not specified.
            raw_rec_temp = (
                session_metadata.get("recording_temperature")
                if session_metadata.get("recording_temperature") is not None
                else (
                    getattr(recording, "recording_temperature", None)
                    if getattr(recording, "recording_temperature", None) is not None
                    else recording.metadata.get("recording_temperature")
                )
            )
            rec_temp_val: Optional[float] = None
            if raw_rec_temp is not None:
                try:
                    parsed_t = float(raw_rec_temp)
                    if np.isfinite(parsed_t):
                        rec_temp_val = parsed_t
                except (TypeError, ValueError):
                    rec_temp_val = None
            if rec_temp_val is not None:
                notes_list.append(
                    f"Recording temperature: {rec_temp_val:.1f} degC "
                    "(account for Q10 kinetic scaling when comparing across preparations)"
                )
            else:
                notes_list.append("Recording temperature: not specified")

            ljp_mv = session_metadata.get(
                "liquid_junction_potential_mv",
                recording.metadata.get("liquid_junction_potential_mv"),
            )
            if ljp_mv is not None:
                try:
                    notes_list.append(f"Liquid junction potential (mV): {float(ljp_mv):.3f}")
                except (TypeError, ValueError):
                    pass

            if session_metadata.get("filter_params"):
                notes_list.append(f"Digital filter provenance: {session_metadata['filter_params']}")

            notes_combined = "\n".join(notes_list)

            nwbfile = NWBFile(
                session_description=session_metadata["session_description"],
                identifier=session_metadata["identifier"],
                session_start_time=start_time,
                experimenter=session_metadata.get("experimenter"),
                lab=session_metadata.get("lab"),
                institution=session_metadata.get("institution"),
                session_id=session_metadata.get("session_id"),
                notes=notes_combined,
                subject=subject,  # Attach Subject
            )

            # --- Device ---
            # Prefer metadata from dialog, fallback to recording metadata, then defaults
            dev_name = (
                session_metadata.get("device_name") or recording.metadata.get("device_name") or "Generic Amplifier"
            )
            dev_descr = (
                session_metadata.get("device_description")
                or recording.metadata.get("device_description")
                or "Electrophysiology amplifier"
            )
            dev_manu = (
                session_metadata.get("device_manufacturer")
                or recording.metadata.get("device_manufacturer")
                or "Unknown"
            )

            device = nwbfile.create_device(name=dev_name, description=dev_descr, manufacturer=dev_manu)
            log.debug(f"Using device: {device.name}")

            # --- Electrode Defaults ---
            # Defaults from dialog
            elec_desc_def = session_metadata.get("electrode_description_default", "Recording Pipette")
            elec_loc_def = session_metadata.get("electrode_location_default", "Unknown")
            elec_filt_def = session_metadata.get("electrode_filtering_default", "unknown")

            # --- Add Channels ---
            num_channels_processed = 0
            total_series_written = 0
            had_nonempty_trial = False
            icr_rows_by_trial: Dict[int, List[int]] = {}
            seq_stim_type_detected = "unknown"
            used_chan_bases: set = set()
            if not recording.channels:
                log.warning("Recording contains no channels to export.")

            for chan_id, channel in recording.channels.items():
                if not isinstance(channel, Channel):
                    continue
                n_trials = getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", None) or [])
                if n_trials <= 0:
                    continue

                raw_base = self._sanitize_nwb_object_name(channel.name or str(chan_id), f"ch_{chan_id}")
                chan_ts_base = (
                    f"{raw_base}_{self._sanitize_nwb_object_name(str(chan_id), 'id')}"
                    if raw_base in used_chan_bases
                    else raw_base
                )
                used_chan_bases.add(chan_ts_base)

                log.debug(f"Processing channel '{channel.name}' (ID: {chan_id})")
                raw_chan_unit = str(getattr(channel, "units", "unknown") or "unknown").strip()
                is_optical_channel = raw_chan_unit.lower() in _OPTICAL_EXPORT_UNITS
                ic_electrode = None
                if not is_optical_channel:
                    # --- Create/Get IntracellularElectrode ---
                    electrode_name = f"electrode_{self._sanitize_nwb_object_name(str(chan_id), '0')}"

                    # Check for specific channel overrides (if any in future) -> currently use defaults from dialog
                    # unless channel object has specific metadata populated
                    ic_desc = getattr(channel, "electrode_description", None) or elec_desc_def
                    ic_loc = getattr(channel, "electrode_location", None) or elec_loc_def
                    ic_filt = getattr(channel, "electrode_filtering", None) or elec_filt_def

                    # Extract electrode resistance and seal from channel metadata
                    # These are stored as strings (e.g., "10 MOhm", "5 GOhm") in data_model
                    ic_resistance = getattr(channel, "electrode_resistance", None)
                    ic_seal = getattr(channel, "electrode_seal", None)

                    # Since we iterate, check if electrode exists (though unique per channel usually)
                    if electrode_name in nwbfile.icephys_electrodes:
                        ic_electrode = nwbfile.icephys_electrodes[electrode_name]
                    else:
                        try:
                            # Build electrode parameters dict
                            electrode_params = {
                                "name": electrode_name,
                                "description": str(ic_desc),
                                "device": device,
                                "location": str(ic_loc),
                                "filtering": str(ic_filt),
                            }

                            # Add optional resistance and seal if available
                            if ic_resistance is not None:
                                electrode_params["resistance"] = str(ic_resistance)
                            if ic_seal is not None:
                                electrode_params["seal"] = str(ic_seal)

                            ic_electrode = nwbfile.create_icephys_electrode(**electrode_params)
                        except Exception as e_elec:
                            log.error(f"Failed to create electrode '{electrode_name}': {e_elec}")
                            continue

                # --- Create TimeSeries / PatchClampSeries ---
                for trial_idx in range(n_trials):
                    was_unloaded = bool(
                        getattr(channel, "loader", None) is not None
                        and (
                            not getattr(channel, "data_trials", None)
                            or trial_idx >= len(channel.data_trials)
                            or channel.data_trials[trial_idx] is None
                        )
                    )
                    trial_data = (
                        channel.get_data(trial_idx)
                        if hasattr(channel, "get_data")
                        else (channel.data_trials[trial_idx] if trial_idx < len(channel.data_trials) else None)
                    )
                    if trial_data is None or trial_data.size == 0:
                        continue
                    had_nonempty_trial = True

                    ts_name = f"{chan_ts_base}_trial_{trial_idx:03d}"
                    ts_desc = f"Raw data for channel '{channel.name}', trial {trial_idx + 1}"
                    channel_rate = getattr(channel, "sampling_rate", recording.sampling_rate)
                    trial_t_start = NWBExporter._resolve_trial_t_start(channel, trial_idx)

                    if is_optical_channel:
                        opt_data = NWBExporter._prepare_scaled_float64(trial_data, scale=1.0)
                        if was_unloaded:
                            if hasattr(channel, "evict_loaded_trial"):
                                channel.evict_loaded_trial(trial_idx)
                            elif trial_idx < len(channel.data_trials):
                                channel.data_trials[trial_idx] = None
                        try:
                            opt_ts = TimeSeries(
                                name=ts_name,
                                description=ts_desc,
                                data=NWBExporter._wrap_h5_data_io(opt_data),
                                unit=raw_chan_unit or "a.u.",
                                rate=float(channel_rate) if channel_rate else 1.0,
                                starting_time=trial_t_start,
                                conversion=1.0,
                            )
                            nwbfile.add_acquisition(opt_ts)
                            total_series_written += 1
                        except Exception as e_opt:
                            log.error(f"Failed to add optical/generic series '{ts_name}': {e_opt}")
                        continue

                    units = (
                        str(getattr(channel, "units", "unknown") or "unknown")
                        .strip()
                        .replace("\u00b5", "u")
                        .replace("\u03bc", "u")
                        .lower()
                    )

                    # --- SI unit conversion and series class selection ---
                    # NWB best practice: store data directly in SI base units (volts, amperes)
                    # with conversion=1.0 so that value_SI = data * conversion is exact and
                    # never double-scaled by downstream NWB/DANDI/Neo readers.
                    conversion = 1.0
                    scale_si = 1.0
                    SeriesClass = PatchClampSeries  # fallback

                    if units in ("mv", "millivolt", "millivolts"):
                        scale_si = 1e-3  # mV -> V
                        final_units = "volts"
                        SeriesClass = CurrentClampSeries
                    elif units in ("v", "volt", "volts"):
                        final_units = "volts"
                        SeriesClass = CurrentClampSeries
                    elif units in ("uv", "microvolt", "microvolts"):
                        scale_si = 1e-6  # uV -> V
                        final_units = "volts"
                        SeriesClass = CurrentClampSeries
                    elif units in ("nv", "nanovolt", "nanovolts"):
                        scale_si = 1e-9  # nV -> V
                        final_units = "volts"
                        SeriesClass = CurrentClampSeries
                    elif units in ("pa", "picoampere", "picoamperes"):
                        scale_si = 1e-12  # pA -> A
                        final_units = "amperes"
                        SeriesClass = VoltageClampSeries
                    elif units in ("na", "nanoampere", "nanoamperes"):
                        scale_si = 1e-9  # nA -> A
                        final_units = "amperes"
                        SeriesClass = VoltageClampSeries
                    elif units in ("ua", "microampere", "microamperes"):
                        scale_si = 1e-6  # uA -> A
                        final_units = "amperes"
                        SeriesClass = VoltageClampSeries
                    elif units in ("ma", "milliampere", "milliamperes"):
                        scale_si = 1e-3  # mA -> A
                        final_units = "amperes"
                        SeriesClass = VoltageClampSeries
                    elif units in ("a", "amp", "amps", "ampere", "amperes"):
                        final_units = "amperes"
                        SeriesClass = VoltageClampSeries
                    else:
                        final_units = getattr(channel, "units", "unknown")
                        log.warning(
                            "Unrecognised channel units '%s' for '%s'. Using generic PatchClampSeries.",
                            units,
                            channel.name,
                        )

                    export_data = NWBExporter._prepare_scaled_float64(trial_data, scale=scale_si)
                    n_export_samples = int(export_data.size)
                    if was_unloaded:
                        if hasattr(channel, "evict_loaded_trial"):
                            channel.evict_loaded_trial(trial_idx)
                        elif trial_idx < len(channel.data_trials):
                            channel.data_trials[trial_idx] = None

                    # --- Stimulus Series (3-step fallback) ---
                    stim_series, stim_note = NWBExporter._resolve_stimulus_series(
                        channel,
                        trial_idx,
                        recording,
                        ic_electrode,
                        float(channel_rate) if channel_rate else 1000.0,
                        n_export_samples,
                        nwbfile,
                        stim_base_override=chan_ts_base,
                    )
                    if stim_note:
                        ts_desc = ts_desc + " " + stim_note

                    try:
                        series_kwargs = dict(
                            name=ts_name,
                            description=ts_desc,
                            data=NWBExporter._wrap_h5_data_io(export_data),
                            unit=final_units,
                            electrode=ic_electrode,
                            rate=float(channel_rate) if channel_rate else 1000.0,
                            starting_time=trial_t_start,
                            gain=1.0,
                            sweep_number=np.uint64(trial_idx),
                            conversion=conversion,
                        )
                        time_series = SeriesClass(**series_kwargs)
                        nwbfile.add_acquisition(time_series)
                        total_series_written += 1

                        if seq_stim_type_detected == "unknown":
                            if SeriesClass is CurrentClampSeries:
                                seq_stim_type_detected = "current_clamp"
                            elif SeriesClass is VoltageClampSeries:
                                seq_stim_type_detected = "voltage_clamp"

                        # --- Relational linking via IntracellularRecordingsTable ---
                        try:
                            _icr_kwargs: Dict[str, Any] = dict(
                                electrode=ic_electrode,
                                response=time_series,
                                response_start_index=0,
                                response_index_count=n_export_samples,
                            )
                            if stim_series is not None:
                                raw_stim_arr = getattr(stim_series.data, "data", stim_series.data)
                                _icr_kwargs["stimulus"] = stim_series
                                _icr_kwargs["stimulus_start_index"] = 0
                                _icr_kwargs["stimulus_index_count"] = int(len(raw_stim_arr))
                            icr_row = nwbfile.add_intracellular_recording(**_icr_kwargs)
                            icr_rows_by_trial.setdefault(int(trial_idx), []).append(int(icr_row))
                        except Exception as e_icr:
                            log.debug(
                                "Could not add intracellular_recording entry for '%s': %s",
                                ts_name,
                                e_icr,
                            )
                    except Exception as e_ts:
                        log.error(f"Failed to add series '{ts_name}': {e_ts}")
                        continue

                num_channels_processed += 1

            # --- NWB 2.x Sweep Grouping: Simultaneous channels per trial -> Sequential sweep table ---
            if icr_rows_by_trial:
                try:
                    sim_rows: List[int] = []
                    for tr_key in sorted(icr_rows_by_trial.keys()):
                        sim_r = nwbfile.add_icephys_simultaneous_recording(recordings=icr_rows_by_trial[tr_key])
                        sim_rows.append(int(sim_r))
                    seq_row = nwbfile.add_icephys_sequential_recording(
                        simultaneous_recordings=sim_rows,
                        stimulus_type=seq_stim_type_detected,
                    )
                    rep_row = nwbfile.add_icephys_repetition(sequential_recordings=[int(seq_row)])
                    nwbfile.add_icephys_experimental_condition(repetitions=[int(rep_row)])
                except Exception as e_rep:
                    log.debug("NWB icephys simultaneous/sequential/repetition grouping skipped: %s", e_rep)

            if had_nonempty_trial and total_series_written == 0:
                raise ExportError("All recording channels failed to export into NWB acquisition series.")
            if num_channels_processed == 0:
                log.warning("No valid channels exported.")

            # --- Top-Level Units Table & Analysis Embedding (ProcessingModule) ---
            # Filter analysis rows to this source recording to prevent cross-cell contamination.
            filtered_analysis_rows: List[Dict[str, Any]] = (
                NWBExporter._filter_analysis_rows_for_recording(recording, analysis_results, strict=False)
                if analysis_results is not None
                else []
            )
            if filtered_analysis_rows:
                NWBExporter._populate_units_table(nwbfile, filtered_analysis_rows, recording=recording)
            if filtered_analysis_rows and HDMF_AVAILABLE:
                rows = filtered_analysis_rows
                try:
                    pm = nwbfile.create_processing_module(
                        name="analysis",
                        description="Batch analysis results produced by Synaptipy BatchAnalysisEngine.",
                    )
                    _table_counts: Dict[str, int] = {}
                    for row in rows:
                        raw = row.get("_raw_arrays") if isinstance(row, dict) else None
                        if not isinstance(raw, dict) and isinstance(row, dict) and isinstance(row.get("metrics"), dict):
                            raw = row["metrics"].get("_raw_arrays")
                        if not isinstance(raw, dict):
                            continue
                        chan_label = row.get("channel_name") or row.get("channel") or row.get("channel_id") or "ch"
                        analysis_label = (
                            row.get("analysis") or row.get("analysis_type") or row.get("analysis_name") or "events"
                        )
                        safe_chan_lbl = NWBExporter._sanitize_nwb_object_name(str(chan_label), "ch")
                        safe_ana_lbl = NWBExporter._sanitize_nwb_object_name(str(analysis_label), "events")
                        NWBExporter._add_separated_spike_table_to_pm(
                            pm, raw, safe_chan_lbl, safe_ana_lbl, _table_counts
                        )
                        event_times = (
                            raw.get("peak_times")
                            if "event_aucs" in raw and "peak_times" in raw
                            else raw.get("event_times")
                        )
                        if event_times is None:
                            event_times = raw.get("spike_times")
                        event_amplitudes = raw.get("event_local_amplitudes")
                        if event_amplitudes is None:
                            event_amplitudes = raw.get("event_amplitudes")
                        if event_amplitudes is None:
                            event_amplitudes = raw.get("spike_amplitudes")
                        if event_times is None:
                            NWBExporter._add_curve_or_dwell_table_to_pm(
                                pm, raw, safe_chan_lbl, safe_ana_lbl, _table_counts
                            )
                            continue
                        base_name = f"{safe_chan_lbl}_{safe_ana_lbl}"
                        suffix = _table_counts.get(base_name, 0)
                        _table_counts[base_name] = suffix + 1
                        tbl_name = f"{base_name}_{suffix}" if suffix else base_name

                        times_arr = np.asarray(event_times, dtype=np.float64)
                        n_ev_rows = len(times_arr)
                        if n_ev_rows == 0:
                            continue
                        dt = DynamicTable(
                            name=tbl_name,
                            description=(f"Discrete events for channel={chan_label}, " f"analysis={analysis_label}."),
                        )
                        dt.add_column(name="time_s", description="Event peak time in seconds relative to sweep onset.")
                        raw_ev_types = raw.get("event_types")
                        ev_type_list: Optional[List[str]] = None
                        if isinstance(raw_ev_types, (list, tuple, np.ndarray)) and len(raw_ev_types) == n_ev_rows:
                            ev_type_list = [
                                str(x)
                                for x in (
                                    raw_ev_types.tolist() if isinstance(raw_ev_types, np.ndarray) else raw_ev_types
                                )
                            ]
                            dt.add_column(
                                name="entity_type",
                                description=(
                                    "Synaptic event extraction identity "
                                    "(subthreshold, spike_tail_subtracted, sharp_vertical_cut)."
                                ),
                            )
                        extra_nwb_specs = (
                            ("amplitude", event_amplitudes, "Baseline-subtracted event amplitude in channel units."),
                            (
                                "fitted_amplitude",
                                raw.get("event_fitted_amplitudes"),
                                "Fitted rise-and-decay curve peak amplitude in channel units.",
                            ),
                            ("peak_value", raw.get("event_peaks"), "Raw signal value at event peak."),
                            (
                                "summated_peak",
                                raw.get("event_raw_summated_peaks"),
                                "Observed raw summated trace extremum prior to sequential baseline peeling.",
                            ),
                            (
                                "peeled_peak_rest",
                                raw.get("event_peeled_rest_peaks"),
                                "Sequentially peeled isolated event amplitude projected onto resting baseline.",
                            ),
                            (
                                "summated_time_s",
                                raw.get("event_raw_summated_times_s"),
                                "Timestamp of the un-peeled raw summated peak (s).",
                            ),
                            (
                                "local_baseline",
                                raw.get("event_baselines"),
                                "Local pre-event baseline in channel units.",
                            ),
                            ("stim_to_peak_ms", raw.get("event_stim_to_peak_ms"), "Stimulus-to-peak latency (ms)."),
                            ("onset_to_peak_ms", raw.get("event_onset_to_peak_ms"), "Event onset-to-peak time (ms)."),
                            ("rise_time_10_90_ms", raw.get("event_rise_times_ms"), "10-90% rise time (ms)."),
                            ("tau_rise_ms", raw.get("event_tau_rise_ms"), "Exponential rise time constant (ms)."),
                            ("decay_time_90_10_ms", raw.get("event_decay_times_ms"), "90-10% decay time (ms)."),
                            ("tau_decay_ms", raw.get("event_tau_decay_ms"), "Exponential decay time constant (ms)."),
                            ("tau_fast_ms", raw.get("event_tau_fast_ms"), "Fast bi-exponential decay constant (ms)."),
                            ("tau_slow_ms", raw.get("event_tau_slow_ms"), "Slow bi-exponential decay constant (ms)."),
                            ("fwhm_ms", raw.get("event_fwhm_ms"), "Full-width at half-maximum (ms)."),
                            ("auc", raw.get("event_aucs"), "Event area under the curve (<unit>*ms)."),
                            ("charge", raw.get("event_charges"), "Signed event integral (<unit>*s)."),
                        )
                        valid_extra_cols: List[Tuple[str, np.ndarray]] = []
                        for col_n, raw_col, col_desc in extra_nwb_specs:
                            if raw_col is None:
                                continue
                            c_arr = NWBExporter._coerce_nwb_1d_array(raw_col)
                            if c_arr is not None and len(c_arr) == n_ev_rows:
                                dt.add_column(name=col_n, description=col_desc)
                                valid_extra_cols.append((col_n, c_arr))
                        for r_idx in range(n_ev_rows):
                            row_kw: Dict[str, Any] = {"time_s": float(times_arr[r_idx])}
                            if ev_type_list is not None:
                                row_kw["entity_type"] = ev_type_list[r_idx]
                            for col_n, c_arr in valid_extra_cols:
                                row_kw[col_n] = float(c_arr[r_idx])
                            dt.add_row(**row_kw)
                        pm.add(dt)
                        log.debug("NWB ProcessingModule: added table '%s' (%d rows)", tbl_name, len(times_arr))

                    scalar_rows: List[Tuple[str, str, str, float]] = []
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        chan_label = str(row.get("channel_name") or row.get("channel") or "ch")
                        analysis_label = str(
                            row.get("analysis") or row.get("analysis_type") or row.get("analysis_name") or "summary"
                        )
                        metrics_map = row.get("metrics") if isinstance(row.get("metrics"), dict) else row
                        for m_key, m_val in metrics_map.items():
                            if str(m_key).startswith("_") or m_key in _NWB_NON_METRIC_KEYS:
                                continue
                            if isinstance(m_val, (int, float, np.integer, np.floating)) and not isinstance(
                                m_val, (bool, np.bool_)
                            ):
                                f_val = float(m_val)
                                if np.isfinite(f_val):
                                    scalar_rows.append((chan_label, analysis_label, str(m_key), f_val))
                    if scalar_rows:
                        summary_dt = DynamicTable(
                            name="scalar_metrics",
                            description="Scalar electrophysiology metrics exported by Synaptipy.",
                        )
                        summary_dt.add_column(name="channel", description="Channel identifier or name.")
                        summary_dt.add_column(name="analysis", description="Analysis identifier.")
                        summary_dt.add_column(name="metric", description="Metric name.")
                        summary_dt.add_column(name="value", description="Numeric metric value.")
                        for ch_s, an_s, mk_s, mv_f in scalar_rows:
                            summary_dt.add_row(channel=ch_s, analysis=an_s, metric=mk_s, value=mv_f)
                        pm.add(summary_dt)
                except Exception as e_pm:
                    log.warning("NWB analysis ProcessingModule failed (non-fatal): %s", e_pm)

            # --- Preprocessing History Export (FAIR Compliance) ---
            # Export any logged preprocessing steps to NWB for reproducibility
            if "processing_history" in recording.metadata and HDMF_AVAILABLE:
                try:
                    history = recording.metadata["processing_history"]
                    if history and isinstance(history, list):
                        # Create preprocessing module if it doesn't exist
                        if "preprocessing" not in nwbfile.processing:
                            preproc_module = nwbfile.create_processing_module(
                                name="preprocessing", description="Signal preprocessing steps applied in Synaptipy"
                            )
                        else:
                            preproc_module = nwbfile.processing["preprocessing"]

                        # ``DynamicTable`` is imported at module level when
                        # HDMF is available.  Importing it locally here would
                        # make it a function-local name and prevent the
                        # analysis-results table above from being created.
                        from hdmf.common import VectorData

                        timestamps = VectorData(
                            name="timestamp",
                            description="ISO timestamp when preprocessing was applied",
                            data=[str(step.get("timestamp", "")) for step in history],
                        )
                        operations = VectorData(
                            name="operation",
                            description="Name of preprocessing operation (e.g., lowpass, baseline_subtract)",
                            data=[str(step.get("operation", "")) for step in history],
                        )
                        parameters = VectorData(
                            name="parameters",
                            description="JSON-encoded parameters for the operation",
                            data=[
                                json.dumps(step.get("parameters", {}), sort_keys=True, default=str) for step in history
                            ],
                        )

                        preproc_table = DynamicTable(
                            name="preprocessing_steps",
                            description="Log of all preprocessing operations applied to this recording",
                            columns=[timestamps, operations, parameters],
                        )
                        preproc_module.add(preproc_table)
                        log.debug(f"NWB: Exported {len(history)} preprocessing steps")
                except Exception as e_preproc:
                    log.warning("Failed to export preprocessing history (non-fatal): %s", e_preproc)

            # --- Write File ---
            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            log.debug(f"Writing NWB to: {output_path}")
            with NWBHDF5IO(str(output_path), "w") as io:
                io.write(nwbfile)

            # --- pynwb post-write validation ---
            # Validate the written file to flag DANDI-compliance issues.
            # Done after the write so that container_source is already set
            # on the nwbfile object (avoids "Cannot change container_source" error).
            try:
                from pynwb import validate as pynwb_validate

                with NWBHDF5IO(str(output_path), "r") as _io_val:
                    _validation_errors = pynwb_validate(io=_io_val)

                if _validation_errors:
                    err_lines = "\n  ".join(str(e) for e in _validation_errors)
                    log.warning(
                        "NWB validation found %d issue(s) - file may not be DANDI-compliant:\n  %s",
                        len(_validation_errors),
                        err_lines,
                    )
                else:
                    log.info("NWB validation passed (0 errors).")
            except ImportError:
                log.debug("pynwb.validate not available; skipping post-write validation.")
            except Exception as exc_val:
                log.warning("NWB validation step raised an unexpected error: %s", exc_val)

            log.info("NWB export complete.")

        except Exception as e:
            log.error(f"NWB Export failed: {e}", exc_info=True)
            raise ExportError(f"Failed to export to NWB: {e}") from e
