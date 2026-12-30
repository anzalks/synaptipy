# -*- coding: utf-8 -*-
"""
Comprehensive NWB 2.x, nwbinspector, and DANDI Archive compliance test suite.

Covers:
1. Tiered DANDI metadata validation (species alias normalization, omission of
   invalid 'unknown species', 'Last, First' experimenter formatting, ISO 8601
   age / date_of_birth, BIDS-safe IDs, and strict_dandi=True enforcement).
2. 4-way channel role routing (intracellular CC/VC, digital TTL triggers to
   /stimulus/presentation, 1-D optical ROI traces to pynwb.ophys DfOverF and
   Fluorescence, auxiliary/field channels to /acquisition TimeSeries, and
   explicit channel_roles overrides).
3. Monotonic multi-sweep session timelines, non-overlapping nwbfile.units spike
   timestamps, enriched /processing/analysis tables (trial_index, time_s,
   session_time_s, tau_weighted_ms), and 0-based round-trip restoration vs
   genuine hardware t_starts preservation.
4. Typed NWBFile provenance, hardware clamp telemetry, protocol-segmented
   SequentialRecordingsTable, multi-protocol NWB 2.x discovery/loading,
   third-party DANDI table-driven reader (eager and lazy), and >2% jittered
   timestamps linear resampling.
5. NwbMetadataDialog validation, Strict DANDI mode, and per-channel role table.
"""

from __future__ import annotations

import struct
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import numpy as np
import pytest

from synaptipy.application.headless.workspace import HeadlessWorkspace
from synaptipy.application.mcp.tools_export import export_nwb_impl
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolAssignment, ProtocolSource
from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter
from synaptipy.infrastructure.file_readers.heka_reader import write_heka_dat2_bundle
from synaptipy.infrastructure.file_readers.neo_adapter import NeoAdapter

pynwb = pytest.importorskip("pynwb")
from pynwb import NWBHDF5IO, NWBFile, TimeSeries, validate  # noqa: E402
from pynwb.file import Subject  # noqa: E402
from pynwb.icephys import CurrentClampSeries, CurrentClampStimulusSeries  # noqa: E402
from pynwb.ophys import Fluorescence, ImageSegmentation, OpticalChannel, RoiResponseSeries  # noqa: E402


def _dandi_meta(**overrides: Any) -> Dict[str, Any]:
    """Return a baseline DANDI-compliant session_metadata dictionary."""
    base: Dict[str, Any] = {
        "session_description": "Whole-cell patch-clamp recording in acute cortical slice",
        "identifier": str(uuid.uuid4()),
        "session_start_time": datetime(2026, 5, 10, 14, 30, tzinfo=timezone.utc),
        "session_id": "ses-20260510",
        "subject_id": "sub-mouse01",
        "species": "mouse",
        "age": "P65D",
        "age_reference": "birth",
        "sex": "F",
        "strain": "C57BL/6J",
        "genotype": "WT",
        "experimenter": "Jane Doe; Anzal K. Shahul",
        "lab": "Synaptic Physiology Lab",
        "institution": "NCBS",
        "protocol": "CC_IV_Steps",
        "pharmacology": "10 uM NBQX, 50 uM D-APV",
        "slices": "300 um coronal somatosensory cortex",
        "recording_temperature": 34.0,
        "liquid_junction_potential_mv": 14.2,
        "device_name": "MultiClamp700B",
        "device_description": "Molecular Devices MultiClamp 700B patch-clamp amplifier",
        "device_manufacturer": "Molecular Devices",
    }
    base.update(overrides)
    return base


def _make_multisweep_cc_recording(path: Path, n_trials: int = 3, fs: float = 5000.0) -> Recording:
    """Create a multi-sweep current-clamp Recording without hardware t_starts."""
    rec = Recording(source_file=path)
    rec.sampling_rate = fs
    rec.subject_id = "sub-mouse01"
    rec.cell_id = "cell-A1"
    rec.recording_temperature = 34.0
    n_pts = int(0.2 * fs)
    v_trials = [np.full(n_pts, -70.0 + 5.0 * i, dtype=np.float64) for i in range(n_trials)]
    i_trials = [np.full(n_pts, -50.0 + 50.0 * i, dtype=np.float64) for i in range(n_trials)]
    ch = Channel("0", "Vm", "mV", fs, v_trials)
    ch.current_data_trials = i_trials
    ch.current_units = "pA"
    ch.electrode_resistance = "4.8 MOhm"
    ch.electrode_seal = "3.2 GOhm"
    ch.electrode_location = "Somatosensory cortex L5"
    ch.electrode_filtering = "10 kHz Bessel"
    ch.metadata["initial_access_resistance"] = "12.5 MOhm"
    ch.metadata["bias_current"] = -25e-12
    ch.metadata["bridge_balance"] = 12.5e6
    ch.metadata["capacitance_compensation"] = 6.2e-12
    rec.channels["0"] = ch
    return rec


def test_tiered_dandi_species_experimenter_and_strict_mode(tmp_path: Path) -> None:
    """Blank species never writes 'unknown species'; aliases map cleanly; strict_dandi enforces rules."""
    rec = _make_multisweep_cc_recording(tmp_path / "cell.abf", n_trials=1)

    # 1. Non-strict export with omitted species -> Subject.species is None (never 'unknown species')
    out_permissive = tmp_path / "permissive.nwb"
    meta_no_sp = _dandi_meta(species=None, experimenter="Jane Doe")
    NWBExporter().export(rec, out_permissive, meta_no_sp, strict_dandi=False)
    with NWBHDF5IO(str(out_permissive), "r") as io:
        assert not validate(io=io)
        nwb = io.read()
        assert nwb.subject.species is None
        assert tuple(nwb.experimenter) == ("Doe, Jane",)

    # 2. Strict DANDI mode rejects missing/invalid species, bad age, non-BIDS ID, and unformatted experimenter
    with pytest.raises(ValueError, match="species"):
        NWBExporter().export(rec, tmp_path / "bad_sp.nwb", _dandi_meta(species="unknown species"), strict_dandi=True)
    with pytest.raises(ValueError, match="age"):
        NWBExporter().export(rec, tmp_path / "bad_age.nwb", _dandi_meta(age="65 days"), strict_dandi=True)
    with pytest.raises(ValueError, match="subject_id"):
        NWBExporter().export(rec, tmp_path / "bad_id.nwb", _dandi_meta(subject_id="mouse 01/a"), strict_dandi=True)
    with pytest.raises(ValueError, match="experimenter"):
        NWBExporter().export(rec, tmp_path / "bad_exp.nwb", _dandi_meta(experimenter="SingleName"), strict_dandi=True)

    # 3. Strict DANDI mode succeeds with normalized alias or NCBI URI and date_of_birth alternative
    out_strict = tmp_path / "strict_valid.nwb"
    meta_strict = _dandi_meta(
        species="http://purl.obolibrary.org/obo/NCBITaxon_10090",
        age=None,
        date_of_birth="2026-03-01",
    )
    NWBExporter().export(rec, out_strict, meta_strict, strict_dandi=True)
    with NWBHDF5IO(str(out_strict), "r") as io:
        assert not validate(io=io)
        nwb_s = io.read()
        assert nwb_s.subject.species == "http://purl.obolibrary.org/obo/NCBITaxon_10090"
        assert nwb_s.subject.strain == "C57BL/6J"
        assert nwb_s.subject.date_of_birth is not None


def test_four_way_channel_routing_and_ophys_scaffolding(tmp_path: Path) -> None:
    """Intracellular, TTL triggers, optical dF/F & fluorescence, and auxiliary channels route to standard groups."""
    fs = 1000.0
    n_pts = 200
    rec = Recording(source_file=tmp_path / "multimodal.abf")
    rec.sampling_rate = fs

    ch_cc = Channel("0", "Vm", "mV", fs, [np.full(n_pts, -65.0)])
    ch_vc = Channel("1", "Im", "pA", fs, [np.full(n_pts, -120.0)])
    ch_vc.metadata["whole_cell_capacitance_comp"] = 28e-12
    ch_vc.metadata["whole_cell_series_resistance_comp"] = 9.5e6
    ttl_wave = np.zeros(n_pts, dtype=np.float64)
    ttl_wave[40:60] = 5.0
    ch_ttl_named = Channel("2", "Laser_TTL", "V", fs, [ttl_wave])
    ch_ttl_volt = Channel("3", "PortB", "V", fs, [ttl_wave.copy()])
    ch_dff = Channel("4", "GCaMP_Soma", "dF/F", 20.0, [np.sin(np.linspace(0, 3.0, 60))])
    ch_fluo = Channel("5", "Raw_PMT", "fluorescence", 20.0, [np.linspace(100.0, 120.0, 60)])
    ch_lfp = Channel("6", "LFP_CA1", "uV", fs, [np.random.default_rng(0).normal(0, 20, n_pts)])
    ch_override = Channel("7", "BathMonitor", "mV", fs, [np.full(n_pts, 1.5)])

    for ch in (ch_cc, ch_vc, ch_ttl_named, ch_ttl_volt, ch_dff, ch_fluo, ch_lfp, ch_override):
        rec.channels[ch.id] = ch

    out_nwb = tmp_path / "multimodal.nwb"
    meta = _dandi_meta(indicator="GCaMP8f", excitation_lambda=920.0, emission_lambda=515.0)
    NWBExporter().export(rec, out_nwb, meta, strict_dandi=True, channel_roles={"7": "auxiliary"})

    with NWBHDF5IO(str(out_nwb), "r") as io:
        assert not validate(io=io)
        nwb = io.read()
        # Only the 2 true intracellular patch channels create IntracellularElectrodes
        assert len(nwb.icephys_electrodes) == 2
        assert isinstance(nwb.acquisition["Vm_trial_000"], CurrentClampSeries)
        assert nwb.acquisition["Vm_trial_000"].stimulus_description == "CC_IV_Steps"
        assert isinstance(nwb.acquisition["Im_trial_000"], pynwb.icephys.VoltageClampSeries)
        assert float(nwb.acquisition["Im_trial_000"].whole_cell_capacitance_comp) == pytest.approx(28e-12)
        assert float(nwb.acquisition["Im_trial_000"].whole_cell_series_resistance_comp) == pytest.approx(9.5e6)

        # Both TTL channels live under /stimulus/presentation as TimeSeries
        assert "Laser_TTL_trial_000" in nwb.stimulus
        assert "PortB_trial_000" in nwb.stimulus
        assert type(nwb.stimulus["Laser_TTL_trial_000"]) is TimeSeries

        # LFP and overridden mV monitor live in /acquisition as plain TimeSeries
        assert type(nwb.acquisition["LFP_CA1_trial_000"]) is TimeSeries
        assert type(nwb.acquisition["BathMonitor_trial_000"]) is TimeSeries

        # Optical channels live in /processing/ophys under DfOverF and Fluorescence linked to ImagingPlane
        assert len(nwb.imaging_planes) == 1
        ip = nwb.imaging_planes["ImagingPlane"]
        assert ip.indicator == "GCaMP8f" and float(ip.excitation_lambda) == pytest.approx(920.0)
        ophys_mod = nwb.processing["ophys"]
        assert "GCaMP_Soma_trial_000" in ophys_mod["DfOverF"].roi_response_series
        assert "Raw_PMT_trial_000" in ophys_mod["Fluorescence"].roi_response_series


def test_monotonic_timelines_units_analysis_tables_and_roundtrip(tmp_path: Path) -> None:
    """Multi-sweep synthetic timelines prevent t=0 overlap, offset units/events, and restore 0-based sweeps."""
    rec = _make_multisweep_cc_recording(tmp_path / "sweeps.abf", n_trials=3, fs=5000.0)
    rec.add_preprocessing_step("lowpass", {"cutoff_hz": 2000.0, "order": 4})

    analysis_rows = [
        {
            "channel_name": "Vm",
            "analysis": "spike_detection",
            "trial_index": 0,
            "metrics": {"spike_count": 2},
            "_raw_arrays": {"spike_times": [0.05, 0.12], "spike_amplitudes": [75.0, 73.0]},
        },
        {
            "channel_name": "Vm",
            "analysis": "spike_detection",
            "trial_index": 2,
            "metrics": {"spike_count": 2},
            "_raw_arrays": {"spike_times": [0.04, 0.15], "spike_amplitudes": [78.0, 76.0]},
        },
        {
            "channel_name": "Vm",
            "analysis": "event_detection_deconvolution",
            "_raw_arrays": {
                "event_times": [0.03, 0.08, 0.06],
                "event_trial_indices": [0, 1, 2],
                "event_amplitudes": [12.0, 15.0, 14.0],
                "event_tau_fast_ms": [2.1, 2.3, 2.0],
                "event_tau_slow_ms": [14.0, 15.5, 13.8],
                "event_tau_weighted_ms": [5.4, 6.1, 5.2],
            },
        },
    ]

    out_nwb = tmp_path / "synthetic_timeline.nwb"
    NWBExporter().export(rec, out_nwb, _dandi_meta(), analysis_results=analysis_rows, strict_dandi=True)

    with NWBHDF5IO(str(out_nwb), "r") as io:
        assert not validate(io=io)
        nwb = io.read()
        # Each sweep is 0.2 s -> monotonic starting_time = 0.0, 0.2, 0.4
        starts = [float(nwb.acquisition[f"Vm_trial_{i:03d}"].starting_time) for i in range(3)]
        stim_starts = [float(nwb.stimulus[f"Vm_stim_trial_{i:03d}"].starting_time) for i in range(3)]
        assert starts == pytest.approx([0.0, 0.2, 0.4])
        assert stim_starts == pytest.approx([0.0, 0.2, 0.4])

        # nwbfile.units spike_times are session-global and non-overlapping across trial 0 and trial 2
        sp_tr0 = np.asarray(nwb.units["spike_times"][0])
        sp_tr2 = np.asarray(nwb.units["spike_times"][1])
        np.testing.assert_allclose(sp_tr0, [0.05, 0.12])
        np.testing.assert_allclose(sp_tr2, [0.44, 0.55])

        # Event DynamicTable includes trial_index, sweep time_s, session_time_s, and tau_weighted_ms
        ev_tbl = nwb.processing["analysis"]["Vm_event_detection_deconvolution"]
        assert {"trial_index", "time_s", "session_time_s", "tau_weighted_ms"}.issubset(set(ev_tbl.colnames))
        assert list(ev_tbl["trial_index"][:]) == [0, 1, 2]
        np.testing.assert_allclose(ev_tbl["time_s"][:], [0.03, 0.08, 0.06])
        np.testing.assert_allclose(ev_tbl["session_time_s"][:], [0.03, 0.28, 0.46])
        np.testing.assert_allclose(ev_tbl["tau_weighted_ms"][:], [5.4, 6.1, 5.2])

        # Typed provenance attributes populated
        assert nwb.protocol == "CC_IV_Steps"
        assert nwb.pharmacology == "10 uM NBQX, 50 uM D-APV"
        assert "300 um coronal" in nwb.slices
        assert nwb.was_generated_by is not None
        gen_tokens = [
            x.decode("utf-8") if isinstance(x, (bytes, np.bytes_)) else str(x)
            for x in np.asarray(nwb.was_generated_by[:]).ravel()
        ]
        assert "Synaptipy" in gen_tokens

    # Round-trip read restores 0-based sweep views and full metadata/electrode/clamp telemetry
    rec_rt = NeoAdapter().read_recording(out_nwb)
    ch_rt = rec_rt.channels["0"]
    assert ch_rt.t_starts == [0.0, 0.0, 0.0]
    assert ch_rt.metadata["nwb_synthetic_session_t_starts"] == pytest.approx([0.0, 0.2, 0.4])
    assert rec_rt.subject_id == "sub-mouse01"
    assert rec_rt.cell_id == "cell-A1"
    assert rec_rt.recording_temperature == pytest.approx(34.0)
    assert rec_rt.metadata["species"] == "Mus musculus"
    assert rec_rt.metadata["age"] == "P65D"
    assert rec_rt.metadata["strain"] == "C57BL/6J"
    assert rec_rt.metadata["pharmacology"] == "10 uM NBQX, 50 uM D-APV"
    assert rec_rt.metadata["liquid_junction_potential_mv"] == pytest.approx(14.2)
    assert ch_rt.electrode_resistance == "4.8 MOhm"
    assert ch_rt.electrode_seal == "3.2 GOhm"
    assert ch_rt.metadata["initial_access_resistance"] == "12.5 MOhm"
    assert ch_rt.metadata["bias_current"] == pytest.approx(-25e-12)
    assert ch_rt.metadata["bridge_balance"] == pytest.approx(12.5e6)
    assert len(rec_rt.metadata["processing_history"]) == 1
    assert "Vm_event_detection_deconvolution" in rec_rt.metadata["imported_nwb_analysis"]

    # Genuine hardware t_starts (0.0, 5.0, 10.0) are preserved without synthetic tag
    rec_hw = _make_multisweep_cc_recording(tmp_path / "hw_sweeps.abf", n_trials=3, fs=5000.0)
    rec_hw.channels["0"].t_starts = [0.0, 5.0, 10.0]
    out_hw = tmp_path / "hardware_timeline.nwb"
    NWBExporter().export(rec_hw, out_hw, _dandi_meta(), strict_dandi=True)
    rec_hw_rt = NeoAdapter().read_recording(out_hw)
    assert rec_hw_rt.channels["0"].t_starts == pytest.approx([0.0, 5.0, 10.0])


def test_multiprotocol_nwb2_sequential_table_and_protocol_discovery(tmp_path: Path) -> None:
    """Heterogeneous protocols split SequentialRecordingsTable and load via <file.nwb>::<protocol>."""
    rec = _make_multisweep_cc_recording(tmp_path / "multi_proto.abf", n_trials=4, fs=5000.0)
    rec.protocol_map.add(
        ProtocolAssignment(
            protocol_family="current_step",
            trial_indices=(0, 1),
            source=ProtocolSource.MANUAL,
            verified=True,
        )
    )
    rec.protocol_map.add(
        ProtocolAssignment(
            protocol_family="ramp",
            trial_indices=(2, 3),
            source=ProtocolSource.MANUAL,
            verified=True,
        )
    )
    out_nwb = tmp_path / "multi_proto.nwb"
    NWBExporter().export(rec, out_nwb, _dandi_meta(), strict_dandi=True)

    with NWBHDF5IO(str(out_nwb), "r") as io:
        assert not validate(io=io)
        nwb = io.read()
        assert list(nwb.icephys_sequential_recordings["stimulus_type"][:]) == ["current_step", "ramp"]

    adapter = NeoAdapter()
    assert adapter.get_file_protocols(out_nwb) == ["current_step", "ramp"]
    rec_step = adapter.read_recording(Path(f"{out_nwb}::current_step"))
    rec_ramp = adapter.read_recording(Path(f"{out_nwb}::ramp"), lazy=True)
    try:
        assert rec_step.channels["0"].num_trials == 2
        assert rec_ramp.channels["0"].num_trials == 2
        assert rec_step.imported_protocol_label == "current_step"
        np.testing.assert_allclose(rec_step.channels["0"].get_data(0), -70.0)
        np.testing.assert_allclose(rec_ramp.channels["0"].get_data(0), -60.0)
    finally:
        rec_ramp.close()


def test_third_party_dandi_table_driven_nwb2_reader_and_irregular_timestamps(tmp_path: Path) -> None:
    """Arbitrary DANDI series names coalesce via IntracellularRecordingsTable; >2% jitter resamples."""
    dandi_nwb = tmp_path / "dandi_mies_style.nwb"
    nwb = NWBFile(
        session_description="DANDI third-party patch-seq recording",
        identifier=str(uuid.uuid4()),
        session_start_time=datetime(2026, 4, 1, 10, 0, tzinfo=timezone.utc),
        experimenter=["allen, researcher"],
        lab="PatchSeq",
        institution="AIBS",
        subject=Subject(subject_id="sub-777", species="Mus musculus", age="P56D", sex="M"),
    )
    dev = nwb.create_device(name="ITC18", description="HEKA ITC-18 DAQ")
    elec = nwb.create_icephys_electrode(
        name="headstage_0",
        description="Whole-cell headstage 0",
        device=dev,
        location="VISp L2/3",
        resistance="5.5 MOhm",
        cell_id="cell-visp-09",
    )

    fs = 4000.0
    n_pts = 400
    # Shared concatenated stimulus series sliced per sweep via IntracellularRecordingsTable
    shared_stim_a = np.concatenate([np.full(n_pts, -40e-12), np.full(n_pts, 0.0), np.full(n_pts, 80e-12)])
    shared_stim = CurrentClampStimulusSeries(
        name="DA_0_concat",
        data=shared_stim_a,
        electrode=elec,
        gain=1.0,
        rate=fs,
        starting_time=0.0,
    )
    nwb.add_stimulus(shared_stim)

    for sw_i, (t0, v_mv) in enumerate(((0.0, -72.0), (3.0, -65.0), (6.0, -52.0))):
        ccs = CurrentClampSeries(
            name=f"data_0000{sw_i + 1}_AD0",
            data=np.full(n_pts, v_mv * 1e-3, dtype=np.float64),
            electrode=elec,
            gain=2.0,
            rate=fs,
            starting_time=t0,
            sweep_number=np.uint64(10 + sw_i),
            stimulus_description="LongSquare",
            bridge_balance=11.0e6,
        )
        nwb.add_acquisition(ccs)
        nwb.add_intracellular_recording(
            electrode=elec,
            response=ccs,
            response_start_index=0,
            response_index_count=n_pts,
            stimulus=shared_stim,
            stimulus_start_index=sw_i * n_pts,
            stimulus_index_count=n_pts,
        )

    # Add an ophys RoiResponseSeries with 15% timestamp jitter (> 2% threshold)
    opt_ch = OpticalChannel(name="green", description="510nm", emission_lambda=510.0)
    ip = nwb.create_imaging_plane(
        name="plane",
        optical_channel=opt_ch,
        description="2p",
        device=dev,
        excitation_lambda=920.0,
        indicator="GCaMP6s",
        location="VISp",
    )
    ophys_mod = nwb.create_processing_module("ophys", "calcium")
    seg = ImageSegmentation()
    ps = seg.create_plane_segmentation(name="ROIs", description="soma", imaging_plane=ip)
    ps.add_roi(pixel_mask=[(0, 0, 1.0)])
    ophys_mod.add(seg)
    roi_reg = ps.create_roi_table_region(description="soma", region=[0])

    dt_nom = 0.05  # 20 Hz
    t_base = np.arange(80, dtype=np.float64) * dt_nom
    jitter = np.zeros_like(t_base)
    jitter[1::2] = 0.0075  # 15% delta-t jitter while strictly monotonic
    ts_jittered = t_base + jitter
    true_wave = np.sin(2.0 * np.pi * 0.5 * ts_jittered)[:, None]
    ophys_mod.add(
        Fluorescence(
            roi_response_series=RoiResponseSeries(
                name="jittered_dff",
                data=true_wave,
                rois=roi_reg,
                unit="dF/F",
                timestamps=ts_jittered,
            )
        )
    )

    # Third-party NWB 2.x files often omit optional obs_intervals on /units (which crashes Neo NWBIO._read_units)
    nwb.add_unit(spike_times=[0.02, 0.08, 3.04])

    with NWBHDF5IO(str(dandi_nwb), "w") as io:
        io.write(nwb)

    adapter = NeoAdapter()
    for use_lazy in (False, True):
        rec = adapter.read_recording(dandi_nwb, lazy=use_lazy)
        try:
            patch_ch = rec.channels["0"]
            assert patch_ch.num_trials == 3
            assert patch_ch.t_starts == pytest.approx([0.0, 3.0, 6.0])
            assert patch_ch.current_units == "pA"
            assert len(patch_ch.current_data_trials) == 3
            np.testing.assert_allclose(patch_ch.current_data_trials[0], -40.0)
            np.testing.assert_allclose(patch_ch.current_data_trials[2], 80.0)
            np.testing.assert_allclose(patch_ch.get_data(1), -65.0)
            assert patch_ch.electrode_location == "VISp L2/3"
            assert patch_ch.electrode_resistance == "5.5 MOhm"
            assert patch_ch.metadata["bridge_balance"] == pytest.approx(11.0e6)
            assert rec.subject_id == "sub-777"
            assert rec.cell_id == "cell-visp-09"

            opt_loaded = next(c for c in rec.channels.values() if c.name == "jittered_dff")
            assert opt_loaded.metadata.get("resampled_irregular_timestamps") is True
            assert opt_loaded.metadata.get("timestamp_max_jitter_pct", 0.0) > 2.0
            assert len(rec.metadata.get("nwb_resampled_series", [])) >= 1
            t_grid = opt_loaded.get_relative_time_vector(0)
            np.testing.assert_allclose(opt_loaded.get_data(0), np.sin(2.0 * np.pi * 0.5 * t_grid), atol=0.03)
        finally:
            rec.close()


def test_heka_clamp_telemetry_propagates_to_nwb_export(tmp_path: Path) -> None:
    """HEKA .pul pipette_r, seal_r, cslow, and g_series unpack onto Channel and export into NWB 2.x."""
    heka_path = write_heka_dat2_bundle(
        tmp_path / "vc_cell.dat",
        [
            {
                "label": "VC_Test",
                "y_unit": "A",
                "sampling_rate": 10000.0,
                "sweeps": [np.full(200, -100e-12)],
            }
        ],
    )
    # Inject pipette_r=5 MOhm, seal_r=4 GOhm, cslow=22 pF, g_series=1/(10 MOhm) at TraceRecord offset +152
    raw = bytearray(heka_path.read_bytes())
    pul_start = struct.unpack_from("<i", raw, 80)[0]
    # TraceRecord starts at pul_start + 4 + 4 + 20 + 544 + 4 + 128 + 4 + 1120 + 4 + 160 + 4
    tr_off = pul_start + 1996
    struct.pack_into("<6d", raw, tr_off + 152, 5.0e6, -0.065, 4.0e9, 22.0e-12, 1.0 / 10.0e6, 10.0e6)
    heka_path.write_bytes(bytes(raw))

    rec = NeoAdapter().read_recording(heka_path)
    ch = rec.channels["0"]
    assert ch.electrode_resistance == "5.00 MOhm"
    assert ch.electrode_seal == "4.00 GOhm"
    assert ch.metadata["whole_cell_capacitance_comp"] == pytest.approx(22.0e-12)
    assert ch.metadata["whole_cell_series_resistance_comp"] == pytest.approx(10.0e6)

    out_nwb = tmp_path / "heka_vc.nwb"
    NWBExporter().export(rec, out_nwb, _dandi_meta(), strict_dandi=True)
    with NWBHDF5IO(str(out_nwb), "r") as io:
        assert not validate(io=io)
        nwb = io.read()
        vcs = nwb.acquisition["Imon-1_trial_000"]
        assert float(vcs.whole_cell_capacitance_comp) == pytest.approx(22.0e-12)
        assert float(vcs.whole_cell_series_resistance_comp) == pytest.approx(10.0e6)
        assert nwb.icephys_electrodes["electrode_0"].initial_access_resistance == "10.000 MOhm"


def test_headless_and_mcp_export_nwb_omit_unknown_species_and_forward_strict(tmp_path: Path) -> None:
    """HeadlessWorkspace.export_nwb and MCP export_nwb_impl omit 'unknown species' and enforce strict_dandi."""
    csv_file = tmp_path / "trace.csv"
    t = np.arange(200) / 2000.0
    v = -65.0 + np.sin(2.0 * np.pi * 10.0 * t)
    csv_file.write_text("time_s,Vm (mV)\n" + "\n".join(f"{ti:.6f},{vi:.4f}" for ti, vi in zip(t, v)), encoding="utf-8")

    ws = HeadlessWorkspace(allowed_roots=[tmp_path])
    opened = ws.open_recording(csv_file, recording_id="r1")
    assert opened["recording_id"] == "r1"

    out_default = tmp_path / "ws_default.nwb"
    ws.export_nwb("r1", out_default)
    with NWBHDF5IO(str(out_default), "r") as io:
        assert not validate(io=io)
        nwb = io.read()
        assert nwb.subject.species is None

    with pytest.raises(ValueError, match="Strict DANDI"):
        export_nwb_impl(ws, "r1", str(tmp_path / "ws_strict_fail.nwb"), strict_dandi=True)

    out_mcp_ok = tmp_path / "ws_strict_ok.nwb"
    res = export_nwb_impl(
        ws,
        "r1",
        str(out_mcp_ok),
        subject_id="sub-mcp01",
        species="rat",
        session_metadata={"age": "P45D", "experimenter": "Shahul, Anzal K."},
        strict_dandi=True,
        channel_roles={"0": "auxiliary"},
    )
    assert res["exported"] is True
    with NWBHDF5IO(str(out_mcp_ok), "r") as io:
        assert not validate(io=io)
        nwb_ok = io.read()
        assert nwb_ok.subject.species == "Rattus norvegicus"
        assert len(nwb_ok.icephys_electrodes) == 0


def test_nwb_metadata_dialog_strict_dandi_and_channel_role_overrides(qtbot, tmp_path: Path) -> None:
    """NwbMetadataDialog validates subject_id/device_description, Strict DANDI, and channel_roles."""
    from PySide6 import QtWidgets

    from synaptipy.application.gui.nwb_dialog import NwbMetadataDialog

    rec = _make_multisweep_cc_recording(tmp_path / "dlg.abf", n_trials=1)
    rec.channels["1"] = Channel("1", "TTL_Trig", "V", 5000.0, [np.zeros(100)])
    rec.channels["2"] = Channel("2", "GCaMP", "dF/F", 20.0, [np.zeros(40)])

    dlg = NwbMetadataDialog(recording=rec)
    qtbot.addWidget(dlg)

    assert dlg.channel_role_table.rowCount() == 3
    assert dlg._channel_role_combos["0"].currentData() == "intracellular_cc"
    assert dlg._channel_role_combos["1"].currentData() == "ttl_stimulus"
    assert dlg._channel_role_combos["2"].currentData() == "optical_ophys"

    # Empty device_description blocks accept and focuses device_tab
    dlg.device_description.setText("")
    with patch.object(QtWidgets.QMessageBox, "warning") as mock_warn:
        dlg._on_accept()
        mock_warn.assert_called_once()
    assert dlg.tab_widget.currentWidget() is dlg.device_tab
    dlg.device_description.setText("Patch amplifier")

    # Strict DANDI blocks when species/age/experimenter are missing
    dlg.strict_dandi_checkbox.setChecked(True)
    dlg.species.setCurrentText("")
    with patch.object(QtWidgets.QMessageBox, "warning") as mock_warn2:
        dlg._on_accept()
        mock_warn2.assert_called_once()

    # Fill valid DANDI fields and override channel 0 role to auxiliary
    dlg.subject_id.setText("sub-dlg01")
    dlg.session_id.setText("ses-dlg01")
    dlg.species.setCurrentText("mouse")
    dlg.subject_age.setText("P30D")
    dlg.experimenter.setText("Shahul, Anzal K.")
    aux_idx = dlg._channel_role_combos["0"].findData("auxiliary")
    dlg._channel_role_combos["0"].setCurrentIndex(aux_idx)

    dlg._on_accept()
    meta = dlg.get_metadata()
    assert meta is not None
    assert meta["species"] == "Mus musculus"
    assert meta["strict_dandi"] is True
    assert meta["channel_roles"]["0"] == "auxiliary"
    assert meta["channel_roles"]["1"] == "ttl_stimulus"
    assert meta["channel_roles"]["2"] == "optical_ophys"
