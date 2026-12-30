# -*- coding: utf-8 -*-
"""Verification tests for the 5 software/validation fixes (optical/CSV low-rate I/O,
adjustable AP/AHP kinetics, NWB ProtocolMap/Units/Repetitions export, and dense barrage detection).
"""

import uuid
from datetime import datetime, timezone

import numpy as np
import pytest

from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.single_spike import calculate_spike_features, run_spike_detection_wrapper
from synaptipy.core.analysis.synaptic_events import (
    detect_events_template,
    detect_events_threshold,
    find_quiescent_baseline_rms,
    run_event_detection_threshold_wrapper,
)
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter
from synaptipy.shared.error_handling import FileReadError, UnitError

# ---------------------------------------------------------------------------
# Fix #1: Unit-aware <100 Hz check, optical units, NWB ophys, and CSV/TSV
# ---------------------------------------------------------------------------


class TestFix1LowRateOpticalAndTabularIO:
    """Verify unit-aware <100 Hz safety check, optical units, NWB ophys ROIs, and CSV/TSV loading."""

    def test_low_rate_csv_and_tsv_optical_traces_load_analyze_and_export_to_nwb(self, tmp_path):
        pytest.importorskip("pynwb")
        from pynwb import NWBHDF5IO, validate

        fs = 10.0  # 10 Hz calcium imaging trace (<100 Hz)
        n = 300  # 30 s
        t = np.arange(n, dtype=np.float64) / fs
        # Positive calcium transients at 5 s, 12 s, 20 s
        dff = np.zeros(n, dtype=np.float64)
        for t0 in (5.0, 12.0, 20.0):
            dt = np.maximum(0.0, t - t0)
            msk = t >= t0
            dff[msk] += 1.2 * (np.exp(-dt[msk] / 1.5) - np.exp(-dt[msk] / 0.25))

        csv_path = tmp_path / "gcamp_10hz.csv"
        rows = ["sweep,time_s,ROI_1 (ΔF/F),ROI_2 (%)"]
        for sw in (0, 1):
            for k in range(n):
                rows.append(f"{sw},{t[k]:.4f},{dff[k] * (1.0 + 0.1 * sw):.6f},{dff[k] * 100.0:.4f}")
        csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

        adapter = NeoAdapter()
        rec = adapter.read_recording(csv_path)
        assert len(rec.channels) == 2
        assert rec.channels["0"].name == "ROI_1"
        assert rec.channels["0"].units == "ΔF/F"
        assert rec.channels["0"].sampling_rate == pytest.approx(10.0)
        assert rec.channels["0"].num_trials == 2
        assert rec.channels["1"].units == "%"

        # Run event detection + kinetics on the 10 Hz ΔF/F trace
        res = run_event_detection_threshold_wrapper(
            rec.channels["0"].get_data(0),
            rec.channels["0"].get_relative_time_vector(0),
            rec.channels["0"].sampling_rate,
            threshold=0.35,
            direction="positive",
            refractory_period=0.5,
            rolling_baseline_window_ms=5000.0,
        )
        assert int(res["metrics"]["event_count"]) == 3
        assert len(res["metrics"]["event_aucs"]) == 3

        # Export optical recording to NWB 2.x (must write pynwb.ophys DfOverF RoiResponseSeries and pass pynwb.validate)
        nwb_path = tmp_path / "optical_export.nwb"
        NWBExporter().export(
            rec,
            nwb_path,
            {
                "session_description": "10 Hz calcium imaging ROI export",
                "identifier": str(uuid.uuid4()),
                "session_start_time": datetime.now(timezone.utc),
                "subject_id": "mouse_ophys_01",
                "species": "Mus musculus",
                "device_name": "TwoPhoton",
                "device_description": "Resonant-galvo two-photon microscope",
            },
        )
        with NWBHDF5IO(str(nwb_path), "r") as io:
            errs = validate(io=io)
            assert not errs
            read_nwb = io.read()
            assert "ophys" in read_nwb.processing
            dff_iface = read_nwb.processing["ophys"].data_interfaces["DfOverF"]
            assert "ROI_1_trial_000" in dff_iface.roi_response_series
            assert dff_iface.roi_response_series["ROI_1_trial_000"].unit == "\u0394F/F"
            assert len(read_nwb.imaging_planes) == 1
            assert len(read_nwb.icephys_electrodes) == 0
        rec_rt = NeoAdapter().read_recording(nwb_path)
        assert len(rec_rt.channels) == 2
        assert rec_rt.channels["0"].name == "ROI_1"
        assert rec_rt.channels["0"].num_trials == 2
        assert rec_rt.channels["1"].name == "ROI_2"
        assert rec_rt.channels["1"].units == "%"

    def test_pure_ophys_nwb_roi_response_series_loads_cleanly(self, tmp_path):
        pytest.importorskip("pynwb")
        from pynwb import NWBHDF5IO, NWBFile
        from pynwb.ophys import Fluorescence, ImageSegmentation, OpticalChannel, RoiResponseSeries

        p = tmp_path / "pure_ophys_rois.nwb"
        nwb = NWBFile("ophys session", str(uuid.uuid4()), datetime.now(timezone.utc))
        dev = nwb.create_device(name="2p", description="2p microscope")
        opt_ch = OpticalChannel(name="green", description="510 nm", emission_lambda=510.0)
        ip = nwb.create_imaging_plane(
            name="plane0",
            optical_channel=opt_ch,
            description="L2/3 VISp",
            device=dev,
            excitation_lambda=920.0,
            imaging_rate=15.0,
            indicator="GCaMP6f",
            location="VISp",
        )
        mod = nwb.create_processing_module("ophys", "Optical physiology")
        img_seg = ImageSegmentation()
        ps = img_seg.create_plane_segmentation(name="ROIs", description="Cell ROIs", imaging_plane=ip)
        ps.add_roi(pixel_mask=[(0, 0, 1.0)])
        ps.add_roi(pixel_mask=[(1, 1, 1.0)])
        mod.add(img_seg)
        rt = ps.create_roi_table_region(description="2 ROIs", region=[0, 1])
        traces = np.column_stack([np.sin(np.linspace(0, 4, 150)), np.cos(np.linspace(0, 4, 150))])
        mod.add(
            Fluorescence(
                roi_response_series=RoiResponseSeries(name="dff", data=traces, rois=rt, unit="dF/F", rate=15.0)
            )
        )
        with NWBHDF5IO(str(p), "w") as io:
            io.write(nwb)

        rec = NeoAdapter().read_recording(p)
        assert len(rec.channels) == 2
        ch0 = rec.channels["0"]
        assert ch0.name == "dff_ROI_0"
        assert ch0.units == "dF/F"
        assert ch0.sampling_rate == pytest.approx(15.0)
        np.testing.assert_allclose(ch0.get_data(0), traces[:, 0])

    def test_electrical_low_fs_still_raises_unless_explicitly_allowed_and_irregular_csv_rejected(self, tmp_path):
        low_elec_csv = tmp_path / "low_electrical.csv"
        low_elec_csv.write_text("time_s,Vm (mV)\n0.0,-65.0\n0.1,-64.5\n0.2,-65.1\n", encoding="utf-8")
        adapter = NeoAdapter()
        with pytest.raises(UnitError, match="Critical Safety"):
            adapter.read_recording(low_elec_csv)

        # Explicit allow_low_sampling_rate=True permits slow electrical monitor traces
        rec_allowed = adapter.read_recording(low_elec_csv, allow_low_sampling_rate=True)
        assert rec_allowed.channels["0"].sampling_rate == pytest.approx(10.0)
        assert rec_allowed.channels["0"].units == "mV"

        # Irregularly spaced event-timestamp CSV is rejected cleanly
        irreg_csv = tmp_path / "irregular.csv"
        irreg_csv.write_text("time_s,ROI_1 (dF/F)\n0.0,0.1\n0.05,0.2\n0.40,0.8\n", encoding="utf-8")
        with pytest.raises(FileReadError, match="non-uniform"):
            adapter.read_recording(irreg_csv)


# ---------------------------------------------------------------------------
# Fix #2: Adjustable physiological-temperature AP & AHP kinetic parameters
# ---------------------------------------------------------------------------


class TestFix2AdjustableSpikeKinetics:
    """Verify physiological mammalian default parity and room-temperature/invertebrate AP/AHP overrides."""

    def test_default_parity_and_kinetic_window_overrides(self):
        fs = 50000.0
        t = np.arange(5000, dtype=np.float64) / fs  # 100 ms at 50 kHz
        v = np.full_like(t, -68.0)

        # Construct a physiological mammalian AP (~550 V/s upstroke, passes 1000 V/s default ceiling)
        # alongside slow invertebrate-style AHP troughs at +7.0 ms (fAHP) and +65.0 ms (mAHP).
        pk_idx = int(0.010 * fs)
        dt_ms = (t - t[pk_idx]) * 1000.0
        upstroke = 92.0 * np.exp(-0.5 * (dt_ms / 0.14) ** 2)
        slow_fahp = -11.0 * np.exp(-0.5 * ((dt_ms - 7.0) / 0.8) ** 2)
        slow_mahp = -6.0 * np.exp(-0.5 * ((dt_ms - 65.0) / 5.0) ** 2)
        v += upstroke + slow_fahp + slow_mahp

        # 1. Default invocation (mammalian physiological standard: 1-5 ms fAHP, 10-50 ms mAHP, 1000 V/s ceiling)
        # matches direct calculate_spike_features bit-for-bit and preserves 550 V/s AP even at window edge.
        direct_default = calculate_spike_features(v, t, np.array([pk_idx]))
        wrap_default = run_spike_detection_wrapper(v, t, fs, threshold=-20.0)
        assert wrap_default["metrics"]["ap_threshold_mean"] == pytest.approx(direct_default[0].ap_threshold)
        assert wrap_default["metrics"]["fahp_depth_mean"] == pytest.approx(direct_default[0].fahp_depth)

        res_default_edge = run_spike_detection_wrapper(v, t, fs, threshold=-20.0, onset_lookback=0.00025)
        assert np.isfinite(res_default_edge["metrics"]["ap_threshold_mean"])

        # Lowering dvdt_artifact_ceiling_vs=300.0 flags the >500 V/s edge transient as NaN
        res_strict_ceil = run_spike_detection_wrapper(
            v, t, fs, threshold=-20.0, onset_lookback=0.00025, dvdt_artifact_ceiling_vs=300.0
        )
        assert np.isnan(res_strict_ceil["metrics"]["ap_threshold_mean"])

        # 2. Widening fAHP/mAHP windows for room-temperature / invertebrate recordings captures
        # the slower troughs at +7.0 ms and +65.0 ms cleanly.
        res_invertebrate = run_spike_detection_wrapper(
            v,
            t,
            fs,
            threshold=-20.0,
            ahp_window=0.09,
            fahp_start_ms=4.0,
            fahp_end_ms=12.0,
            mahp_start_ms=45.0,
            mahp_end_ms=85.0,
        )
        assert res_invertebrate["metrics"]["fahp_depth_mean"] > wrap_default["metrics"]["fahp_depth_mean"] + 4.0
        assert res_invertebrate["metrics"]["mahp_depth_mean"] > wrap_default["metrics"]["mahp_depth_mean"] + 3.0


# ---------------------------------------------------------------------------
# Fix #3: NWB ProtocolMap stimuli, top-level Units, and RepetitionsTable
# ---------------------------------------------------------------------------


class TestFix3NWBProtocolMapUnitsAndRepetitions:
    """Verify ProtocolMap stimulus synthesis, nwbfile.units, and icephys RepetitionsTable."""

    def test_nwb_protocol_map_stimulus_units_and_repetitions_validate_cleanly(self, tmp_path):
        pytest.importorskip("pynwb")
        from pynwb import NWBHDF5IO, validate

        fs = 10000.0
        n = 2000  # 0.2 s
        t = np.arange(n, dtype=np.float64) / fs
        sweeps = []
        for sw_i in range(3):
            v = np.full(n, -65.0, dtype=np.float64)
            if sw_i >= 1:
                for pk_t in (0.06, 0.11 + 0.01 * sw_i):
                    v += 85.0 * np.exp(-0.5 * (((t - pk_t) * 1000.0) / 0.35) ** 2)
            sweeps.append(v)

        rec = Recording(source_file=tmp_path / "non_abf_steps.wcp")
        rec.sampling_rate = fs
        ch = Channel("0", "Vm", "mV", fs, sweeps)
        # Deliberately omit raw current_data_trials and abf_epochs to test Attempt 2b (ProtocolMap)
        rec.channels = {"0": ch}
        rec.protocol_map.add(
            ProtocolAssignment(
                protocol_family="current_step",
                trial_indices=(0, 1, 2),
                start_time=0.04,
                end_time=0.16,
                source=ProtocolSource.MANUAL,
                parameters={"holding_pa": 0.0, "step_amplitude": -50.0, "step_increment": 100.0},
                label="Manual current steps (-50, +50, +150 pA)",
                verified=True,
            )
        )

        engine = BatchAnalysisEngine()
        df = engine.run_batch(
            [rec],
            [{"analysis": "spike_detection", "scope": "all_trials", "params": {"threshold": -20.0}}],
        )

        nwb_out = tmp_path / "protocol_units_rep.nwb"
        NWBExporter().export(
            rec,
            nwb_out,
            {
                "session_description": "ProtocolMap stimulus & Units test",
                "identifier": str(uuid.uuid4()),
                "session_start_time": datetime.now(timezone.utc),
                "subject_id": "mouse_pm_01",
                "species": "Mus musculus",
                "device_name": "Axopatch 200B",
                "device_description": "Patch-clamp amplifier",
            },
            analysis_results=df.to_dict(orient="records"),
        )

        with NWBHDF5IO(str(nwb_out), "r") as io:
            errors = validate(io=io)
            assert not errors, f"PyNWB validation failed: {errors}"
            nwbfile = io.read()

            # 1. Synthetic stimulus waveforms reconstructed for all 3 sweeps (-50, +50, +150 pA in amperes)
            assert "Vm_stim_trial_000_protocol" in nwbfile.stimulus
            assert "Vm_stim_trial_001_protocol" in nwbfile.stimulus
            assert "Vm_stim_trial_002_protocol" in nwbfile.stimulus
            s0 = nwbfile.stimulus["Vm_stim_trial_000_protocol"].data[:]
            s2 = nwbfile.stimulus["Vm_stim_trial_002_protocol"].data[:]
            assert float(np.min(s0)) == pytest.approx(-50e-12)
            assert float(np.max(s2)) == pytest.approx(150e-12)

            # 2. RepetitionsTable and ExperimentalConditionsTable populated
            assert nwbfile.icephys_repetitions is not None and len(nwbfile.icephys_repetitions) == 1
            assert (
                nwbfile.icephys_experimental_conditions is not None
                and len(nwbfile.icephys_experimental_conditions) == 1
            )

            # 3. Top-level nwbfile.units populated for the 2 spiking sweeps alongside /processing/analysis
            assert nwbfile.units is not None
            assert len(nwbfile.units) == 2
            assert list(nwbfile.units["trial_index"][:]) == [1, 2]
            assert len(nwbfile.units["spike_times"][0]) == 2
            assert "analysis" in nwbfile.processing


# ---------------------------------------------------------------------------
# Fix #4: Dense synaptic barrage quantile baseline & sigma-clipped noise floor
# ---------------------------------------------------------------------------


class TestFix4DenseSynapticBarrage:
    """Verify polarity-quantile baseline and sigma-clipped noise fallback during continuous barrages."""

    def test_continuous_60hz_barrage_recovery_with_quantile_and_sigma_clip(self):
        rng = np.random.default_rng(42)
        fs = 10000.0
        n = 20000  # 2.0 s continuous barrage with ZERO 20 ms quiet windows
        t = np.arange(n, dtype=np.float64) / fs
        true_noise_sd = 0.8

        # Build a dense irregular ~70 Hz inward (negative) EPSC barrage sitting on a -60 pA baseline + slow drift
        drift = -60.0 + 4.0 * np.sin(2.0 * np.pi * 0.5 * t)
        trace = drift + rng.normal(0.0, true_noise_sd, size=n)
        isis = rng.uniform(0.010, 0.018, size=145)
        raw_onsets = np.cumsum(isis) - 0.005
        event_onsets = raw_onsets[(raw_onsets >= 0.005) & (raw_onsets <= 1.985)]
        amps = rng.uniform(16.0, 26.0, size=len(event_onsets))
        for t0, amp_ev in zip(event_onsets, amps):
            dt = np.maximum(0.0, t - t0)
            msk = (t >= t0) & (t <= t0 + 0.080)
            k_raw = np.exp(-dt[msk] / 0.012) - np.exp(-dt[msk] / 0.001)
            k_norm = k_raw / max(1e-9, float(np.max(k_raw)))
            trace[msk] -= float(amp_ev) * k_norm

        # 1. Unclipped 20 ms quiescent RMS is heavily inflated by continuous irregular events,
        # whereas sigma_clip=True recovers near-true thermal noise (~0.8-1.4 pA).
        oriented = -(trace - drift)
        rms_unclipped, _ = find_quiescent_baseline_rms(oriented, fs, window_ms=20.0, sigma_clip=False)
        rms_clipped, _ = find_quiescent_baseline_rms(
            oriented, fs, window_ms=20.0, sigma_clip=True, event_oriented_positive=True
        )
        assert rms_unclipped > 1.6 * true_noise_sd
        assert rms_clipped < 1.4 * true_noise_sd
        assert rms_clipped < 0.70 * rms_unclipped

        # 2. Rolling 50th-percentile median sits halfway inside the summated inward barrage (~ -10 pA shift),
        # compressing apparent amplitudes below a 13 pA threshold; Polarity Quantile (0.85) + sigma_clip
        # tracks the inter-event upper envelope and recovers >90% of the barrage!
        res_median = detect_events_threshold(
            trace,
            t,
            threshold=13.0,
            polarity="negative",
            refractory_period=0.008,
            rolling_baseline_window_ms=100.0,
            rolling_baseline_method="Median (50th Percentile)",
            barrage_sigma_clip=False,
        )
        res_barrage = detect_events_threshold(
            trace,
            t,
            threshold=13.0,
            polarity="negative",
            refractory_period=0.008,
            rolling_baseline_window_ms=100.0,
            rolling_baseline_method="Polarity Quantile (Dense Barrage)",
            rolling_baseline_quantile=0.85,
            barrage_sigma_clip=True,
        )
        assert res_barrage.event_count >= int(0.90 * len(event_onsets))
        assert res_barrage.event_count >= res_median.event_count
        # Rolling median sits deep inside the summated inward barrage and compresses baseline-detrended
        # amplitudes, whereas Polarity Quantile (0.85) tracks the true resting inter-event envelope.
        assert abs(res_barrage.mean_amplitude) > abs(res_median.mean_amplitude) + 5.0

        # 3. Template matching also benefits from barrage_sigma_clip + polarity quantile
        tpl_default = detect_events_template(
            trace,
            sampling_rate=fs,
            threshold_std=4.5,
            tau_rise=0.001,
            tau_decay=0.012,
            polarity="negative",
            time=t,
            min_event_distance_ms=8.0,
        )
        tpl_barrage = detect_events_template(
            trace,
            sampling_rate=fs,
            threshold_std=4.5,
            tau_rise=0.001,
            tau_decay=0.012,
            polarity="negative",
            time=t,
            min_event_distance_ms=8.0,
            rolling_baseline_method="Polarity Quantile (Dense Barrage)",
            rolling_baseline_quantile=0.85,
            barrage_sigma_clip=True,
        )
        assert tpl_barrage.event_count >= tpl_default.event_count
        assert tpl_barrage.event_count >= int(0.85 * len(event_onsets))
