# NWB Export Mapping

This page documents how Synaptipy maps electrophysiology data to the
[Neurodata Without Borders (NWB) 2.x](https://nwb.org/) format when
exporting via the Exporter tab or the `NWBExporter` API
(`src/synaptipy/infrastructure/exporters/nwb_exporter.py`).

:::{important}
`NWBExporter` writes pre-scaled SI voltage and current traces (`volts` and
`amperes` with `conversion=1.0`), routes digital TTL triggers to
`/stimulus/presentation` `TimeSeries`, exports 1-D optical ROI traces through
standard `pynwb.ophys` containers (`OpticalChannel` -> `ImagingPlane` ->
`ImageSegmentation` -> `PlaneSegmentation` -> `DfOverF` or `Fluorescence` ->
`RoiResponseSeries`), and stores auxiliary or extracellular field traces as
`/acquisition` `TimeSeries` without fabricating intracellular electrodes. It
populates typed `NWBFile` provenance attributes (`was_generated_by`,
`protocol`, `pharmacology`, `slices`, `experiment_description`, `keywords`)
alongside human-readable `NWBFile.notes`, hardware clamp-compensation telemetry,
protocol-segmented `SequentialRecordingsTable` rows, monotonic non-overlapping
sweep `starting_time` offsets, top-level `nwbfile.units` spike tables with
`obs_intervals`, and `/processing` `DynamicTable` containers. On import,
`NeoAdapter` parses NWB 2.x `IntracellularRecordingsTable` and
`SequentialRecordingsTable` links, restores `Subject`, `Device`, electrode, and
clamp metadata, and linearly resamples `timestamps` series whose frame
intervals jitter by more than `2%`.
:::

---

## Container Mapping

| Synaptipy Concept | NWB Container | Notes |
|-------------------|---------------|-------|
| Recording session | `NWBFile` | Top-level container with typed provenance (`was_generated_by`, `protocol`, `pharmacology`, `slices`) and summary `notes` |
| Amplifier / microscope | `Device` | Required `device_description` (`ValueError` if missing); `device_name` defaults to `"Generic Amplifier"` |
| Intracellular electrode | `IntracellularElectrode` | Created only for intracellular channels (`intracellular_cc`, `intracellular_vc`); includes `resistance`, `seal`, `initial_access_resistance`, `cell_id`, `slice` |
| Intracellular CC trace | `CurrentClampSeries` | Role `intracellular_cc`; includes `stimulus_description`, `bias_current`, `bridge_balance`, `capacitance_compensation` |
| Intracellular VC trace | `VoltageClampSeries` | Role `intracellular_vc`; includes `stimulus_description`, `whole_cell_capacitance_comp`, `whole_cell_series_resistance_comp`, `capacitance_fast`, `capacitance_slow`, `resistance_comp_*` |
| Digital TTL / trigger trace | `TimeSeries` (`/stimulus/presentation`) | Role `ttl_stimulus`; auto-detected from trigger names (`TTL`, `Trigger`, `Laser`, `LED`, `Photodiode`, `Sync`) or 2-level `0-5 V` digital pulses; no `IntracellularElectrode` created |
| Optical 1-D ROI trace | `RoiResponseSeries` (`/processing/ophys`) | Role `optical_ophys`; creates `OpticalChannel`, `ImagingPlane`, and `PlaneSegmentation` (`1x1` annotated placeholder ROI mask), routing `dF/F` and `%` traces to `DfOverF` and raw `a.u.` / `fluorescence` traces to `Fluorescence` |
| Auxiliary / extracellular trace | `TimeSeries` (`/acquisition`) | Role `auxiliary` (e.g. `LFP`, `Field`, `Bath_Temp`, or user override); no `IntracellularElectrode` created |
| Animal metadata | `Subject` | Required `subject_id`; common aliases (`"mouse"` -> `"Mus musculus"`, `"rat"` -> `"Rattus norvegicus"`) auto-mapped; omitted (`None`) when blank rather than writing `"unknown species"`; supports `strain`, `date_of_birth`, and `age__reference` |
| Command waveform (raw) | `CurrentClampStimulusSeries` / `VoltageClampStimulusSeries` | Attempt 1: digitized command array from `channel.current_data_trials` |
| Command waveform (ABF epochs) | `CurrentClampStimulusSeries` / `VoltageClampStimulusSeries` | Attempt 2a: step (`nEpochType == 1`) and linear ramp (`nEpochType == 2`) waveforms reconstructed from ABF `EpochSections` metadata |
| Command waveform (`ProtocolMap`) | `CurrentClampStimulusSeries` / `VoltageClampStimulusSeries` | Attempt 2b: step, linear ramp, paired-pulse, and stimulus-train waveforms synthesized from `recording.protocol_map` assignments |
| Missing command waveform | *(none)* | Attempt 3: `stimulus=None`; warning appended to response series `description` |
| Sweep-level linkage | `IntracellularRecordingsTable` | Response + stimulus series linked per intracellular trial |
| Simultaneous recording group | `SimultaneousRecordingsTable` | One row per trial across simultaneously recorded intracellular electrodes |
| Sequential recording group | `SequentialRecordingsTable` | Partitioned into separate rows per contiguous protocol segment (`ProtocolMap`, `trial_protocols`, `protocol`, or clamp mode) |
| Protocol repetition group | `RepetitionsTable` | Links exported sequential recordings via `nwbfile.add_icephys_repetition` |
| Experimental condition group | `ExperimentalConditionsTable` | Top-level intracellular sweep hierarchy row via `nwbfile.add_icephys_experimental_condition` |
| Detected spike timestamps | `nwbfile.units` (`Units`) | Session-global monotonic `spike_times` + enclosing `obs_intervals` + `channel_name`, `analysis_name`, `trial_index` |
| Embedded scalar metrics | `/processing/analysis` (`ProcessingModule` -> `DynamicTable`) | `scalar_metrics` table with columns `channel`, `analysis`, `metric`, `value` |
| Discrete event & curve arrays | `/processing/analysis` (`ProcessingModule` -> `DynamicTable`) | `{channel}_{analysis}` tables (events with `trial_index`, sweep `time_s`, `session_time_s`, `entity_type`, amplitude, kinetics including `tau_weighted_ms`, AUC, charge; or aligned 1-D curve/dwell vectors) and `{channel}_{analysis}_spikes` tables |
| Preprocessing audit trail | `/processing/preprocessing` (`ProcessingModule` -> `DynamicTable`) | `preprocessing_steps` table (`timestamp`, `operation`, `parameters`, including `reference_subtraction` partner provenance) |

---

## Channel Role Classification and Routing

`NWBExporter.classify_channel_role(channel, chan_id, overrides)` assigns each
channel one of five roles, with explicit user overrides (`channel_roles` dict
or the **Channels / Electrodes** table in `NwbMetadataDialog`) taking highest
priority:

| Role Code | Automatic Detection Rule | Target NWB Container | Creates `IntracellularElectrode`? |
|-----------|--------------------------|----------------------|-----------------------------------|
| `intracellular_cc` | Voltage units (`uV`, `nV`, `mV`, `V`) not matching TTL or auxiliary rules | `/acquisition` `CurrentClampSeries` | Yes |
| `intracellular_vc` | Current units (`pA`, `nA`, `uA`, `mA`, `A`) | `/acquisition` `VoltageClampSeries` | Yes |
| `ttl_stimulus` | Trigger channel names (`TTL`, `Trig`, `Laser`, `LED`, `Shutter`, `Sync`, `Dig`, `Photodiode`, `Stimulus`) or non-patch `0-5 V` 2-level digital pulses | `/stimulus/presentation` `TimeSeries` | No |
| `optical_ophys` | Optical units (`dF/F`, `dF/F0`, `ΔF/F`, `%`, `% dF/F` -> `DfOverF`; `a.u.`, `fluorescence`, `dimensionless` -> `Fluorescence`) or optical ROI names (`ROI`, `GCaMP`, `Fluo`, `Photometry`) | `/processing/ophys` `RoiResponseSeries` | No (uses `ImagingPlane` + `PlaneSegmentation`) |
| `auxiliary` | Extracellular/field/monitor names (`LFP`, `Field`, `fEPSP`, `EEG`, `ECoG`, `EMG`, `Temp`, `Bath`, `Aux`) or unknown units | `/acquisition` `TimeSeries` | No |

---

## SI Unit Conversion

NWB and DANDI best practices require data arrays to be stored directly in SI
base units (`volts` or `amperes`). `NWBExporter` pre-scales each trial array to
64-bit floating-point SI values prior to writing and sets `conversion=1.0` on
every exported series so that `value_SI = data * conversion` is exact and never
double-scaled by downstream NWB, DANDI, or Neo readers:

| Original Channel Unit | Pre-Scale Multiplier Applied to `data` | Stored NWB `unit` | Stored NWB `conversion` |
|-----------------------|----------------------------------------|-------------------|-------------------------|
| `uV` / `microvolt(s)` | $\times 10^{-6}$ | `"volts"` | `1.0` |
| `mV` / `millivolt(s)` | $\times 10^{-3}$ | `"volts"` | `1.0` |
| `V` / `volt(s)` | $\times 1$ | `"volts"` | `1.0` |
| `pA` / `picoampere(s)` | $\times 10^{-12}$ | `"amperes"` | `1.0` |
| `nA` / `nanoampere(s)` | $\times 10^{-9}$ | `"amperes"` | `1.0` |
| `uA` / `microampere(s)` | $\times 10^{-6}$ | `"amperes"` | `1.0` |
| `A` / `ampere(s)` | $\times 1$ | `"amperes"` | `1.0` |
| Unrecognised | $\times 1$ (unmodified) | Original unit string | `1.0` |

Stimulus waveforms (`_make_stim_series`) apply the same SI pre-scaling (`mV` ->
`1e-3` `"volts"`, `nA` -> `1e-9` `"amperes"`, `pA` -> `1e-12` `"amperes"`).

---

## Electrode Metadata

Each channel is associated with an `IntracellularElectrode` object named
`electrode_{chan_id}`. Fields are populated from channel attributes or fallback
defaults in `session_metadata`:

| Field | Source | Default |
|-------|--------|---------|
| `description` | `channel.electrode_description` or `electrode_description_default` | `"Recording Pipette"` |
| `location` | `channel.electrode_location` or `electrode_location_default` | `"Unknown"` |
| `filtering` | `channel.electrode_filtering` or `electrode_filtering_default` | `"unknown"` |
| `device` | Linked `Device` object | - |
| `resistance` | `channel.electrode_resistance` | Omitted when `None` |
| `seal` | `channel.electrode_seal` | Omitted when `None` |
| `initial_access_resistance` | `channel.metadata["initial_access_resistance"]` or HEKA/ABF $R_s$ | Omitted when `None` |
| `cell_id` | `channel.metadata["cell_id"]` or `recording.cell_id` | Omitted when `None` |
| `slice` | `session_metadata["slices"]` or `recording.metadata["slices"]` | Omitted when `None` |

`resistance` and `seal` are written as strings in the units stored by the
acquisition software (e.g., `"10 MOhm"`, `"5 GOhm"`). These fields are omitted
when the corresponding channel attribute is `None`.

---

## Session, Device, and Provenance Metadata

`NWBExporter.export()` validates five mandatory MINDS/DANDI fields before
creating the `NWBFile`, raising `ValueError` if any is missing or empty:

| Metadata Key | NWB Target | Required | Notes / Fallback |
|--------------|------------|----------|------------------|
| `session_description` | `NWBFile.session_description` | **Yes** (`ValueError` if missing) | Protocol or experiment summary |
| `identifier` | `NWBFile.identifier` | **Yes** (`ValueError` if missing) | Unique session UUID string |
| `session_start_time` | `NWBFile.session_start_time` | **Yes** (`ValueError` if missing) | `datetime`; naive timestamps are localised via `tzlocal` or UTC |
| `subject_id` | `Subject.subject_id` | **Yes** (`ValueError` if missing) | Can also be passed via `subject_id=` keyword argument |
| `device_description` | `Device.description` | **Yes** (`ValueError` if missing) | Can also be passed via `device_description=` keyword argument |
| `device_name` | `Device.name` | No | Defaults to `"Generic Amplifier"` |
| `device_manufacturer` | `Device.manufacturer` | No | Defaults to `"Unknown"` |
| `experimenter` | `NWBFile.experimenter` | No | Optional |
| `lab` | `NWBFile.lab` | No | Optional |
| `institution` | `NWBFile.institution` | No | Optional |
| `session_id` | `NWBFile.session_id` | No | Optional |

### Session `notes` Provenance

`NWBFile.notes` combines any user-supplied `notes` string with structured
acquisition and preprocessing provenance lines:

- `Original file: <source_file_name>`
- `Imported protocol label: <imported_protocol_label>` (when present on `Recording`)
- `Recording temperature: <temp> degC (account for Q10 kinetic scaling when comparing across preparations)` (resolved from `session_metadata["recording_temperature"]`, `recording.recording_temperature`, or `recording.metadata["recording_temperature"]`; recorded as `Recording temperature: not specified` when omitted rather than fabricating a fallback value)
- `Liquid junction potential (mV): <ljp_mv>` (when `liquid_junction_potential_mv` is present in `session_metadata` or `recording.metadata`)
- `Digital filter provenance: <filter_params>` (when `session_metadata["filter_params"]` is supplied)

---

## Subject Metadata and Tiered DANDI Validation

Populated from `session_metadata` (and the **Subject** tab in `NwbMetadataDialog`):

| NWB Field | Metadata Key | Required | Notes |
|-----------|--------------|----------|-------|
| `subject_id` | `subject_id` | **Yes** (`ValueError` if missing) | Must match BIDS syntax `^[A-Za-z0-9_-]+$` when `strict_dandi=True` |
| `species` | `species` | Required when `strict_dandi=True` | Auto-maps common names (`"mouse"` -> `"Mus musculus"`, `"rat"` -> `"Rattus norvegicus"`, etc.); omitted (`None`) when blank in default mode rather than writing invalid `"unknown species"` |
| `age` | `age` | `age` or `date_of_birth` required when `strict_dandi=True` | ISO 8601 duration, e.g. `"P90D"`, `"P8W"`, or `"P14D/P21D"`, paired with optional `age_reference` (`"birth"` or `"gestational"`) |
| `date_of_birth` | `date_of_birth` | Alternative to `age` | ISO date (`"YYYY-MM-DD"`) or timezone-aware `datetime` |
| `sex` | `sex` | No | `"M"`, `"F"`, `"O"`, or `"U"` (default `"U"`) |
| `strain` | `strain` | No | Optional background strain, e.g. `"C57BL/6J"` |
| `genotype` | `genotype` | No | Optional |
| `weight` | `weight` | No | Optional |
| `description` | `subject_description` | No | Optional |

In default mode (`strict_dandi=False`), `NWBExporter` normalizes common species
aliases and `"First Last"` experimenter names (`"Jane Doe"` -> `["Doe, Jane"]`)
and logs non-blocking DANDI readiness warnings when optional DANDI fields are
omitted or informal. Passing `strict_dandi=True` (or checking **Enforce Strict
DANDI Archive Validation** in `NwbMetadataDialog`) blocks export unless
`species` is a Latin binomial or `NCBITaxon` OBO URI, `age` (or `date_of_birth`)
is ISO-8601 compliant, `subject_id` and `session_id` satisfy BIDS syntax,
`experimenter` entries use `"Last, First"` format, and post-write
`pynwb.validate()` returns zero errors.

---

## Monotonic Multi-Sweep Timelines, Sweep Grouping, and Read-Side Interoperability

When multi-sweep channels do not carry strictly increasing non-overlapping
hardware `t_starts`, `NWBExporter` synthesizes contiguous monotonic
`starting_time` offsets across sweeps (`0.0, d_0, d_0 + d_1, ...`) and tags
series `comments` and `NWBFile.notes` with
`synaptipy_timeline_mode=synthetic_contiguous`. This prevents overlapping
`PatchClampSeries` at `t = 0.0` and guarantees strictly monotonic session-global
`spike_times` and `obs_intervals` in `nwbfile.units`. On round-trip import,
`NeoAdapter` detects the synthetic timeline marker and restores `0`-based sweep
views (`t_starts = [0.0, ...]`) while preserving genuine hardware inter-sweep
timestamps on recordings that carried real hardware `t_starts`.

On the read side (`src/synaptipy/infrastructure/file_readers/nwb_reader_helpers.py`),
`NeoAdapter` supports both Synaptipy exports and third-party DANDI / Allen /
MIES NWB 2.x datasets:

- **Table-driven sweep coalescing and stimulus pairing**: Resolves
  `/general/intracellular_ephys/intracellular_recordings`
  (`IntracellularRecordingsTable`, including sub-indexed shared stimulus
  datasets) and `(electrode, sweep_number)` attributes in both eager and
  `lazy=True` modes, rescaling command series to `mV` or `pA` in
  `channel.current_data_trials`.
- **Multi-protocol NWB 2.x discovery**: `NeoAdapter.get_file_protocols()`
  exposes `>= 2` distinct `SequentialRecordingsTable["stimulus_type"]` or
  `PatchClampSeries.stimulus_description` protocol groups as
  `<file.nwb>::<protocol>`.
- **Metadata and provenance round-trip**: Restores `Subject`, `Device`,
  `NWBFile` provenance (`experimenter`, `lab`, `institution`, `session_id`,
  `protocol`, `pharmacology`, `slices`, temperature, LJP),
  `IntracellularElectrode` attributes, clamp-compensation telemetry,
  `/processing/preprocessing` history, and `/processing/analysis` table
  summaries, while rescuing files whose third-party `/units` table omits
  optional `obs_intervals`.
- **Irregular `timestamps` resampling**: `TimeSeries` and `RoiResponseSeries`
  with `<= 2%` $\Delta t$ jitter use the median sampling rate directly, whereas
  series with `> 2%` $\Delta t$ jitter are linearly resampled onto a uniform
  median-$\Delta t$ grid with `resampled_irregular_timestamps=True` and
  `timestamp_max_jitter_pct` recorded in channel and recording metadata.

---

## Sweep Organisation and Stimulus Reconstruction

Each trial within a channel is stored as a separate `PatchClampSeries`
subclass with a unique `sweep_number` (`np.uint64`). Response and stimulus
series follow the naming conventions:

```text
{channel_name}_trial_{index:03d}
{channel_name}_stim_trial_{index:03d}           # raw digitized command
{channel_name}_stim_trial_{index:03d}_synth     # reconstructed from ABF epochs
{channel_name}_stim_trial_{index:03d}_protocol  # reconstructed from ProtocolMap
```

Stimulus resolution uses a multi-step per-trial fallback:

1. **Attempt 1 (raw command)**: Digitized command waveform from
   `channel.current_data_trials[trial_idx]`.
2. **Attempt 2a (ABF epoch synthesis)**: Reconstructs both **step**
   (`nEpochType == 1`) and **linear ramp** (`nEpochType == 2`, via
   `numpy.linspace` from the preceding epoch level to the target level,
   incorporating per-sweep level increments `fEpochLevelInc`, duration
   increments `lEpochDurationInc`, `abf_holding_level`, and
   `abf_pre_epoch_samples`) command waveforms from
   `recording.metadata["abf_epochs"]`.
3. **Attempt 2b (`ProtocolMap` synthesis)**: For non-ABF or signal-only formats
   carrying explicit `ProtocolAssignment` entries in `recording.protocol_map`
   (or `recording.metadata["protocol_map"]`), reconstructs step families
   (`step_amplitude` + per-sweep `step_increment` or `trial_amplitudes`),
   linear ramps (`protocol_family="ramp"` or `ramp_end_level`), and discrete
   pulse/paired-pulse/train waveforms (`stimulus_times`, `isi_ms`, or
   `stim_frequency_hz` + `n_pulses`) converted to SI units (`amperes` or
   `volts`).
4. **Attempt 3 (unavailable)**: Sets `stimulus=None` and appends
   `"WARNING: No stimulus waveform captured during acquisition; command waveform is unavailable."`
   to the response series description.

Each intracellular trial is linked through the complete five-level NWB 2.x
intracellular electrophysiology table hierarchy:

- **`IntracellularRecordingsTable`** - one row per trial binding the response
  series, electrode, and (when available) stimulus series.
- **`SimultaneousRecordingsTable`** - one row per `(electrode, trial)` pair.
- **`SequentialRecordingsTable`** - groups simultaneous recordings with
  `stimulus_type` (`"current_clamp"`, `"voltage_clamp"`, or `"unknown"`).
- **`RepetitionsTable`** (`nwbfile.icephys_repetitions`) - groups sequential
  recording indices across the exported protocol sequence.
- **`ExperimentalConditionsTable`** (`nwbfile.icephys_experimental_conditions`) -
  links the repetition rows at the top of the intracellular sweep hierarchy.

---

## Embedded Analysis and Preprocessing Containers (`/processing`)

When HDMF is installed (included with PyNWB), `NWBExporter` writes two
dedicated `ProcessingModule` containers under `nwbfile.processing`:

```text
NWBFile
  processing
    analysis (ProcessingModule - populated when analysis_results is provided)
      scalar_metrics (DynamicTable)
        channel    : string - channel identifier or name
        analysis   : string - registry analysis identifier
        metric     : string - scalar metric key
        value      : float64 - finite numeric metric value
      {channel}_{analysis}[_{n}] (DynamicTable - when _raw_arrays["event_times"] exists)
        trial_index        : int64   - zero-based sweep index of the event (when available)
        time_s             : float64 - synaptic event peak timestamp relative to sweep onset (s)
        session_time_s     : float64 - synaptic event peak timestamp on the NWB session clock (s)
        entity_type        : string  - extraction identity (subthreshold, spike_tail_subtracted, sharp_vertical_cut)
        amplitude          : float64 - baseline-subtracted event amplitude in channel units (optional)
        fitted_amplitude   : float64 - fitted rise-and-decay curve peak amplitude (optional)
        peak_value         : float64 - signal value at sequentially localized event peak (optional)
        summated_peak      : float64 - observed raw summated extremum prior to sequential peeling (optional)
        peeled_peak_rest   : float64 - isolated event amplitude projected onto resting baseline (optional)
        summated_time_s    : float64 - timestamp of un-peeled raw summated peak (s, optional)
        local_baseline, stim_to_peak_ms, onset_to_peak_ms, rise_time_10_90_ms, tau_rise_ms,
        decay_time_90_10_ms, tau_decay_ms, tau_fast_ms, tau_slow_ms, tau_weighted_ms,
        fwhm_ms, auc, charge : float64
      {channel}_{analysis}[_{n}] (DynamicTable - when _raw_arrays holds aligned 1-D curve or dwell-time vectors)
        <vector_name>      : float64 - aligned 1-D summary vectors (e.g. voltage_steps_mv, current_responses,
                             conductance_values, prepulse_voltages_mv, availability_h, primary_x, primary_y,
                             ramp_voltage_mv, ramp_current, ramp_conductance, open_dwells_ms, closed_dwells_ms)
      {channel}_{analysis}_spikes[_{n}] (DynamicTable - when _raw_arrays["separated_spike_times"] exists)
        time_s          : float64 - separated action potential peak timestamp (s)
        peak_value      : float64 - raw signal peak at spike crest
        threshold_value : float64 - spike takeoff threshold in channel units
        amplitude       : float64 - spike peak minus takeoff threshold amplitude
        half_width_ms   : float64 - spike full-width at half-maximum (ms)
        cut_start_s     : float64 - start of excised spike window (s)
        shoulder_end_s  : float64 - spike-to-event shoulder timestamp (s)
        stim_to_peak_ms : float64 - stimulus-to-spike-peak latency (ms)
        falloff_tau_ms  : float64 - fitted intrinsic post-shoulder exponential fall-off tau (ms)
        spike_auc       : float64 - spike and fitted exponential fall-off area under the curve (<unit>*ms)
    preprocessing (ProcessingModule - populated when recording.metadata["processing_history"] exists)
      preprocessing_steps (DynamicTable)
        timestamp  : string - ISO 8601 timestamp when the step was applied
        operation  : string - operation name (e.g. "lowpass", "baseline_subtract", "reference_subtraction")
        parameters : string - JSON-encoded parameter dictionary
```

After writing the file to disk, `NWBExporter` runs `pynwb.validate` in read
mode and logs any DANDI-compliance warnings without aborting the export.

---

## Design Scope and Excluded Payloads

1. **Unmapped non-ABF recordings without stimulus metadata** - Non-ABF files
   that have neither a digitized command channel nor an explicit `ProtocolMap`
   assignment fall through to Attempt 3 (`stimulus=None` with an explicit
   warning in the response description) rather than guessing stimulus amplitudes.
2. **Continuous high-rate fit curves** - Top-level `nwbfile.units` embeds all
   detected and separated spike timestamps, and `/processing/analysis` embeds
   all finite scalar metrics in `scalar_metrics` plus discrete event, gating
   curve, variance-mean, and single-channel dwell-time tables from
   `_raw_arrays`; continuous 10-50 kHz fitted overlay waveforms (such as
   `_fit_values`) are intentionally excluded to avoid multi-megabyte HDF5 file
   bloat.

---

## Per-Analysis-Module PyNWB Class Mapping

The table below lists all 21 built-in leaf analysis routines across Synaptipy's
six core module tabs, the acquisition series class used for raw trace export, and
the implemented `/processing/analysis` containers written when batch results
are passed via `analysis_results`.

| # | Core Tab | Analysis Routine | Registry Name | Trace Export Class | `/processing/analysis` NWB Container |
|---|----------|------------------|---------------|--------------------|--------------------------------------|
| 1 | Intrinsic Properties | Baseline (RMP) | `rmp_analysis` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`rmp_mv`, `rmp_std`, `rmp_drift_rate_mv_per_sweep`) |
| 2 | Intrinsic Properties | Input Resistance | `rin_analysis` | `CurrentClampSeries` (CC) / `VoltageClampSeries` (VC) | `scalar_metrics` `DynamicTable` (`rin_mohm`, `rin_peak_mohm`, `rin_steady_state_mohm`, `conductance_us`) |
| 3 | Intrinsic Properties | Tau (Time Constant) | `tau_analysis` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`tau_ms` or `tau_fast_ms`/`tau_slow_ms`, `r_squared`, `tau_decay_after_stimulus_ms`) |
| 4 | Intrinsic Properties | Sag Ratio (Ih) | `sag_ratio_analysis` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`sag_ratio`, `sag_percentage`, `v_peak`, `v_ss`, `v_baseline`, `rebound_depolarization`) |
| 5 | Intrinsic Properties | I-V Curve | `iv_curve_analysis` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`rin_aggregate_mohm`, `iv_intercept`, `iv_r_squared`, `rectification_index`) |
| 6 | Intrinsic Properties | Capacitance | `capacitance_analysis` | `CurrentClampSeries` (CC) / `VoltageClampSeries` (VC) | `scalar_metrics` `DynamicTable` (`capacitance_pf`, `rs_cc_mohm` or `series_resistance_mohm`) |
| 7 | Spike Analysis | Spike Detection | `spike_detection` | `CurrentClampSeries` | `nwbfile.units` (`spike_times`) + `scalar_metrics` `DynamicTable` (`spike_count`, `mean_freq_hz`, 18 AP feature means/SDs) |
| 8 | Spike Analysis | Phase Plane | `phase_plane_analysis` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`threshold_v`, `threshold_mean`, `max_dvdt`, `trace_max_dvdt`) |
| 9 | Excitability | Excitability (F-I Curve) | `excitability_analysis` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`rheobase_pa`, `fi_slope`, `fi_r_squared`, `fi_p_value`, `max_freq_hz`) |
| 10 | Excitability | Burst Analysis | `burst_analysis` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`burst_count`, `spikes_per_burst_avg`, `burst_duration_avg`, `burst_freq_hz`) |
| 11 | Excitability | Spike Train Dynamics | `train_dynamics` | `CurrentClampSeries` | `scalar_metrics` `DynamicTable` (`mean_isi_s`, `cv`, `cv2`, `lv`, `adaptation_index`, `spike_broadening_index`) |
| 12 | Synaptic Events | Event (Amplitude) | `event_detection_threshold` | `CurrentClampSeries` / `VoltageClampSeries` | `scalar_metrics` `DynamicTable` + `{chan}_event_detection_threshold` event `DynamicTable` (`time_s`, `amplitude`) |
| 13 | Synaptic Events | Event (Template) | `event_detection_deconvolution` | `CurrentClampSeries` / `VoltageClampSeries` | `scalar_metrics` `DynamicTable` + `{chan}_event_detection_deconvolution` event `DynamicTable` (`time_s`, `amplitude`) |
| 14 | Evoked Responses | Evoked | `optogenetic_sync` | `CurrentClampSeries` / `VoltageClampSeries` + stimulus series | `scalar_metrics` `DynamicTable` + `{chan}_optogenetic_sync` event `DynamicTable` (`time_s`) |
| 15 | Evoked Responses | Paired-Pulse Ratio | `paired_pulse_ratio` | `CurrentClampSeries` / `VoltageClampSeries` | `scalar_metrics` `DynamicTable` (`amplitude_raw_pN`, `amplitude_corrected_pN`, `ratio_pN`, `decay_tau_ms_pN`) |
| 16 | Evoked Responses | Stimulus Train (STP) | `stimulus_train_stp` | `CurrentClampSeries` / `VoltageClampSeries` | `scalar_metrics` `DynamicTable` (`r1_amplitude`, `steady_state_ratio`, `R2/R1` ... `Rn/R1`) |
| 17 | Ion Channels | Activation (I-V & G-V) | `ion_activation` | `VoltageClampSeries` + `VoltageClampStimulusSeries` | `scalar_metrics` `DynamicTable` (`v_half_mv`, `k_mv`, `g_max_ns`, `e_rev_mv`, `r_squared`) + `{chan}_ion_activation` curve `DynamicTable` (`voltage_steps_mv`, `current_responses`, `conductance_values`) |
| 18 | Ion Channels | Inactivation (h_inf & Window) | `ion_inactivation` | `VoltageClampSeries` + `VoltageClampStimulusSeries` | `scalar_metrics` `DynamicTable` (`v_half_mv`, `k_mv`, `c_pedestal`, `window_peak_v_mv`, `window_area_mv`) + `{chan}_ion_inactivation` curve `DynamicTable` (`prepulse_voltages_mv`, `test_currents`, `availability_h`) |
| 19 | Ion Channels | Dynamic Kinetics | `ion_dynamic_kinetics` | `VoltageClampSeries` + `VoltageClampStimulusSeries` | `scalar_metrics` `DynamicTable` (`tau_deact_mean_ms` / `tau_rec_ms` / `use_dep_steady_state_ratio`) + `{chan}_ion_dynamic_kinetics` curve `DynamicTable` (`primary_x`, `primary_y`) |
| 20 | Ion Channels | Voltage Ramp (Continuous I-V & G-V) | `ion_voltage_ramp` | `VoltageClampSeries` + `VoltageClampStimulusSeries` | `scalar_metrics` `DynamicTable` (`e_rev_mv`, `inward_peak`, `outward_peak`, `v_half_mv`, `k_mv`) + `{chan}_ion_voltage_ramp` curve `DynamicTable` (`ramp_voltage_mv`, `ramp_current`, `ramp_conductance`) |
| 21 | Ion Channels | Unitary & Pharmacology | `ion_unitary_pharmacology` | `VoltageClampSeries` | `scalar_metrics` `DynamicTable` (`ic50_um`, `hill_n`, `unitary_current_pa`, `unitary_conductance_ps`, `open_probability_po`, `tau_open_ms`) + `{chan}_ion_unitary_pharmacology` diary / NSFA / dwell `DynamicTable` |

---

## Programmatic Usage

```python
from datetime import datetime, timezone
from pathlib import Path
import uuid

from synaptipy.infrastructure.exporters.nwb_exporter import NWBExporter

exporter = NWBExporter()
exporter.export(
    recording=my_recording,
    output_path=Path("output.nwb"),
    session_metadata={
        "session_description": "Whole-cell patch-clamp recording in acute slice",
        "identifier": str(uuid.uuid4()),
        "session_start_time": datetime.now(timezone.utc),
        "subject_id": "mouse_001",
        "species": "Mus musculus",
        "device_name": "MultiClamp 700B",
        "device_description": "Axon MultiClamp 700B patch-clamp amplifier",
        "experimenter": "J. Smith",
        "recording_temperature": 34.0,
        "liquid_junction_potential_mv": 14.2,
    },
    analysis_results=batch_rows,  # optional list of dicts from BatchAnalysisEngine
)
```
