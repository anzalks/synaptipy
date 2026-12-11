"""Mean response voltage minus mean baseline voltage in sweep-relative windows."""

import numpy as np

from synaptipy.core.analysis.registry import AnalysisRegistry

WINDOWS = (
    ("baseline_start", "Baseline start (s)", 0.1),
    ("baseline_end", "Baseline end (s)", 0.2),
    ("response_start", "Response start (s)", 0.6),
    ("response_end", "Response end (s)", 0.7),
)


def measure_voltage_change(data, time, baseline_start, baseline_end, response_start, response_end):
    means = []
    for start, end in ((baseline_start, baseline_end), (response_start, response_end)):
        samples = data[(time >= start) & (time < end)]
        if samples.size == 0 or not np.isfinite(samples).all():
            return {"error": "Each window must contain finite voltage samples."}
        means.append(float(samples.mean()))
    baseline, response = means
    return {"Baseline_mV": baseline, "Response_mV": response, "Delta_mV": response - baseline}


@AnalysisRegistry.register(
    name="two_window_voltage",
    label="Two-window voltage change",
    supported_channel_units=("mV",),
    expects_list=False,
    protocol_requirements={"families": ("signal_only",)},
    ui_params=[
        dict(name=name, label=label, type="float", default=default, min=0.0, max=1e9, decimals=4)
        for name, label, default in WINDOWS
    ],
    plots=[{"type": "hlines", "data": ["Baseline_mV", "Response_mV"]}],
)
def run_two_window_voltage(data, time, sampling_rate, **kwargs):
    windows = {name: kwargs.get(name, default) for name, _, default in WINDOWS}
    return measure_voltage_change(data, time, **windows)
