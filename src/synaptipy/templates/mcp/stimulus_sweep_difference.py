"""Example of comparing voltage across sweeps using a selected stimulus trace."""

import numpy as np

from synaptipy.core.analysis.registry import AnalysisRegistry


def voltage_difference(data, ttl_sweeps, threshold):
    """Compare mean voltages while the trigger is high in the first and last sweeps."""
    if len(data) < 2 or len(ttl_sweeps) != len(data):
        return {"error": "Select at least two voltage sweeps with matching stimulus sweeps."}
    means = []
    for sweep, ttl in ((data[0], ttl_sweeps[0]), (data[-1], ttl_sweeps[-1])):
        if np.shape(sweep) != np.shape(ttl):
            return {"error": "This measurement requires sample-aligned voltage and stimulus traces."}
        selected = sweep[ttl > threshold]
        if selected.size == 0 or not np.isfinite(selected).all():
            return {"error": "No finite voltage window is available while the trigger is high."}
        means.append(float(selected.mean()))
    return {"Difference_mV": means[-1] - means[0]}


@AnalysisRegistry.register(
    "stimulus_sweep_difference",
    label="Voltage change across sweeps during trigger",
    supported_channel_units=("mV",),
    expects_list=True,
    requires_secondary_channel={"param_name": "ttl_data", "label": "Stimulus channel"},
    protocol_requirements={"families": ("optogenetic",), "requires_stimulus_timing": True},
    ui_params=[
        dict(name="trigger_threshold", type="float", label="Trigger threshold (stimulus channel units)", default=2)
    ],
)
def run_voltage_difference(data, time, sampling_rate, **kwargs):
    return voltage_difference(data, kwargs.get("ttl_data", []), kwargs.get("trigger_threshold", 2))
