# src/synaptipy/application/controllers/analysis_plot_manager.py
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

from synaptipy.core.averaging import compute_time_aligned_average
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.trial_qc import assess_trial_eligibility
from synaptipy.shared.data_cache import ByteBoundedSweepCache, get_object_cache_uid, pipeline_signature

log = logging.getLogger(__name__)

_PROCESSED_PLOT_CACHE = ByteBoundedSweepCache()


@dataclass
class PlotContextTrace:
    time: np.ndarray
    data: np.ndarray
    pen_color: Tuple[int, int, int] = (200, 200, 200)


@dataclass
class PlotDataPackage:
    main_time: np.ndarray
    main_data: np.ndarray
    label: str
    units: str
    sampling_rate: float
    channel_name: str
    context_traces: List[PlotContextTrace]

    # Metadata for the widget state
    channel_id: str
    data_source: Union[int, str]
    raw_main_data: Optional[np.ndarray] = None


class AnalysisPlotManager:
    """
    Manages data retrieval and processing for Analysis Tab plotting.
    Decouples the logic of "what to plot" (filtering, averaging, preprocessing)
    from "how to plot" (PyQtGraph calls).
    """

    @staticmethod
    def _invoke_process_callback(
        callback: Any,
        data: np.ndarray,
        rate: float,
        settings: Dict,
        time_vector: np.ndarray,
        trial_index: Optional[int] = None,
    ) -> np.ndarray:
        """Invoke *callback* with ``trial_index`` when accepted, falling back to 4-arg signature."""
        try:
            out = callback(data, rate, settings, time_vector=time_vector, trial_index=trial_index)
        except TypeError:
            out = callback(data, rate, settings, time_vector=time_vector)
        return out if out is not None else data

    @staticmethod
    def _preprocess_sweep_cached(
        channel: Any,
        idx: int,
        raw_d: np.ndarray,
        raw_t: np.ndarray,
        settings: Optional[Dict],
        callback: Optional[Any],
    ) -> np.ndarray:
        """Return per-sweep preprocessed data for *idx*, reusing the byte-bounded sweep cache."""
        if not (settings and callback):
            return raw_d
        sig = pipeline_signature(settings)
        ctx_key = (get_object_cache_uid(channel), "ctx", int(idx), sig)
        cached_ctx = _PROCESSED_PLOT_CACHE.get(ctx_key)
        if cached_ctx is not None and len(cached_ctx) == len(raw_d):
            return cached_ctx
        try:
            proc_d = AnalysisPlotManager._invoke_process_callback(
                callback, raw_d, channel.sampling_rate, settings, time_vector=raw_t, trial_index=int(idx)
            )
            if isinstance(proc_d, np.ndarray):
                _PROCESSED_PLOT_CACHE.put(ctx_key, proc_d)
            return proc_d
        except Exception as exc:
            log.debug("Could not apply filter to sweep %s: %s", idx, exc)
            return raw_d

    @staticmethod
    def _build_preprocessed_average_for_plot(
        recording: Recording,
        channel: Any,
        channel_id: str,
        data_source: Union[int, str],
        filtered_indices: Optional[List[int]],
        settings: Dict,
        callback: Any,
        raw_len: int,
    ) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        """Run Trial QC -> Per-Sweep Preprocessing -> Time-Aligned Average for GUI plot parity."""
        cache_key = (
            get_object_cache_uid(recording),
            str(channel_id),
            data_source,
            tuple(sorted(filtered_indices)) if filtered_indices else (),
            pipeline_signature(settings),
        )
        cached_main = _PROCESSED_PLOT_CACHE.get(cache_key)
        if cached_main is not None and len(cached_main) == raw_len:
            return cached_main, None

        n_tr = getattr(channel, "num_trials", 0) or len(getattr(channel, "data_trials", []) or [])
        cand = sorted(list(filtered_indices)) if filtered_indices else list(range(n_tr))
        proc_traces: List[np.ndarray] = []
        proc_times: List[np.ndarray] = []
        proc_indices: List[int] = []
        for idx in cand:
            d_i = channel.get_data(idx)
            t_i = channel.get_relative_time_vector(idx)
            dec = assess_trial_eligibility(d_i, t_i, idx)
            if not dec.included or d_i is None or t_i is None:
                continue
            p_i = AnalysisPlotManager._preprocess_sweep_cached(channel, idx, d_i, t_i, settings, callback)
            proc_traces.append(np.asarray(p_i, dtype=float))
            proc_times.append(np.asarray(t_i, dtype=float))
            proc_indices.append(int(idx))

        if not proc_traces:
            return None, None
        avg = compute_time_aligned_average(proc_traces, proc_times, trial_indices=proc_indices)
        if avg.is_empty or avg.data is None or avg.time is None:
            return None, None
        _PROCESSED_PLOT_CACHE.put(cache_key, avg.data)
        return avg.data, avg.time

    @staticmethod
    def prepare_plot_data(
        recording: Recording,
        channel_id: str,
        data_source: Union[int, str],  # trial index, "average", or "waveform_average"
        preprocessing_settings: Optional[Dict] = None,
        filtered_indices: Optional[List[int]] = None,
        process_callback: Optional[Any] = None,  # Callback to self._process_signal_data
    ) -> Optional[PlotDataPackage]:
        """
        Prepares all necessary data for plotting.
        """
        if channel_id not in recording.channels:
            log.error(f"Channel {channel_id} not found in recording")
            return None

        channel = recording.channels[channel_id]

        # 1. Handle Context Traces
        context_traces = AnalysisPlotManager._get_context_traces(
            channel, filtered_indices, data_source, preprocessing_settings, process_callback
        )

        # 2. Handle Main Trace (Raw)
        main_data, main_time, data_label = AnalysisPlotManager._get_main_trace_raw(
            channel, data_source, filtered_indices
        )

        if main_data is None or main_time is None:
            return None

        unfiltered_main = np.asarray(main_data)

        # 3. Apply Preprocessing (Per-Sweep -> Average for multi-trial averages; direct for single trial)
        if preprocessing_settings and process_callback:
            if data_source in ("average", "waveform_average"):
                avg_d, avg_t = AnalysisPlotManager._build_preprocessed_average_for_plot(
                    recording,
                    channel,
                    channel_id,
                    data_source,
                    filtered_indices,
                    preprocessing_settings,
                    process_callback,
                    len(unfiltered_main),
                )
                if avg_d is not None:
                    main_data = avg_d
                    if avg_t is not None:
                        main_time = avg_t
            else:
                cache_key = (
                    get_object_cache_uid(recording),
                    str(channel_id),
                    data_source,
                    tuple(sorted(filtered_indices)) if filtered_indices else (),
                    pipeline_signature(preprocessing_settings),
                )
                cached_main = _PROCESSED_PLOT_CACHE.get(cache_key)
                if cached_main is not None and len(cached_main) == len(unfiltered_main):
                    main_data = cached_main
                else:
                    tr_idx = data_source if isinstance(data_source, int) else None
                    main_data = AnalysisPlotManager._apply_preprocessing(
                        unfiltered_main,
                        main_time,
                        channel.sampling_rate,
                        preprocessing_settings,
                        process_callback,
                        trial_index=tr_idx,
                    )
                    if isinstance(main_data, np.ndarray):
                        _PROCESSED_PLOT_CACHE.put(cache_key, main_data)

        return PlotDataPackage(
            main_time=main_time,
            main_data=main_data,
            label=data_label,
            units=channel.units or "?",
            sampling_rate=channel.sampling_rate,
            channel_name=channel.name or f"Ch {channel_id}",
            context_traces=context_traces,
            channel_id=channel_id,
            data_source=data_source,
            raw_main_data=unfiltered_main,
        )

    @staticmethod
    def _get_context_traces(
        channel: Channel,
        filtered_indices: Optional[List[int]],
        data_source: Union[int, str],
        settings: Optional[Dict],
        callback: Optional[Any],
    ) -> List[PlotContextTrace]:
        traces = []
        if not filtered_indices:
            return traces

        for idx in sorted(list(filtered_indices)):
            if isinstance(data_source, int) and idx == data_source:
                continue

            ctx_d = channel.get_data(idx)
            ctx_t = channel.get_relative_time_vector(idx)

            if ctx_d is not None and ctx_t is not None:
                ctx_d = AnalysisPlotManager._preprocess_sweep_cached(channel, idx, ctx_d, ctx_t, settings, callback)
                traces.append(PlotContextTrace(ctx_t, ctx_d))
        return traces

    @staticmethod
    def _get_main_trace_raw(
        channel: Channel, data_source: Union[int, str], filtered_indices: Optional[List[int]]
    ) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], str]:
        if data_source in ("average", "waveform_average"):
            prefix = "Waveform Average" if data_source == "waveform_average" else "Average"
            if filtered_indices:
                msg, d, t = AnalysisPlotManager._calculate_dynamic_average(channel, filtered_indices, prefix=prefix)
                if d is None:
                    log.warning(msg)
                return d, t, msg if d is not None else ""
            if isinstance(channel, Channel):
                avg = channel.get_time_aligned_average()
                return avg.data, avg.time, f"{prefix} (All)"
            return (channel.get_averaged_data(), channel.get_relative_averaged_time_vector(), f"{prefix} (All)")
        elif isinstance(data_source, int):
            return (
                channel.get_data(data_source),
                channel.get_relative_time_vector(data_source),
                f"Trial {data_source + 1}",
            )
        else:
            log.error(f"Invalid data source: {data_source}")
            return None, None, ""

    @staticmethod
    def _apply_preprocessing(
        data: np.ndarray,
        time: np.ndarray,
        rate: float,
        settings: Dict,
        callback: Any,
        trial_index: Optional[int] = None,
    ) -> np.ndarray:
        try:
            return AnalysisPlotManager._invoke_process_callback(
                callback, data, rate, settings, time_vector=time, trial_index=trial_index
            )
        except Exception as e:
            log.error(f"Failed to apply active preprocessing to main trace: {e}")
            return data

    @staticmethod
    def _calculate_dynamic_average(
        channel: Channel, indices: List[int], prefix: str = "Average"
    ) -> Tuple[str, Optional[np.ndarray], Optional[np.ndarray]]:
        active_indices = sorted(indices)
        if not active_indices:
            return "Filtered indices empty", None, None

        if isinstance(channel, Channel):
            avg = channel.get_time_aligned_average(active_indices)
            if not avg.is_empty and avg.data is not None and avg.time is not None:
                return f"{prefix} (Selected {len(avg.included_indices)})", avg.data, avg.time
            return "No valid trials for average", None, None

        first_trace = channel.get_data(active_indices[0])
        if first_trace is None:
            return "First trace is None", None, None

        sum_data = np.zeros_like(first_trace, dtype=float)
        count = 0

        for idx in active_indices:
            d = channel.get_data(idx)
            if d is not None and d.shape == sum_data.shape:
                sum_data += d
                count += 1

        if count > 0:
            data = sum_data / count
            time = channel.get_relative_time_vector(active_indices[0])
            label = f"{prefix} (Selected {count})"
            return label, data, time

        return "No valid trials for average", None, None
