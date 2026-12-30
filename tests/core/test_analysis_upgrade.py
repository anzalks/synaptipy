# tests/core/test_analysis_upgrade.py
from unittest.mock import MagicMock

import numpy as np

from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.firing_dynamics import calculate_bursts_logic, calculate_fi_curve
from synaptipy.core.analysis.passive_properties import run_rin_analysis_wrapper
from synaptipy.core.analysis.single_spike import run_spike_detection_wrapper


# --- 1. Batch Engine Update Tests ---
def test_batch_engine_channel_set_scope():
    """Test that BatchAnalysisEngine correctly aggregates trials for scope='channel_set'."""
    # Mock NeoAdapter and Channel
    mock_channel = MagicMock()
    mock_channel.num_trials = 3
    mock_channel.get_data.side_effect = [np.array([1, 2]), np.array([3, 4]), np.array([5, 6])]
    mock_channel.get_relative_time_vector.side_effect = [np.array([0, 1]), np.array([0, 1]), np.array([0, 1])]

    mock_recording = MagicMock()
    mock_recording.channels = {"Ch1": mock_channel}

    mock_adapter = MagicMock()
    mock_adapter.read_recording.return_value = mock_recording

    engine = BatchAnalysisEngine(neo_adapter=mock_adapter)

    # Define a dummy analysis function
    mock_analysis = MagicMock(return_value={"result": "ok"})
    from synaptipy.core.analysis.registry import AnalysisRegistry

    # Register dummy analysis
    AnalysisRegistry.register("dummy_set_analysis")(mock_analysis)

    pipeline = [{"analysis": "dummy_set_analysis", "scope": "channel_set", "params": {"p": 1}}]

    # Run batch
    from pathlib import Path

    results = engine.run_batch([Path("test.abf")], pipeline)

    # Verify aggregation
    assert not results.empty
    assert len(results) == 1
    assert results.iloc[0]["trial_count"] == 3

    # Verify analysis function was called with lists
    mock_analysis.assert_called_once()
    args, _ = mock_analysis.call_args
    data_list, time_list, _ = args
    assert len(data_list) == 3
    assert len(time_list) == 3
    assert np.array_equal(data_list[0], np.array([1, 2]))


# --- 2. Excitability Analysis Tests ---
def test_calculate_fi_curve():
    """Test F-I curve calculation."""
    # Create synthetic sweeps: 0 spikes, 2 spikes, 5 spikes
    # We need to simulate spikes. Simple way: threshold crossing.
    t = np.linspace(0, 1, 1000)

    # Sweep 1: 0 spikes (flat line)
    s1 = np.zeros_like(t)

    def add_spike(s, idx):
        # 2 samples rise from 0 to 100
        # 2 samples fall from 100 to 0
        s[idx - 2 : idx] = np.linspace(0, 50, 2)
        s[idx] = 100
        s[idx + 1 : idx + 3] = np.linspace(50, 0, 2)

    # Sweep 2: 2 spikes
    s2 = np.zeros_like(t)
    add_spike(s2, 200)
    add_spike(s2, 600)

    # Sweep 3: 5 spikes
    s3 = np.zeros_like(t)
    indices = [100, 300, 500, 700, 900]
    for idx in indices:
        add_spike(s3, idx)

    sweeps = [s1, s2, s3]
    times = [t, t, t]
    currents = [0, 10, 20]  # pA

    result = calculate_fi_curve(sweeps, times, current_steps=currents, threshold=10.0, refractory_ms=5.0)

    assert result["rheobase_pa"] == 10
    assert result["spike_counts"] == [0, 2, 5]
    # Primary frequencies use uniform stimulus-step rate (count / 1.0 s): [0.0, 2.0, 5.0] Hz
    # Regression from rheobase (10 pA -> 2.0 Hz, 20 pA -> 5.0 Hz) gives fi_slope = 0.30 Hz/pA
    assert result["fi_slope"] is not None
    assert np.isclose(result["fi_slope"], 0.30, atol=0.02)
    assert np.allclose(result["instantaneous_isi_frequencies"], [0.0, 2.5, 5.0], atol=0.02)


# --- 3. Spike Shape Statistics Tests ---
def test_spike_shape_stats():
    """Test that spike detection wrapper returns aggregated stats."""
    t = np.linspace(0, 1, 10000)  # 10kHz
    _dt = t[1] - t[0]  # noqa: F841
    data = np.zeros_like(t)

    # Create a spike
    # Simple triangle spike
    peak_idx = 5000
    data[peak_idx - 10 : peak_idx] = np.linspace(-60, 20, 10)  # Rise
    data[peak_idx : peak_idx + 10] = np.linspace(20, -60, 10)  # Fall

    result = run_spike_detection_wrapper(data, t, 10000.0, threshold=0.0)
    metrics = result["metrics"]

    assert metrics["spike_count"] == 1
    # Check for stats keys
    assert "amplitude_mean" in metrics
    assert "half_width_mean" in metrics
    # Since only 1 spike, std should be 0
    assert metrics["amplitude_std"] == 0.0


# --- 4. Burst Analysis Tests ---
def test_burst_detection():
    """Test burst detection logic."""
    # Create spike times: Burst 1 (0.1, 0.11, 0.12), Isolated (0.5), Burst 2 (0.8, 0.81)
    spikes = np.array([0.1, 0.11, 0.12, 0.5, 0.8, 0.81])

    stats = calculate_bursts_logic(spikes, max_isi_start=0.02, max_isi_end=0.05, min_spikes=2)

    assert stats.burst_count == 2
    # Burst 1: 3 spikes. Burst 2: 2 spikes. Avg = 2.5
    assert stats.spikes_per_burst_avg == 2.5


# --- 5. Auto-Windowing Tests ---
def test_auto_windowing_rin():
    """Test auto-detection of pulse windows."""
    t = np.linspace(0, 1, 1000)
    data = np.zeros_like(t)

    # Create a hyperpolarizing pulse from 0.3 to 0.7
    # Baseline 0
    # Pulse -10
    start_idx = 300
    end_idx = 700
    data[start_idx:end_idx] = -10

    # Add some noise
    # data += np.random.normal(0, 0.1, size=len(t))

    # Run wrapper with auto-detect
    result = run_rin_analysis_wrapper(data, t, 1000.0, current_amplitude=-50.0, auto_detect_pulse=True)
    metrics = result["metrics"]

    assert metrics["rin_mohm"] is not None
    assert metrics["auto_detected"] is True
    # Check if calculated Rin is reasonable
    # V = -10 mV, I = -50 pA. R = V/I = -10 / -0.05 nA = 200 MOhm
    assert np.isclose(metrics["rin_mohm"], 200.0, atol=1.0)
    # Returned used-window keys should be present
    assert "_used_baseline_start" in metrics
    assert "_used_response_start" in metrics


def test_auto_windowing_rin_fallback_to_spinbox_values():
    """When auto-detect cannot compute valid windows, it falls back to the user-provided values."""
    # Pathological trace: constant zero → dv = 0 everywhere, so argmin/argmax
    # both land at index 0, making response_end < start → empty windows.
    # The wrapper must then silently fall back to the provided start/end kwargs.
    t = np.linspace(0, 1, 1000)
    data = np.zeros_like(t)

    # Provide explicit valid windows via kwargs (simulating the spinbox values)
    result = run_rin_analysis_wrapper(
        data,
        t,
        1000.0,
        current_amplitude=-50.0,
        auto_detect_pulse=True,
        baseline_start=0.0,
        baseline_end=0.1,
        response_start=0.9,
        response_end=1.0,
    )

    # All-zero trace → delta_v = 0, but no "No data in windows" error
    assert (
        result["metrics"].get("rin_error") != "No data in windows"
    ), "Fallback windows should avoid the 'No data in windows' error"
    # Rin = 0 / 0.05 = 0, which is technically valid (zero deflection)
    # The wrapper may return rin_mohm = 0 or None; what matters is no window error.


def test_rin_auto_detect_returns_used_window_keys():
    """Result dict includes _used_* keys when auto-detect succeeds."""
    t = np.linspace(0, 1, 1000)
    data = np.zeros_like(t)
    data[300:700] = -10.0

    result = run_rin_analysis_wrapper(data, t, 1000.0, current_amplitude=-50.0, auto_detect_pulse=True)

    for key in ("_used_baseline_start", "_used_baseline_end", "_used_response_start", "_used_response_end"):
        assert key in result["metrics"], f"Expected '{key}' in result['metrics']"
        assert isinstance(result["metrics"][key], float)
