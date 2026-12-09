# -*- coding: utf-8 -*-
"""Minimal custom analysis plugin in SynaptiPy (Comment #21 comparison).

Computes baseline-subtracted voltage integral (mV*s) and peak deflection (mV)
within [window_start_s, window_end_s] on any sweep or batch cohort.
"""

import numpy as np

from synaptipy.core.analysis.registry import AnalysisRegistry


@AnalysisRegistry.register(
    "window_deflection_auc",
    label="Window Deflection AUC",
    ui_params=[
        {
            "name": "baseline_end_s",
            "label": "Baseline End (s):",
            "type": "float",
            "default": 0.04,
            "min": 0.0,
            "max": 10.0,
        },
        {
            "name": "window_start_s",
            "label": "Window Start (s):",
            "type": "float",
            "default": 0.05,
            "min": 0.0,
            "max": 10.0,
        },
        {"name": "window_end_s", "label": "Window End (s):", "type": "float", "default": 0.45, "min": 0.0, "max": 10.0},
    ],
    plots=[
        {"type": "interactive_region", "data": ["window_start_s", "window_end_s"]},
        {"type": "hlines", "data": ["_baseline_mv"], "color": "b", "styles": ["dash"]},
        {"type": "markers", "x": "_peak_t", "y": "_peak_v", "color": "r", "symbol": "o"},
    ],
)
def compute_window_deflection_auc(
    data: np.ndarray,
    time: np.ndarray,
    sampling_rate: float,
    baseline_end_s: float = 0.04,
    window_start_s: float = 0.05,
    window_end_s: float = 0.45,
    **kwargs,
):
    base_mask = (time >= time[0]) & (time <= baseline_end_s)
    win_mask = (time >= window_start_s) & (time <= window_end_s)
    if not np.any(base_mask) or np.sum(win_mask) < 2:
        return {"module_used": "custom", "metrics": {"auc_mv_s": np.nan, "peak_deflection_mv": np.nan}}
    base_mv = float(np.mean(data[base_mask]))
    t_win, v_win = time[win_mask], data[win_mask]
    auc_mv_s = float(np.trapezoid(v_win - base_mv, t_win))
    pk_rel = int(np.argmax(np.abs(v_win - base_mv)))
    peak_deflection_mv = float(v_win[pk_rel] - base_mv)
    return {
        "module_used": "custom",
        "metrics": {
            "baseline_mv": base_mv,
            "auc_mv_s": auc_mv_s,
            "peak_deflection_mv": peak_deflection_mv,
            "_baseline_mv": base_mv,
            "_peak_t": [float(t_win[pk_rel])],
            "_peak_v": [float(v_win[pk_rel])],
        },
    }
