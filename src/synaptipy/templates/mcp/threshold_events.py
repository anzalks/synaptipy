"""Example of aligned per-event metrics and markers."""

import numpy as np

from synaptipy.core.analysis.registry import AnalysisRegistry


def threshold_crossings(data, time, threshold):
    indices = np.flatnonzero((data[:-1] < threshold) & (data[1:] >= threshold)) + 1
    return {
        "event_count": int(indices.size),
        "event_times": time[indices].tolist(),
        "event_peaks": data[indices].tolist(),
    }


@AnalysisRegistry.register(
    name="upward_threshold_crossings",
    label="Upward threshold crossings",
    supported_channel_units=("mV",),
    ui_params=[dict(name="threshold", label="Threshold (mV)", type="float", default=-20.0)],
    plots=[{"type": "markers", "x": "event_times", "y": "event_peaks"}],
)
def run_threshold_crossings(data, time, sampling_rate, **kwargs):
    return threshold_crossings(data, time, kwargs.get("threshold", -20.0))
