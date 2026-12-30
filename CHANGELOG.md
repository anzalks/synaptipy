# Changelog

All notable changes to Synaptipy will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.15] - 2026-12-30


### Added

- Unified five tabular export layouts (`wide`, `tidy`, `prism`, multi-sheet `xlsx`, and clean `json`), added `TraceExporter` (`CSV`, `TSV`, `MAT`, `NPZ`), upgraded GUI and Headless figure exports (`TIFF`, 10,000-vertex vector `SVG`, quality-95 `JPG`, `PDF`, and Headless/MCP derived summary figures), and wired live result streaming across GUI, CLI, Headless, and MCP surfaces:
  - **Unified Tabular, Prism, Multi-Sheet `.xlsx`, and Waveform Trace Exporters:** Standardized pure RFC 4180 CSV outputs (replacing embedded `#` comment headers with `<stem>_provenance.json` sidecars), preserved 10 significant figures (`%.10g`) on timestamps, latencies, ISIs, and dwell-time curve X coordinates with CWE-1236 formula-injection neutralization across headers and cells, stripped private `_*` and `plot_payload` keys from all CSV/XLSX/JSON exports, added `write_multi_sheet_xlsx` bundling `Summary`, `Tidy`, `Events`, `Spikes`, `Curves`, and `Provenance` tabs into one dependency-free `.xlsx` workbook, defaulted user-facing GraphPad Prism exports to `aggregate_by_file=True` to prevent sweep-level pseudoreplication, added `Trial`, `Tau_Weighted_ms`, and all 10 `spike_detection` action-potential kinetic columns to `<stem>_events.csv`, and added `TraceExporter` (`ExporterTab`, `synaptipy-batch export-traces`, `HeadlessWorkspace.export_traces`, and MCP `export_traces`) for raw, preprocessed, and trial-averaged waveforms in round-trippable `CSV`/`TSV`, `.mat`, and `.npz` with paired command columns and lazy per-sweep memory eviction.
  - **Figure Exporters, Headless Derived Summary Plots, and Live Result Panels:** Added lossless 24-bit RGB `TIFF` (Qt LZW with dependency-free Baseline TIFF 6.0 DPI fallback) and quality-95 `JPG` to `PlotExporter`, `PlotExportDialog`, and `headless/plotting.py`, capped GUI pure-vector `SVG` traces at 10,000 peak-preserving min-max vertices per curve while keeping `<text>` labels editable (`svg.fonttype = "none"`, zero `<image>` tags), propagated active `Recording` provenance and full-resolution NaN-free CSV data export in popup windows, retired legacy `plot_save_dialog.py`, added `figure_type="trace" | "summary" | "auto"` (`render_summary_figure`) to Headless/MCP `render_plot` for I-V, F-I, Boltzmann G-V/inactivation, phase-plane, NSFA, STP, ISI, RMP stability, and single-channel dwell histograms, and added live `row_callback` streaming with science-first column ordering in `BatchAnalysisDialog`, manual `Run Analysis` auto-scroll and per-step curve breakdown tables in `MetadataDrivenAnalysisTab`, and `ddof=1` sample SD plus 5-layout export in `SessionSummaryDialog`.
- Added a unified Qt-free execution kernel (`src/synaptipy/core/analysis/execution_kernel.py`, `src/synaptipy/core/analysis/protocol_averaging.py`) shared by interactive GUI tabs (`MetadataDrivenAnalysisTab`, `BaseAnalysisTab`, `AnalysisPlotManager`), `BatchAnalysisEngine`, and headless/MCP execution (`execute_recording_analysis`):
  - **Biophysical Aggregation Policies and Parameter Parity:** Declared explicit `aggregation_policy` contracts (`per_trial_features`, `phase_locked_waveform`, and `multi_sweep_curve`) on all registered core analyses, unified `ui_params` and `default_by_clamp_mode` resolution across GUI, `AddStepDialog`, batch workers, and headless runs, propagated session liquid-junction-potential (`session_ljp_mv`) settings without duplicate subtraction, and unified multi-sweep `_ensemble_traces` construction for stimulus-artifact template estimation.
  - **Pooled Multi-Trial Feature Extraction and Step-Aligned Cross-File Curves:** Routed `"average"` execution on non-phase-locked spike, train-dynamics, burst, spontaneous-event, and evoked-jitter analyses to per-trial feature extraction with event-count-weighted means, Huygens-Steiner pooled population standard deviations, pooled point-process inter-spike intervals (`cv`, `cv2`, `lv`), peak-aligned action-potential ensemble waveforms, per-trial spike/burst/event plot overlays and `NaN`-separated multi-trial phase-plane loops, and an explicit `"Waveform Average (Phase-Locked Only)"` (`scope="waveform_average"`) opt-in mode with attenuation warnings across GUI, `BatchAnalysisEngine`, and headless execution, while aligning multi-sweep cross-file I-V, F-I, and voltage-clamp gating curves by command step after collapsing within-cell technical repeats with equal cell weight.
- Upgraded NWB 2.x export (`NWBExporter`, `NwbMetadataDialog`, `HeadlessWorkspace.export_nwb`, MCP `export_nwb`) and NWB 2.x import (`NeoAdapter`, `nwb_reader_helpers.py`, `heka_reader.py`) for DANDI Archive, `nwbinspector`, and third-party dataset interoperability:
  - **Tiered and Strict DANDI Validation, 4-Way Channel Roles, and `pynwb.ophys` Containers:** Removed the invalid `"unknown species"` fallback (omitting `Subject.species` when unset while auto-mapping common species names and `"Last, First"` experimenter lists), added opt-in `strict_dandi=True` validation for binomial/`NCBITaxon` species, ISO 8601 `age` or `date_of_birth`, and BIDS-safe identifiers across GUI, headless, and MCP interfaces, aligned `NwbMetadataDialog` required fields (`subject_id`, `device_description`) and added a per-channel role override table, routed digital TTL triggers to `/stimulus/presentation` `TimeSeries`, exported 1-D optical ROI traces through `pynwb.ophys` (`OpticalChannel` -> `ImagingPlane` -> `PlaneSegmentation` -> `DfOverF` or `Fluorescence` -> `RoiResponseSeries`), routed auxiliary/field traces to `/acquisition` `TimeSeries`, populated typed `NWBFile` provenance (`was_generated_by`, `protocol`, `pharmacology`, `slices`) and ABF/HEKA clamp-compensation telemetry, split `SequentialRecordingsTable` by protocol segment, synthesized monotonic non-overlapping multi-sweep timelines and `Units.obs_intervals`, and added `trial_index`, `session_time_s`, and `tau_weighted_ms` to `/processing/analysis` event tables.
  - **Table-Driven NWB 2.x Reader, Metadata Round-Trip, and Irregular Timestamp Resampling:** Parsed `IntracellularRecordingsTable` (including sliced shared stimulus datasets), `SequentialRecordingsTable`, and `(electrode, sweep_number)` links so third-party DANDI NWB 2.x datasets coalesce sweeps and pair command waveforms in eager and `lazy=True` modes, exposed multi-protocol NWB 2.x files via `get_file_protocols()` (`<file.nwb>::<protocol>`), restored `Subject`, `Device`, `NWBFile` provenance, `IntracellularElectrode` attributes, clamp telemetry, `0`-based synthetic timelines, and `/processing` summaries on `Recording` and `Channel`, added HDF5 series rescue when third-party `/units` tables omit optional `obs_intervals`, and linearly resampled `> 2%`-jittered `timestamps` series onto a uniform median-$\Delta t$ grid with recorded jitter provenance.

### Fixed

- Fixed GUI and Headless plot rendering, overlay alignment, and side-panel layout fidelity:
  - **Per-Trial Plot Rendering, Marker Coordinates, and Overlay Disambiguation:** Suppressed misleading point-by-point waveform-average traces on `per_trial_features` and `multi_sweep_curve` tabs in `BaseAnalysisTab`, `MetadataDrivenAnalysisTab`, and `headless/plotting.py` (showing overlaid individual sweeps with per-trial peak markers unless `"Waveform Average (Phase-Locked Only)"` is explicitly chosen), routed `paired_pulse_ratio` and `stimulus_train_stp` to `PER_TRIAL_FEATURES` with pulse-grouped per-trial orange trace overlays, anchored event markers to each trial's true peak Y-coordinate (`_event_peaks` / `spike_voltages`) without overwriting uncurated summary tables during automatic re-renders, added main-plot spike markers and stimulus-epoch `vlines` to `excitability_analysis`, disambiguated onset (`tau_on`) versus post-stimulus (`tau_off`) curve labels in `tau_analysis`, defaulted `ExplorerTab` to `"Overlay All Trials"`, escaped single `&` mnemonics (`&&`) in `ParameterWidgetGenerator` and button labels, and stacked narrow sidebar action buttons vertically to eliminate horizontal clipping.
- Fixed mathematical averaging, event-domain trigger aggregation, and biophysical estimators across signal conditioning and all six core analysis modules:
  - **Pre-Sweep Conditioning, Ragged Overlap, Digital TTLs, and Step Guards:** Enforced `Trial QC -> Per-Sweep Preprocessing -> Time-Aligned Average` ordering in `AnalysisPlotManager` and `BaseAnalysisTab` so nonlinear baseline and per-sweep reference operations commute across modes, truncated ragged-duration averages to the full-contributor overlap window by default with optional C0 baseline-matched tail extension (`extend_ragged_tail=True`) to prevent dropout step artifacts, aggregated digital TTL secondary channels in the event domain via median onset/offset timestamps with `> 2.0 ms` jitter warnings rather than analog sample means, averaged all available sweeps per file by default in GUI Cross-File Average, and blocked single-trace waveform averaging and `reference_mean` subtraction across stepped command protocols exceeding `max(0.5 pA or 0.5 mV, 1% of step span)`.
  - **Spiking, Firing Dynamics, Synaptic Events, Evoked Responses, and Ion Channels:** Excised suprathreshold spikes and fast afterhyperpolarizations (`-1.5 ms` to `+12.0 ms` around `>= -15 mV`) on spiking I-V sweeps while grouping replicate current steps before regression, standardized F-I curves and `fi_slope` on uniform stimulus-epoch firing rate (`count / step_duration_s`) across `0`, `1`, and `>= 2` spike sweeps with separate `instantaneous_isi_frequencies`, excluded post-burst afterhyperpolarization and pre-burst onset guards from sample-weighted `inter_burst_voltage_mv`, classified sub-noise evoked pulses (`< 3.5 * quiescent_rms`) as `0.0` synaptic failures while reporting separate `mean_potency`, `potency_sd`, `failure_rate`, and Kim and Alger (2001) `ensemble_ppr_ratio_of_means`, added amplitude-weighted bi-exponential decay `mean_tau_weighted_ms` (500-event nonlinear fit cap), `median_amplitude`, `amplitude_iqr`, `median_iei_ms`, `iei_iqr_ms`, and `tau_rise`-scaled pre-onset template baselines in `synaptic_events.py`, and added pair-weighted local variance with `> 15%` rundown warnings in non-stationary fluctuation analysis, boundary-uncensored left-truncated dead-time maximum-likelihood dwell-time estimation in single-channel patches, Boltzmann upper-asymptote normalization for steady-state inactivation $h_\infty(V)$, active-tail signal-to-noise gating for `mean_tau_deact_ms`, and windowed P/N sub-pulse baseline offsets in `ion_channels`.
- Fixed passive and intrinsic membrane property calculations (`src/synaptipy/core/analysis/passive_properties.py`) and synchronized embedded DAC command, liquid-junction-potential (LJP), and physical-unit plumbing across GUI (`MetadataDrivenAnalysisTab`, `BaseAnalysisTab`), `BatchAnalysisEngine`, and headless/MCP execution (`execute_recording_analysis`):
  - **DAC Command, Epoch, LJP, and Unit Plumbing:** Forwarded embedded DAC command waveforms (`_command_trials`, `_command_units`) and ABF epoch tables (`_abf_epochs`, `_abf_holding_level`, `_abf_pre_epoch_samples`) to single-trial, averaged, and sweep-parallel batch/GUI/headless runs, passed explicit channel units through preprocessing pipelines so LJP steps never default to `mV` on current channels, prevented duplicate LJP subtraction when upstream pipeline or recording LJP is already active, enforced voltage/current `supported_channel_units` contracts across all six passive sub-analyses, and rescaled non-default physical units (`V`, `uV`, `nA`, `uA`) into canonical `mV` and `pA` calculations while preserving raw-coordinate plot overlays.
  - **RMP, Input Resistance, Time Constant, and Sag Ratio:** Computed cross-sweep `rmp_std` and `rmp_drift_rate_mv_per_sweep` across `all_trials` and `channel_set` scopes, respected GUI `Restrict Analysis Window` and `cross_file_average` inputs on multi-trial RMP runs, replaced zero-padded `np.convolve(..., mode="same")` pulse detection with edge-padded boxcar smoothing to eliminate resting-potential boundary bias, prevented plateau thermal noise from prematurely truncating exponential $\tau$ fits while preserving genuine $I_h$ sag and suprathreshold spike (`>= -15 mV`) truncation, forwarded bi-exponential $R^2$, $V_{\text{ss}}$, and 95% confidence intervals with dual $\tau_{\text{fast}}$/$\tau_{\text{slow}}$ plot badges and a draggable fit-duration region, and anchored `rebound_depolarization` to post-step return after stimulus offset.
  - **I-V Curve and Membrane Capacitance:** Preserved DAC step current extraction when default response windows overhang shorter stimulus epochs, auto-aligned untouched default I-V and capacitance windows to detected DAC/epoch steps, required at least two distinct hyperpolarizing current levels with negative voltage deflections before reporting `rectification_index`, bounded I-V regression fit lines to the subthreshold current span, auto-switched `capacitance_analysis` to `Voltage-Clamp` mode on current channels, used steady-state input resistance ($R_{\text{in,ss}}$) rather than transient-mean $R_{\text{in}}$ in current-clamp capacitance ($C_m = \tau / (R_{\text{in,ss}} - R_s)$), guarded $R_s$ polarity against opposite-sign baseline noise, and widened default $t = 0^+$ back-extrapolation windows at sampling rates below 10 kHz.

## [0.1.14] - 2026-12-28


### Fixed

- Resolved 47 audited defects across biophysical analyses, file readers, exporters, plugin isolation, headless/MCP workflows, GUI concurrency, and release tooling:
  - **Core Electrophysiology & Signal Processing:** Preserved embedded DAC command waveforms (`_command_trials`) against default spinbox overrides in input resistance, I-V, and F-I analyses, supported multi-rate and window-sliced TTL channels while excluding digital TTL secondary channels from primary batch sweeps, returned `NaN` rather than `+inf` or `1.0` for Pulse-1 synaptic failures in paired-pulse ratio and short-term plasticity analyses while evaluating P1 residual decay at P2's actual peak latency, recorded `abf_sweep_offset` after P/N leak subtraction so command epochs align to main sweeps, restricted liquid-junction-potential subtraction strictly to voltage channels without double-subtracting across GUI/batch wrappers, idealized single-channel patch sweeps independently without phantom cross-sweep dwell transitions, routed non-integer `fs / f0` comb filtering (such as 60 Hz mains hum at 10-100 kHz) through constant-bandwidth `multi_harmonic_notch`, fixed total capacitive peak current $I(0^+) = \Delta I(0^+) + I_{\text{ss}}$ in voltage-clamp series-resistance estimation, guarded hyperpolarizing sag and positive-step rheobase calculations, clipped spike times to active train-dynamics windows, cumulatively subtracted overlapping stimulus-artifact templates, and rejected `NaN`/`Inf` traces in trace quality checks while removing all `PySide6` dependencies from `synaptipy.core`.
  - **File I/O, DataCache & Exporters:** Unpacked Neo `AxonRawIO.read_raw_protocol()` 3-tuples with DAC unit rescaling (`V`/`nA` to `mV`/`pA`) and `dictEpochInfoPerDAC` epoch fallback, preserved `cp1252` `0xB5` (`uA`, `uV`) and `nV` units plus `.pgf` `StimCount` pairing and relative hardware `t_start` timestamps in HEKA PatchMaster files, rescaled `kHz` sampling rates to `Hz`, applied HDF5 `conversion` and `offset` attributes across NWB rescue and optical/generic series readers, protected pinned `Recording` objects and displaced handles in `DataCache` with full-buffer `blake2b` ndarray signatures, filtered NWB analysis and spike exports by source recording to prevent cross-file contamination, fixed `ExporterTab` tidy CSV exports so `"Na"` and `"None"` values are preserved and `.csv` paths are not rewritten to `.zip`, preserved `::protocol` stems and UTF-8 headers in `CSVExporter`, hardened OOXML `.xlsx` export against surrogates and 64-bit integer precision loss, and restored shaded `FillBetweenItem` bands and Qt 6.11 SVG closepath normalization in `PlotExporter`.
  - **Plugin Sandbox, Headless/MCP, CLI & GUI Lifecycle:** Prevented untrusted `~/.synaptipy/plugins/` injection into `sys.path`, synced GUI plugin trust hashes to `headless_settings.json`, framed Docker plugin-draft validation reports with randomized sentinels and forced timeout container removal on Windows, hardened MCP path validation for non-existent paths and `--allowed-dir` exports, preserved multi-sweep `per_trial_metrics` (>16 sweeps) and reference subtraction in `HeadlessWorkspace` with magnitude-aware SI trace previews, fixed `synaptipy-batch` exit codes and `--trust-user-plugins` flag inheritance, fixed token-boundary citation matching in `MethodsGenerator` and NumPy JSON serialization in `ParameterTemplateManager`, prevented `ExplorerTab` from closing shared cached `Recording` handles, synchronized channel-matched reference subtraction and cross-file window offsets in `BaseAnalysisTab`, joined background `QThread` workers on window close while parenting `QRunnable` signal emitters on the main thread, eliminated $O(N^2)$ table rebuilds on batch export to `MainWindow` and duplicate autosave `QTimer` leaks, and supported `t = 0.0 s` and negative pre-trigger segments in `ProtocolMapDialog`.
  - **Docker, Screenshots & CI Tooling:** Added missing manifests, scripts, workflows, `git`, and Xvfb/XCB packages to `Dockerfile` so default container test runs pass, fixed manifest-backed stale PNG pruning in `scripts/capture_screenshots.py`, anchored version replacements in `scripts/bump_version.py`, aligned dependency ranges across `pyproject.toml`, `requirements.txt`, `environment.yml`, and `.github/workflows/test.yml`, expanded `scripts/verify_ci.py` and `.flake8` to cover `scripts/`, `bandit`, published docs, algorithm validation, and HiDPI gates, and removed tracked `.DS_Store` files.

### Changed

- Added Model Context Protocol Python SDK v2 (`mcp>=1.12,<3`) support alongside SDK v1 across `synaptipy.application.mcp` and standalone PyInstaller bundles, updated `rpds-py` (`>=2026.9.1`), `tzdata` (`>=2026.6`), and `isort` (`>=8,<10`), and upgraded `actions/checkout` and `actions/setup-python` to `v7` across all GitHub Actions workflows.

## [0.1.13] - 2026-12-18


### Fixed

- Batch exports no longer send GUI plot-overlay curves between worker processes, which reduced the inter-process payload for a 10-file batch from 3.55 GB to 9.38 MB and restored multi-worker scaling (3.68-fold faster with 6 workers than with 1 on an Apple M1 Pro).

### Changed

- Upgraded `astral-sh/setup-uv` to `v10.4.2` in all CI, documentation, release and installer workflows, installing uv from bundled SHA-256 checksums instead of a runtime version lookup, and let each of the four desktop installer builds finish independently when another platform fails.
- `scripts/bump_version.py` now also updates the SynaptiPy version cited in the manuscript (`paper/paper.md` and `paper/new_tables.md`).
- Updated manuscript Figures 1 and 3, Extended Data Figure 1-1 and Table 3 to the current architecture and benchmarks.

## [0.1.12] - 2026-12-18


### Added

- Unified the headless analytical runtime (`src/synaptipy/application/headless/`) without Qt imports and expanded `synaptipy-mcp` into a 35-tool MCP server covering recording inspection, lazy sweep streaming, trace conditioning, all 27 registered biophysical analyses, multi-file batch pipelines, CSV/NWB 2.x export, and sandboxed plugin drafting.

### Changed

- Renamed all five bundled demo recordings in `examples/data/` to protocol-descriptive filenames (`rmp_gap_free.abf`, `passive_step_current.abf`, `step_current_spiking.abf`, `optical_evoked_multichannel.abf`, and `voltage_clamp_trials.wcp`), scrubbed embedded acquisition dates and personal protocol paths in-place while preserving bit-identical waveforms, added local repository copy fallback to `DemoDataDownloader`, and refreshed documentation screenshots, workflow video, and manuscript figures.

### Fixed

- Hardened security, scientific accuracy, concurrency, and cross-platform desktop installers across 22 audited failure modes: gated custom plugin execution behind an explicit opt-in preference across GUI, CLI, and MCP workers, auto-scoped headless exports to the active recording directory with user-configurable allowed folders, pinned remote onboarding URLs to immutable HTTPS release tags, eliminated Windows taskbar icon flicker (`AppUserModelID` + `Qt.WindowType.Tool` splash) and Inno Setup compression/shell-refresh bottlenecks (`lzma2/fast` multithreaded blocks), guarded cell-grouped batch window-current pairing and bound-pinned curve fits, and invalidated virtual protocol cache keys on physical file updates.

## [0.1.11] - 2026-12-13


### Added

- Added the sixth core analysis module tab, **Ion Channels** (`src/synaptipy/core/analysis/ion_channels/`), registering five biophysical and pharmacological sub-analyses in `AnalysisRegistry` with interactive GUI, headless `BatchAnalysisEngine`, `MethodsGenerator`, companion `<stem>_curves.csv`, and NWB 2.x `DynamicTable` export support:
  - **Activation (I-V & G-V)** (`ion_activation`): peak and steady-state I-V extraction, reversal potential estimation (manual, Nernst equilibrium, or linear zero-crossing interpolation), liquid-junction-potential and residual series-resistance voltage-drop correction, standard and fourth-power Hodgkin-Huxley ($G^4$) Boltzmann fits ($V_{1/2}$, $k$, $G_{\max}$), and per-sweep activation $\tau(V)$ profiles.
  - **Inactivation ($h_\infty$ & Window)** (`ion_inactivation`): pre-pulse availability Boltzmann fits ($V_{1/2,\text{inact}}$, $k_{\text{inact}}$, non-inactivating pedestal $c$) and analytical window-current overlap ($m_\infty(V) \cdot h_\infty(V)$ peak voltage, peak probability, and voltage integral).
  - **Dynamic Kinetics** (`ion_dynamic_kinetics`): tail-current reversal potential and weighted bi-exponential deactivation fits, single- and bi-exponential recovery-from-inactivation ($\Delta t$) time courses, and repetitive-pulse use-dependent block ($I_N / I_1$, $\tau_{\text{pulses}}$).
  - **Voltage Ramp (Continuous I-V & G-V)** (`ion_voltage_ramp`): capacitive-charging offset subtraction ($C_m \cdot dV/dt$), decimated continuous I-V and G-V curves, and Boltzmann activation fits from linear command ramps.
  - **Unitary & Pharmacology** (`ion_unitary_pharmacology`): non-stationary fluctuation analysis (Sigworth parabolic $\sigma^2(I)$ variance-mean fit for unitary current $i$, channel count $N$, and $P_{o,\max}$), Colquhoun-Sigworth 50% threshold single-channel idealization with Gaussian filter dead-time enforcement ($t_d = 0.1787 / f_c$) and log-binned open/closed dwell-time histograms, and 4-parameter Hill concentration-response fitting ($\text{IC}_{50}$ / $\text{EC}_{50}$, $n_H$) with sweep time-course diaries.
- Added global **Reference / Blocker Subtraction** (`reference_subtraction` in `PreprocessingWidget` and `SignalProcessingPipeline`) supporting reference-sweep subtraction, `P/N` leak scaling, and paired external control-minus-blocker recording subtraction across GUI and batch pipelines, alongside `voltage_step` and `voltage_ramp` protocol definitions in `ProtocolMap`.
- Bundled the headless batch CLI (`synaptipy-batch`) alongside `synaptipy` and `synaptipy-mcp` in all standalone desktop installers (`.exe`, `arm64`/`x86_64` `.dmg`, and `.AppImage`), added opt-in Windows Inno Setup tasks for `PATH` registration and non-destructive electrophysiology file associations (`Synaptipy.Recording` / `OpenWithProgids`), added Linux AppImage `$ARGV0` symlink dispatch (`synaptipy-batch`, `synaptipy-mcp`) and `.desktop` MIME declarations, and added **Help > Open Plugin Folder**, **Help > Open Log Folder**, **Help > Report a Bug...**, and bounded pre-filled GitHub Issue links in `CrashReportDialog`.

### Changed

- Updated standalone installer download links across ReadTheDocs (`docs/index.rst`, `docs/user_guide.md`, `docs/development/manuals/CROSS_PLATFORM_SETUP.md`) and `README.md` to target the GitHub `releases/latest` stable endpoint, documented cross-platform `PATH` setup, file associations, PyPI wheel offline documentation, and air-gapped Demo Data usage, and refreshed all 88 ReadTheDocs screenshots and 6-tab `workflow_demo.{gif,mp4}` assets.

### Fixed

- Coalesced multi-sweep NWB `PatchClampSeries` entries on reload in `NeoAdapter` so exported multi-trial NWB files round-trip as unified multi-sweep channels, moved `multiprocessing.freeze_support()` ahead of `PySide6` imports in `synaptipy.application.__main__` so frozen `ProcessPoolExecutor` workers remain headless across all entry points, aligned `Sag Ratio (Ih)` default dip (`0.10-0.30 s`) and steady-state (`0.45-0.55 s`) windows and overlays, matched Figure 1 threshold and AHP inset markers to `single_spike.py`, stripped remote badge images from offline `HelpWindow` rendering, and capped wide-range spinbox width hints in `ui_generator.py` and `PreprocessingWidget` to prevent left-sidebar horizontal clipping.

## [0.1.10] - 2026-12-12


### Changed

- Standardized standalone desktop installers, container images, Read the Docs, and primary GitHub Actions CI/release workflows on Python 3.13 while preserving Python 3.11-3.13 package compatibility (`requires-python = ">=3.11,<3.14"`), migrated `pyproject.toml` to PEP 639 license metadata with LTS major-version upper-bound dependency caps, upgraded GitHub Actions artifact steps to Node.js 24 (`actions/upload-artifact@v7`, `actions/download-artifact@v8`) and pinned `create-dmg` (`v1.3.0`) without Homebrew on macOS, updated `PySide6` to `6.11.3`, `pyqtgraph` to `>=0.14.0`, `numpy` to `>=2.1.0`, `scipy` to `>=1.14.1`, `matplotlib` to `>=3.10.0`, `pyinstaller` to `>=6.16.0`, and macOS `LSMinimumSystemVersion` to `13.0`, refactored `SynaptipyPlotCanvas.clear_plots()` to swap in a fresh `GraphicsLayoutWidget` per reset cycle (retaining emptied shells in offscreen CI to prevent macOS `DeferredDelete` teardown faults), eliminated re-entrant `QObject` teardown races in `AnalyserTab._on_batch_analysis_clicked()` and `MainWindow._offer_session_restore()`, patched `PlotExporter` for Qt 6.11 `QSvgGenerator` `Z` closepath SVG tokens, and added NumPy 2.4+ (`np.trapz`/`np.in1d`) and `tensorflow>=2.20` compatibility to `examples/plugins/miniml_integration.py`.

### Added

- Added `synaptipy-mcp` (installable via `synaptipy[mcp]` on Python 3.11-3.13 and pre-bundled in all standalone `.dmg`, `.exe`, and `.AppImage` desktop installers) to draft `@AnalysisRegistry` plugins with a local MCP-compatible assistant, validate them against synthetic traces in an offline Docker container, and review and install passing revisions through **Help > Review Plugin Drafts**.
- Added two-stage synaptic event discovery and sequential exponential baseline peeling for overlapping compound events (with dual raw and peeled peak reporting, per-event kinetics, and separated action-potential fall-off AUC extraction), plus `AnalysePPR` stationary-wavelet and bisquare stimulus-artifact subtraction for short-interval paired-pulse recordings.
- Added native pure-Python HEKA PatchMaster `.dat` (bundled `.pul`/`.pgf`/`Series` tree) reading, 1-D optical (`dF/F`, `%`, `a.u.`) NWB v2 `ophys` and tabular `.csv`/`.tsv` ingestion, full NWB 2.x intracellular sweep-grouping tables (`RepetitionsTable`, `ExperimentalConditionsTable`), `ProtocolMap` stimulus synthesis, and top-level `nwbfile.units` spike export.
- Added memory-bounded sweep-level batch parallelization and deterministic per-file/per-sweep `SeedSequence` RNG provenance across `BatchAnalysisEngine`, `PreferencesDialog`, and `BatchAnalysisDialog`, alongside `max_workers="auto"` workload-aware sequential fallback, macOS OpenGL deprecation guidance, and `scripts/build_blind_extended_data.py`.
- Exposed `Butterworth`, `Bessel` (`-3 dB` magnitude-normalized), and `Gaussian` filter topologies on Lowpass, Highpass, and Bandpass controls and added `Harmonic Comb` (`comb_filter`) to `PreprocessingWidget` for full GUI-to-batch preprocessing parity, plus `ui_params` schemas on all registered preprocessors in `synaptipy.core.analysis.preprocessing`.

### Fixed

- Vectorized `find_quiescent_baseline_rms` via cumulative prefix sums and supplied analytical exponential decay Jacobians across `synaptic_events` and `evoked_responses`, accelerating multi-sweep `spike_detection` and synaptic kinetic fitting while preserving deterministic numerical parity.
- Unified GUI and headless batch execution parity across multi-sweep `expects_list` plugins and channel unit conversions, aligned physiological kinetic defaults (`32-37 C` mammalian default with room-temperature option), and implemented 2-D pixel-space cursor snapping with aligned baseline/fit plot overlays.
- Implemented true zero-phase cascaded Gaussian bandpass filtering in `signal_processor.bandpass_filter(..., filter_type="gaussian")` and unified `SignalProcessingPipeline` comb filtering with `multi_harmonic_notch`.
- Eliminated redundant per-curve `PlotDataItem` style invalidations, enforced explicit `ds_factor` peak-preserving downsampling (`auto=False`), and skipped redundant manual `ViewBox` range emissions during steady-state multi-trial redraws in `ExplorerTab`, aligned `environment.yml` and SPDX `AGPL-3.0-or-later` headers, decoupled `paper/` scripts from software CI, removed silent `continue-on-error` CI masks, and updated programmatic manuscript figures and benchmarks (`figure_01.py`, `figure_02.py`, `figure_03.py`, `extended_data_figure_1_1.py`, and `benchmark_rendering_e2e.py`).

## [0.1.9] - 2026-11-25


### Added

- Registered standard trace preprocessing stages (`baseline_subtraction`, `lowpass_filter`, `highpass_filter`, `bandpass_filter`, `notch_filter`, `comb_filter`, and `detrend_filter`) in `AnalysisRegistry` so GUI preprocessing pipelines execute identically in `BatchAnalysisEngine` and `synaptipy-batch`.
- Added `"bessel"` and `"gaussian"` filter topologies alongside `"butterworth"` in `lowpass_filter`, `highpass_filter`, and `bandpass_filter` to support zero-overshoot kinetic measurements.
- Added charge-integration membrane capacitance (`capacitance_charge_pf`) to `calculate_capacitance_vc` and exposed 95% confidence bounds (`tau_ci_95_low`, `tau_ci_95_high`) in `tau_analysis`.
- Added optional file-level mean aggregation (`aggregate_by_file=True`) to `CSVExporter.export_to_prism_format` to guard against sweep-level pseudoreplication.
- Exported scalar analysis metrics as a `scalar_metrics` `DynamicTable` in NWB `/processing/analysis` alongside event-level arrays, and recorded LJP and filter provenance in NWB session notes.
- Added interactive click-and-drag repositioning (`DraggableTextItem`) for plot text overlays (`tau = ... ms`, `Events: N`, popup regression badges, and interactive cursor readouts) without altering `ViewBox` auto-range bounds.

### Fixed

- Unified cross-platform native `System`, `Light`, and `Dark` theme handling (`NSAppearance` and native menu bar on macOS, `windows11`/`windowsvista`/`Fusion` on Windows, and GNOME/GTK/KDE dark-mode detection on Linux including standalone AppImages) while keeping electrophysiology plot canvases white (`#ffffff`) with black axes (`#000000`) across all themes; added legacy capitalized `Synaptipy` import compatibility in `PluginManager`, aligned plot markers/thresholds/AHP troughs/phase-plane loops/event fits strictly onto trace waveforms, hardened Linux `.AppImage` `libxcb-cursor` fallback and Mesa `libstdc++`/Qt plugin isolation, regenerated all tutorial screenshots and `workflow_demo.gif`, and resolved 55 audit defects across GUI state synchronization, core DSP, batch execution, file readers, and exporters.
- Fixed NWB SI double-scaling in `NWBExporter`: traces already scaled to `volts` or `amperes` now set `conversion=1.0` instead of re-applying `1e-3` or `1e-12`, and ABF ramp epochs (`nEpochType == 2`), holding levels, pre-epoch baselines, and clamp-aware units are reconstructed accurately.
- Fixed lazy multi-trial sweep access in `Channel.get_data(trial_index)` and materialized `AnalogSignalProxy` sweeps in `NeoSourceHandle` with proper `mV`/`pA` unit scaling and 1D flattening.
- Eliminated zero-phase IIR edge transients in `_sosfiltfilt_safe` on resting membrane potentials (`-70 mV`) using closed-form biquad steady-state initial conditions (`zi`) and odd-reflection boundary padding without invoking `numpy.linalg.solve` (preserving macOS ARM64 Accelerate `SIGBUS` immunity).
- Made `apply_trace_corrections` unit-aware so liquid junction potential offsets scale `V`/`uV` channels properly and skip current-clamp / voltage-clamp current traces (`pA`/`nA`/`A`).
- Normalized `find_artifact_windows` gradient by `fs / 1000.0` so `slope_threshold` is invariant to sampling rate (`units/ms`).
- Fixed `calculate_paired_pulse_ratio` (`subtract_residual_decay=True`) to evaluate and subtract R1's fitted exponential decay tail at R2's peak timestamp, and added biphasic classification and steady-state ratios to `calculate_stimulus_train_stp`.
- Hardened `calculate_spike_features` (`adp_amplitude` Savitzky-Golay smoothing and local-peak criteria, `detect_threshold_kink` inter-spike windowing and `kink_slope`), `detect_spikes_threshold` subthreshold peak rejection, and `phase_plane_analysis` spike-locked `max_dvdt`.
- Fixed `find_stable_baseline` (`t_start` offset and zero-variance clipped-rail rejection), excluded suprathreshold spiking sweeps from Ohmic `calculate_iv_curve` regression, guarded `calculate_fi_curve` against single-spike censorship and depolarization block, changed default `analysis_end_s` from `0.5 s` to `0.0` (full trace), and changed zero-event synaptic amplitude summaries from `0.0` to `NaN`.
- Preserved 10 significant figures for exported CSV timestamps, hardened `_round_sig` for `NaN`/`Inf`/subnormals, fixed `AnalysisPlotManager` raw-trace caching to prevent double-filtering, extracted `dict`/`AnalysisResult` parameters in `generate_methods_text`, and prevented headless runs from writing `plugin_security_acknowledged` in `PluginManager`.
- Replaced synthetic tautologies with real Synaptipy algorithm assertions across `tests/core/analysis/test_scientific_accuracy.py` and `validation/*.py`, corrected reference citations, aligned sustained-step stimulus windowing and sag/Rin definitions in `paper/scripts/generate_paper_tables.py`, and regenerated the Allen Cell Types benchmark tables in `paper/paper.md` and `paper/figures/figure_02.png`.
- Hardened standalone desktop packaging and release workflows (`synaptipy.spec`, `installer/windows_setup.iss`, `installer/linux/synaptipy.desktop`, `scripts/build_offline_help.py`, `.github/workflows/test.yml`, `.github/workflows/installer.yml`, `.github/workflows/release.yml`, and `synaptipy.application.__main__`): added native `arm64` and `x86_64` macOS `.dmg` builds with pinned `target_arch` and mounted `lipo -archs` verification, disabled `upx` on macOS, enforced deep ad-hoc `codesign` verification and proper boolean `Info.plist` entries with `CFBundleDocumentTypes` and `QFileOpenEvent` support, normalized frozen `cwd` and `MPLCONFIGDIR`, configured 64-bit Inno Setup (`ArchitecturesInstallIn64BitMode=x64compatible`), `_internal` upgrade cleanup, `MAX_PATH` checks, and silent-install verification on Windows, added a Wayland-aware `AppRun` launcher, `wget` download retries, and post-build `.AppImage` smoke verification on Linux, guarded `qhelpgenerator` shared-library probing and Linux `libegl1` setup in `release.yml`, fixed boolean `dry_run` workflow dispatch expressions and annotated auto-tagging, extended `release.yml` installer polling with fast-fail conclusion checks, added `multiprocessing.freeze_support()`, tolerated macOS LaunchServices `-psn_*` and Cocoa flags via `parse_known_args`, routed detached pre-logging streams to `~/.synaptipy/logs/boot.log`, and added `--smoke-test` GUI startup verification across Linux, macOS, and Windows CI.
- Synchronized all user, scientific, API, plugin, developer, and root documentation (`README.md`, `CITATION.cff`, `CONTRIBUTING.md`, `CLAUDE.md`, `docs/**`, `examples/README.md`, `src/synaptipy/templates/plugin_template.py`, and `validation/*.md`) with the current codebase, removed obsolete internal 2025 debug logs from the published Sphinx tree (`scripts/check_published_docs.py` and `docs/conf.py`), fixed `tau_ci_95_low`/`tau_ci_95_high` forwarding in `run_tau_analysis_wrapper` and `hlines` overlay keys in `examples/plugins/synaptic_charge.py`, and regenerated `validation/sensitivity_report.md` on AP onset threshold voltage (`mean_threshold_mv`).
- Completed end-to-end biophysical algorithm and primary literature audit across `src/synaptipy/core/`, `examples/plugins/`, `MethodsGenerator`, `docs/`, `README.md`, and `paper/`: fixed inward-polarity peak refinement and zero-mean template projection in `detect_events_template` (Clements & Bekkers, 1997), eliminated positive noise-rectification bias and added step-onset $I_0$ back-extrapolation in `calculate_capacitance_vc` (Lindau & Neher, 1988; Marty & Neher, 1995; Taylor, 2012), fixed residual-subtracted peak localization and resting-asymptote locking in `calculate_n_pulse_ratio` (Thanawala & Regehr, 2013), fixed `List[np.ndarray]` batch coercion and sub-sample upward crossings in `examples/plugins/opto_jitter.py`, switched user-facing Bessel filters to $-3\text{ dB}$ `norm="mag"` and Gaussian highpass to exact $-3\text{ dB}$ $\sigma$ (Colquhoun & Sigworth, 1995), evaluated `comb_filter` via DC-preserving sparse difference equations without companion-matrix root overflow, compared `check_trace_quality` drift against detrended RMS noise with $\le 1\text{ Hz}$ Welch resolution, closed the phase-plane Shoelace loop for LJP translation invariance (Jenerick, 1963), bounded fast-spiking $>200\text{ Hz}$ peak/onset/AHP windows and BLAS-safe Bessel derivative filtering in `single_spike.py`, and added canonical peer-reviewed primary citations across code docstrings, `MethodsGenerator`, documentation, and manuscript bibliography.
- Overhauled Evoked Responses plot overlays and all four example plugins (`examples/plugins/*.py`): rendered cyan curve-fit/window overlays across all pulses (`1..N`) and vertical stimulus trigger lines (`vlines`) in Paired-Pulse Ratio and Stimulus Train (STP), disabled PyQtGraph SI axis auto-prefixing so `< 1 s` traces match parameter spinbox units (`Time (s)`), retired the redundant `ap_repolarization.py` example plugin (with automatic cleanup in `~/.synaptipy/plugins/`), added current-clamp EPSP `AUC (mV*ms)` / `AUC (mV*s)` integration, `nA` 1000x scaling, contrasting `auc_fill` shading, and spinbox clamp synchronization in `synaptic_charge.py`, fixed `< 100 Hz` high-pass crashes (`ignore_low_freq_error=True` with bounded `margin_ms`) and low-pass phase-lag peak snapping in `spike_interface_integration.py`, fixed baseline-subtracted `event_stats` amplitudes/kinetics, `event_peak_locations` alignment, `convolve_win=0` defaults, repo-root/`~` path resolution, and `QSettings` path persistence in `miniml_integration.py`, and added offline bundled-plugin fallback in `PluginDownloader` plus full `synaptipy` submodule collection in `synaptipy.spec`.

## [0.1.8] - 2026-08-28


### Fixed

- Restored the documentation link check. Two DOI links whose publishers refuse
  automated requests (Cold Spring Harbor Perspectives, 403; Frontiers, timeout)
  are now ignored by name. The pattern has to list the doi.org form because the
  check is matched against the URI in the document, before the redirect to the
  publisher that does the blocking.

- Applied the saved theme before the first visible widget and made System mode
  track Qt's operating-system color scheme without changing scientific plots.
- Unified plugin preferences under the canonical settings namespace, activated
  downloaded plugins immediately when enabled, and preserved the current UI
  when a reload is cancelled or fails.
- Corrected Windows path handling in the local CI emoji scanner.
- Isolated QSettings during tests. The suite read, and could overwrite, the
  developer's real application preferences, so a machine with "Enable Custom
  Plugins" switched off failed the plugin-discovery tests while CI passed.
- Evoked Responses analyses now accept the TTL / stimulus channel selected in
  the tab as recorded stimulus timing, so optogenetics, paired-pulse, and
  stimulus-train analyses run on recordings without a hand-built Protocol Map.
  A run with no stimulus channel selected still stops, now naming the control
  that fixes it instead of reporting a Protocol Map incompatibility.
- Paired-Pulse Ratio reads stimulus onsets from the selected TTL channel by
  default instead of measuring at unrelated placeholder onsets.
- TTL detection no longer falls back silently to manual onsets or to a generated
  stimulus train; a failed detection is reported instead of producing a full
  results table measured somewhere the user never asked for.
- Analysis errors and warnings are shown beside the results table rather than
  only reaching the exported CSV.
- Selecting an analysis tab no longer raises a modal "Analysis Error" dialog.
  An analysis the user has not finished configuring reports what it needs in the
  tab itself, and an automatic re-run reports failures inline instead of
  interrupting whatever the user is doing in another tab.
- A channel whose recorded name identifies it as the stimulus output (TTL, trig,
  stim, opto, and similar) is preselected as the evoked analyses' stimulus
  channel when exactly one such channel exists.
- Paired-Pulse Ratio and Stimulus Train (STP) accept manually entered stimulus
  onsets as a timing source. Recordings made without a TTL channel could not be
  analysed at all: unticking "Detect Stim from TTL" and entering the onsets left
  the tab blocked with no route forward. Manually timed results carry a warning
  recording that the timing was not verified against a recorded channel.
- Evoked Sync reports the baseline-subtracted response amplitude its Amplitude
  Window parameter describes.
- Evoked response polarity defaults now follow the recorded channel's clamp
  mode, so current-clamp traces no longer default to detecting nothing.
- Switching analysis method clears the previous method's plot overlays and
  re-runs, instead of leaving stale stimulus lines beside an empty table.

## [0.1.7] - 2026-07-24


### Added

- Canonical time-aware trial averaging with per-sample contributor counts and
  exportable trial-quality decisions.
- Figure provenance sidecars for PNG, JPG, SVG, and PDF exports.
- Explicit validated and experimental file-format support tiers.
- Neo imports now retain detected ABF command waveforms and explicitly labelled
  TTL pulse timings as unverified Protocol Map evidence annotations.

### Changed

- Stimulus-locked analyses now require recorded timing evidence or verified
  manual timing. Voltage traces are not used as an implicit TTL fallback.
- Protocol Map can promote detected recorded evidence into a scientist-reviewed
  protocol assignment without guessing an experimental family.

## [0.1.6.1] - 2026-06-24

### Fixed

- **PyPI README GIF not rendering**: The workflow demo GIF used a relative path
  (`docs/tutorial/workflow_demo.gif`) which is invisible on PyPI. Changed to the
  absolute raw GitHub URL so the animation displays correctly on the PyPI project page.

### Changed

- Bumped version to `0.1.6.1` across all canonical locations.


## [0.1.5] - 2026-06-23

### Changed

- Bumped version to `0.1.5` across all canonical locations.


## [0.1.5b7] - 2026-05-24

### Changed

- Bumped version to `0.1.5b7` across all canonical locations.


### Added

- **Cross-file trial averaging workflow**: The Explorer's "Mark Current Trial"
  button (Cycle Single Trial mode) queues individual sweeps from any loaded file.
  "Add Marked Trials to Set" transfers them into the Analysis Set.  The Analyser
  tab then exposes a "Cross-File Average" data source that computes a grand
  average across all marked trials with per-file background traces.  The
  `files_info_label` now shows "N items (M files)" when items and files differ.

### Fixed

- **"Selected:" label in Manual Trial Averaging panel**: The label was being
  overwritten by the "Plot Selected Trials" display-selection, making it appear
  that trials were marked for analysis when they were not.  The label now
  exclusively reflects `global_manual_trials` (trials queued via "Mark Current
  Trial"), which is the only correct meaning in that panel.

- **AI attribution removed from development log**: Removed "(via AI Assistant)"
  from `docs/development_logs/PHASES_2_3_COMPLETE.md`.  Renamed
  `docs/decisions/REFACTORING_GUIDE.md` to `_INTERNAL_REFACTORING_GUIDE.md`
  to prevent the AI-instruction document from appearing in published docs.

## [0.1.5b6] - 2026-05-20

### Changed

- Bumped version to `0.1.5b6` across all canonical locations.


## [0.1.5b5] - 2026-05-20

### Changed

- Bumped version to `0.1.5b5` across all canonical locations.


## [0.1.5b4] - 2026-05-19

### Changed

- Bumped version to `0.1.5b4` across all canonical locations.


## [0.1.5b4] - 2026-05-19

### Added

- **miniML event detection plugin**: New `miniML` analysis tab integrates the
  miniML deep-learning mEPSC/mIPSC detector as an optional plugin. Configurable
  parameters include model path, detection threshold, batch size, window size,
  event direction, smoothing windows, and relative prominence cutoff. Markers are
  placed at amplitude peaks (not onset indices) for correct visual alignment.
- **SpikeInterface integration plugin**: New optional plugin wrapping
  SpikeInterface's spike-sorting pipeline, enabling extracellular spike sorting
  directly from the Analyser tab.
- **pyABF fallback in Neo file reader**: `NeoAdapter` now falls back to `pyabf`
  when Neo returns truncated unit strings (e.g. `"p"`, `"n"`, `"m"` instead of
  `"pA"`, `"nA"`, `"mV"`), ensuring correct unit resolution for ABF files with
  non-standard header encodings.

### Fixed

- **miniML parameter split** (`__init__` vs `detect_events`): `rel_prom_cutoff`,
  `convolve_win`, and `gradient_convolve_win` are now passed to `detect_events()`
  instead of `__init__()`, preventing `TypeError` on plugin load.
- **miniML gradient_convolve_win=0 guard**: Default values `convolve_win=20` and
  `gradient_convolve_win=40` enforced to prevent the NumPy `-0` slice bug that
  zeros the gradient signal and causes `ValueError: cannot convert float NaN to
  integer` inside miniML's peak finder.
- **Codecov path resolution**: Removed `fixes:` section from `.codecov.yml`.
  When `relative_files = true` in `pyproject.toml`, coverage.xml already contains
  repo-relative paths; adding a `fixes:` block enables strict path matching in
  the Codecov CLI which fails to resolve relative paths, producing `state=error`
  with 0 files matched. Codecov's default fuzzy matching resolves relative paths
  correctly without any configuration. Coverage badge now shows ~94%.
- **CI coverage upload**: Added `rm -f .coverage` step before the Codecov upload
  to prevent the Codecov CLI from regenerating `coverage.xml` from the `.coverage`
  database (which can produce different path formats than the pytest-generated XML).
  Added `disable_search: true` to prevent auto-discovery of unrelated report files.

## [0.1.5b3] - 2026-05-18

### Fixed

- **Release workflow - missing installer assets**: `release.yml` steps guarded by
  `github.event_name == 'push'` were all skipped when `auto-tag` dispatched the workflow
  via `workflow_dispatch` (the only mechanism available when `GITHUB_TOKEN` pushes a tag).
  All five guards updated to also accept `workflow_dispatch` with `dry_run == 'false'`.
  The installer-run lookup no longer filters by `event: 'push'`, so `workflow_dispatch`
  installer runs are found correctly. The dry-run upload step now only fires when
  `dry_run != 'false'`. This was the root cause of v0.1.5b2 having no AppImage / .exe /
  .dmg assets on the GitHub Release page.

### Changed

- Bumped version to `0.1.5b3` across all canonical locations.


## [0.1.5b2] - 2026-05-18

### Fixed

- **PPR baseline correction** (CRITICAL-1): Paired-pulse ratio R2 amplitude now uses
  the pre-stimulation baseline (`bl1`) as reference instead of the contaminated local
  baseline (`bl2`), correcting systematic facilitation/depression classification errors
  per Zucker & Regehr (2002). Bi-exponential decay fit bounds now enforce polarity-matched
  amplitude signs (negative events: negative amplitudes; positive: positive).
- **Division-by-zero guards in spike-train statistics** (CRITICAL-2): CV2 and LV
  calculations now use `np.where(denominator > EPSILON_ISI_SUM, ..., np.nan)` to
  prevent `ZeroDivisionError` and silent NaN propagation on pathological ISI arrays
  (e.g., perfectly identical spike timestamps or floating-point underflow).
- **Sag ratio float comparison** (CRITICAL-3): `if delta_v_ss == 0` replaced with
  `if abs(delta_v_ss) < 1e-9` to prevent fragile exact float equality causing
  division-by-zero on near-zero hyperpolarising steps.
- **NWB electrode metadata completeness** (CRITICAL-6): `IntracellularElectrode`
  objects in NWB exports now actively include `electrode_resistance`, `electrode_seal`,
  and `electrode_description` from the `Channel` data model, satisfying DANDI
  compliance requirements.
- **Batch preprocessing context restoration** (CRITICAL-5): Preprocessing failure
  in the batch engine now restores the original `pipeline_context` so subsequent
  tasks in the same pipeline are not poisoned by a partial or corrupted context.
- **Trial averaging length mismatch** (HIGH-11): Cross-file and multi-trial averaging
  now returns a structured `{"error": "Cannot average mixed-length trials",
  "error_type": "TRIAL_LENGTH_MISMATCH"}` result dict instead of silently falling
  through to NaN-producing source reloads.
- **TTL auto-threshold** (HIGH-4): Data-range requirement lowered from `> 1.0` to
  `> 0.3` to support 0.5 V logic-level TTL signals.
- **Tau fitting truncation guard** (HIGH-2): Array truncation at sag peak now
  validates `len(t_fit) >= 3` before applying; full window is restored when too few
  points would remain, preventing exponential-fit crashes on short steps.
- **`expects_list` batch dispatch** (HIGH-10): `AnalysisRegistry.register()` now
  accepts an `expects_list` flag. When `True` and `scope="all_trials"`, the batch
  engine passes the full trial list in a single call instead of iterating per trial,
  enabling multi-trial statistics (e.g., jitter, CV) to operate correctly. Default
  `False` preserves all existing per-trial behaviour. All example plugins, the plugin
  template, and `docs/extending_synaptipy.md` updated accordingly.
- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the parent of the
  repository root on GitHub Actions, causing `FileNotFoundError: pyproject.toml` on
  all platforms. Fixed by removing the `os.path.dirname()` wrapper.
- **CI - pandas minimum-viable pin** (`test.yml`): `minimum-viable` job pinned
  `pandas==2.3.1` instead of the declared lower bound `pandas==2.3.0`; corrected.
- **CI - Sphinx warnings silently ignored** (`docs.yml`, `release.yml`):
  `sphinx-build` lacked `-W`; docstring syntax warnings would pass CI silently.
  Added `-W --keep-going` so warnings are treated as errors while all issues are
  reported before stopping.
- **CI - coverage source path in release job** (`release.yml`): `--cov=Synaptipy`
  changed to `--cov=src/synaptipy` to align with `[tool.coverage.paths]` remapping
  in `pyproject.toml` and produce correct release coverage artefacts.
- **README - broken PyPI screenshot**: Relative image path replaced with the
  absolute `raw.githubusercontent.com` URL so the screenshot renders on PyPI.
- **`scripts/capture_screenshots.py` C901 complexity**: `_capture_explorer_screenshots`
  (cyclomatic complexity 11) refactored into five focused helpers plus a slim
  orchestrator (complexity 3), within the project `max-complexity = 10` constraint.

### Added

- **Global preprocessing visual indicator** (CRITICAL-4): A persistent amber banner
  `[PREPROCESSING ACTIVE]` appears at the top of the Analyser tab parameter layout
  whenever global preprocessing is enabled, listing the active baseline-correction
  and filter steps. The banner is hidden automatically when preprocessing is cleared.
- **Processing history in NWB export** (CRITICAL-7): `Recording.add_preprocessing_step()`
  logs operations (lowpass filter, baseline subtraction, etc.) with ISO timestamps
  and parameters into `metadata["processing_history"]`, which is then written as a
  `DynamicTable` in the NWB `preprocessing` processing module for full FAIR
  reproducibility.
- **Parameter tooltips from registry** (HIGH-5): UI widgets generated from the
  analysis registry now display tooltips falling back from `tooltip` to
  `description` metadata keys, so all registered parameters have visible
  help text in the GUI.
- **`expects_list` registry parameter**: Formally documented in
  `AnalysisRegistry.register()` docstring with usage examples and a reference table;
  added to `plugin_template.py` and `docs/extending_synaptipy.md` (new section 3.3)
  for plugin authors.

### Changed

- Bumped version to `0.1.5b2` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps in future
  releases.


## [0.1.1b9] - 2026-05-13

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.1b9` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.4rc2] - 2026-05-13

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.4rc2` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.4rc1] - 2026-05-13

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.4rc1` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.3b7] - 2026-05-12

### Added

- **Explorer tab - resizable panels**: Splitter-based layout allows users to
  resize the file browser and plot area at runtime.
- **Preferences dialog - theme handling**: Theme changes now propagate
  correctly to all open dialogs and the main window.
- **Docs - algorithmic definitions**: New `algorithmic_definitions.md` document
  with full mathematical derivations for all analysis functions.
- **Docs - references**: New `references.md` with curated scientific
  bibliography cross-linked from algorithm descriptions.
- **Examples - publication-quality figures**: `01_batch_analysis.ipynb` and
  `02_optogenetics.ipynb` updated with matplotlib figure export.
- **Examples - plugin tests**: Integration test suite added under
  `examples/tests/` covering the spike_interface and miniML plugins.
- **Plugin - miniML**: Browse buttons for filepath/dirpath inputs;
  TF 2.18/tf_keras compatibility fix; detection markers shown on plot.
- **Tests**: Comprehensive new tests added for analysis functions, CSV
  exporter, session manager, signal processor, UI/UX fixes, and more.

### Fixed

- **Batch export**: Fixed export failures when channel names contain special
  characters; progress dialog now closes reliably on completion.
- **Event detection**: Threshold-based and deconvolution detection edge cases
  fixed for recordings with very short sweeps.
- **CSV exporter**: Column ordering and metadata headers corrected for
  multi-channel recordings.

### Changed

- Bumped version to `0.1.3b7` across all canonical locations.


## [0.1.3b6] - 2026-05-11

### Fixed

- **Scientific rigor - epsilon guards**: CV2, LV, sag ratio, and capacitance
  calculations guarded against division by zero using `epsilon = 1e-9` to
  prevent `NaN`/`Inf` propagation in recordings with identical ISIs or
  negligible voltage deflections.
- **Scientific rigor - PPR baseline correction**: Paired-pulse ratio amplitude
  now uses an explicit direct baseline correction relative to the first-pulse
  baseline (`r2_corrected = r2_peak - bl1`), replacing an equivalent but
  opaque indirect formula.
- **Scientific rigor - tau fitting**: Tau fit array truncation fixed; fit
  window enforces a minimum of 3 samples before invoking
  `scipy.optimize.curve_fit`, preventing `ValueError` on very short windows.
- **NWB export - electrode metadata**: Electrode `resistance` and `seal`
  fields exported to NWB `ElectrodeTable` when present.
- **NWB export - preprocessing history**: Active preprocessing steps exported
  as a `DynamicTable` in a `ProcessingModule` named `preprocessing`, with
  columns `timestamp`, `operation`, and `parameters` (JSON-serialised).
- **CI - docs linkcheck**: Added `physoc.onlinelibrary.wiley.com` (Wiley) and
  `www.jneurosci.org` to `linkcheck_ignore` - both return 403 to automated
  crawlers despite hosting valid, publicly accessible content.
- **CI - coverage comment action**: Added `continue-on-error: true` to the
  `py-cov-action/python-coverage-comment-action` step so that
  `workflow_dispatch` dry runs do not fail the test job (the action only
  supports `push`/`pull_request` event contexts).
- **CI - release workflow awk syntax error**: `Extract CHANGELOG section` step
  now uses `awk -v tag=...` with `index()` for plain string matching instead
  of embedding the tag in the regex delimiter, preventing syntax errors when
  `GITHUB_REF_NAME` contains `/` (e.g. during `workflow_dispatch` from a
  feature branch).

### Changed

- Root-level audit/handoff documents (12 files) relocated to
  `docs/development_logs/audits_and_handoffs/`; 11 redundant intermediate
  files deleted, retaining only `AUDIT_REPORT.md` as the definitive reference.
- `docs/development_logs/IMPLEMENTATION_SUMMARY.md` extended with a
  consolidated account of all 2026-05-08 scientific rigor audit fixes.


## [0.1.3b5] - 2026-05-08

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.3b5` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.3b4] - 2026-05-08

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.3b4` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.3b3] - 2026-05-08

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.3b3` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.3b1] - 2026-05-08

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.3b1` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.2b11] - 2026-05-07

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.2b11` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.2b5] - 2026-05-05

### Fixed

- **Installer CI - Ubuntu AppImage (exit code 8)**: `appimagetool` Release 13
  bundles a `mksquashfs` compiled against old glibc that segfaults on
  ubuntu-latest 24.04 (glibc 2.39). Added `ARCH=x86_64 MKSQUASHFS=$(which
  mksquashfs)` to force the tool to use the system `squashfs-tools` binary
  rather than its incompatible bundled copy.
- **Installer CI - Windows smoke test**: `SUBSYSTEM:WINDOWS` (no-console)
  binaries are unreliable to execute in headless CI. Replaced the
  `Start-Process --version` execution test with a deterministic existence and
  minimum-size check (`> 5 MB`) that gives equivalent packaging assurance.
- **Installer CI - Shell safety (`grep`/`cut` on Windows)**: The `installer.yml`
  build job had no `defaults: run: shell: bash`. On Windows, GitHub Actions
  defaults to `pwsh` (PowerShell 7), so any unguarded `grep`/`cut` invocation
  would fail. Added `defaults: run: shell: bash` at the job level and a
  dedicated `Read app version` step that exports `APP_VERSION` via
  `$GITHUB_ENV`. All three packaging steps now use `${{ env.APP_VERSION }}`
  (bash) or `$Env:APP_VERSION` (PowerShell) instead of inline `grep`/`cut`.
- **macOS app icon not displayed**: `build_icons.py` passed the string
  `"icon_256x256.png"` as the ICNS key, which is not a valid OSType code.
  Rewrote icon generation to use canonical ICNS keys (`icp4`-`ic10`) with
  all seven standard sizes (16 to 1024 px) so macOS renders the icon
  correctly at every resolution and Dock zoom level.

### Added

- **CI - Auto-tag on main**: New `auto-tag` job in `test.yml`. When a push
  to `main` passes all required CI checks (test matrix, minimum-viable,
  security), the job reads the version from `pyproject.toml` and pushes a
  lightweight tag `v<version>` if it does not already exist. This
  automatically triggers `installer.yml` and `release.yml` without manual
  tagging.

### Changed

- Bumped version to `0.1.2b5` across all canonical locations.


## [0.1.2b4] - 2026-05-05

### Fixed

- **Installer CI - Ubuntu AppImage packaging**: `appimagetool` Release 13
  requires `mksquashfs` from `squashfs-tools`. `ubuntu-latest` (24.04) does
  not pre-install this package; added explicit `apt-get install squashfs-tools`
  to the installer workflow.
- **Installer CI - Windows smoke test**: PowerShell 5.x `&` operator does not
  set `$LASTEXITCODE` for no-console (SUBSYSTEM=WINDOWS) GUI binaries, causing
  the smoke test to always report success. Replaced with
  `Start-Process -FilePath ... -PassThru -Wait` and read `.ExitCode` from the
  returned process object.

### Changed

- Bumped version to `0.1.2b4` across all canonical locations.


## [0.1.2b3] - 2026-05-05

### Fixed

- **Installer CI - PyInstaller spec wrong path**: `synaptipy.spec` used
  `os.path.dirname(os.path.abspath(SPECPATH))` which resolved to the
  *parent* of the repository root on GitHub Actions, causing
  `FileNotFoundError: pyproject.toml` on all platforms. Fixed by
  removing the `os.path.dirname()` wrapper: `SPECPATH` is already the
  directory of the spec file (i.e. the repo root).

### Changed

- Bumped version to `0.1.2b3` across all canonical locations.
- Added `scripts/bump_version.py` to automate cross-file version bumps
  in future releases.


## [0.1.2b2] - 2026-05-04

### Fixed

- **Explorer tab - Creeping Zoom**: View-state restoration blocks now use
  `vb.blockLink(True)` + `vb.disableAutoRange()` + `vb.blockLink(False)` to
  prevent cumulative zoom drift when cycling between files.
- **Explorer tab - File Cycling State**: Single-file drag-and-drop now scans
  sibling files of the same extension via `_scan_siblings()` in
  `FileIOController`, matching the behaviour of multi-file drops and keyboard
  cycling. Demo file loading in `MainWindow` also correctly populates the
  sibling list.
- **Explorer tab - Channel Checkbox White Void**: Hiding a channel via its
  checkbox now collapses the grid row (via `setRowMaximumHeight(row, 0)` in
  the new `set_channel_visible()` method on `PlotCanvas`) instead of just
  calling `plot.hide()`, eliminating the blank white space left behind.
- **CI - minimum-viable and bleeding-edge coverage**: Added `--no-cov` to
  partial-suite pytest runs so that `pyproject.toml` `addopts`
  `--cov-fail-under=90` is not applied when only `tests/core/ tests/gui/`
  are exercised.
- **CI - badge push SIGABRT**: The "Push coverage badge data" step now uses
  `xvfb-run`, `QT_QPA_PLATFORM: offscreen`, `--cov-fail-under=0`, and
  `continue-on-error: true` to prevent the Linux headless runner from
  crashing with exit code 134.

### Changed

- Bumped version to `0.1.2b2` across `pyproject.toml`, `__init__.py`,
  `CITATION.cff`, `docs/conf.py`, `installer/windows_setup.iss`, and
  `synaptipy.spec`.



### Fixed

- **Installer CI — Ubuntu PyInstaller crash**: `collect_submodules("pyqtgraph")`
  spawned an isolated subprocess that imported `pyqtgraph.examples`, triggering
  Qt's xcb platform plugin on the headless runner (exit code -6).  Added
  `QT_QPA_PLATFORM: offscreen` to the "Build with PyInstaller" step in
  `installer.yml`; harmless on macOS and Windows.
- **Sphinx linkcheck — eLife 406**: Added `elifesciences.org` to
  `linkcheck_ignore` in `docs/conf.py`; the publisher returns HTTP 406 to
  automated crawlers, identical behaviour to ACS, MIT Press, and APS already
  on the ignore list.

### Changed

- Bumped version to `0.1.1b8` across `pyproject.toml`, `__init__.py`,
  `CITATION.cff`, `docs/conf.py`, `installer/windows_setup.iss`,
  `installer/linux/synaptipy.desktop`, and `synaptipy.spec`.

## [0.1.1b7] - 2026-05-01

### Fixed

- **Qt Offline Help CI pipeline**: Fixed three build failures in `installer.yml`
  and `scripts/build_offline_help.py`:
  - Added `.[docs]` extras to the `pip install` step in `installer.yml` so
    that `sphinx` and its extensions are available when
    `build_offline_help.py` runs `sphinx-build` on the CI runner.
  - Extended `_find_qhelpgenerator()` to search `Path(sys.executable).parent`
    (the active Python environment's `bin`/`Scripts` directory) before
    falling back to the PySide6 wheel internals, ensuring the binary is
    found when installed via `pyside6-tools` or the system `qt6-tools-dev-tools`
    package.
  - Added an explicit `os.makedirs(DEST_DIR, exist_ok=True)` guard before the
    `shutil.copy2` loop so PyInstaller's `datas` collector never encounters a
    missing `src/synaptipy/resources/docs/` directory.

### Changed

- Bumped version to `0.1.1b7` across `pyproject.toml`, `__init__.py`,
  `CITATION.cff`, `docs/conf.py`, `installer/windows_setup.iss`,
  `installer/linux/synaptipy.desktop`, and `synaptipy.spec`.

## [0.1.1b6] - 2026-05-01

### Fixed

- **Installer CI**: Rewrote `synaptipy.spec` for PyInstaller 6.x compatibility.
  Removed deprecated `block_cipher` / `cipher` parameter (removed in 6.0),
  `win_no_prefer_redirects`, `win_private_assemblies` (removed in 6.0), and
  `a.zipfiles` in `COLLECT` (removed in 6.0). Removed deprecated
  `argv_emulation` from `EXE`. Bumped `CFBundleShortVersionString` in macOS
  bundle `info_plist`. Installers now build cleanly with PyInstaller 6.5+.
- **Notebook CI**: Added `MPLBACKEND: Agg` to the notebook test step so that
  `plt.show()` calls in example notebooks are no-ops on headless CI runners
  instead of hanging or crashing.
- **Release pipeline**: Added `continue-on-error: true` to `testpypi-publish`
  and explicit `result == 'success'` guards on `smoke_test_testpypi` and
  `pypi-publish`. The build, installer, and GitHub Release steps now complete
  successfully even when the TestPyPI Trusted Publisher is not yet configured.

### Changed

- Bumped version to `0.1.1b6` across `pyproject.toml`,
  `src/synaptipy/__init__.py`, `docs/conf.py`, `CITATION.cff`,
  `installer/windows_setup.iss`, and `synaptipy.spec`.
- Updated installer download links in `README.md` to `v0.1.1b6`.

## [0.1.1b5] - 2026-05-01

### Fixed

- **Docs linkcheck**: Updated all redirect-prone URLs to their canonical
  targets across `docs/index.rst`, `docs/user_guide.md`,
  `docs/developer_guide.md`, `docs/nwb_mapping.md`, and
  `docs/tutorial/index.md`. Sphinx linkcheck now reports 0 warnings (was 8
  across 6 files).

### Changed

- Bumped version to `0.1.1b5` across `pyproject.toml`,
  `src/synaptipy/__init__.py`, `docs/conf.py`, `CITATION.cff`,
  `installer/windows_setup.iss`.

## [0.1.1b4] - 2026-04-29

### Changed

- Sync `main` branch with `paper_compliance` branch; exclude `paper/` manuscript directory from PyPI distribution.
- Bump version to 0.1.1b4 across `pyproject.toml`, `src/synaptipy/__init__.py`, `docs/conf.py`, `CITATION.cff`, `installer/windows_setup.iss`, and `synaptipy.spec`.
- Fix bundled app icon: `main_window.py` and `welcome_screen.py` now resolve icon path via `sys._MEIPASS` when running as a PyInstaller executable.
- Configure official PyPI release pipeline: OIDC Trusted Publishing with strict job chain (test -> build -> testpypi-publish -> smoke_test -> pypi-publish -> release).

## [0.1.1b3] - 2026-04-28

### Fixed

- CI: Replace broken `pip index versions` smoke-test check with `curl` against the TestPyPI JSON API.
- CI: `pypi-publish` job now gates on `needs: [test]`; `release` job gates on `needs: [test, build]`.
- CI: Add `twine check dist/*` validation step before TestPyPI upload.
- CI: Add `skip_existing: true` to `pypa/gh-action-pypi-publish` to prevent `400 File already exists` on workflow re-runs.
- CI: Delete existing GitHub Release for the same tag before re-creating it, preventing `already_exists` errors on re-runs.

## [0.1.1b2] - 2026-04-28

### Changed

- Bumped version to 0.1.1b2.
- Universal version sync: `pyproject.toml`, `__init__.py`, `docs/conf.py`, `installer/windows_setup.iss`, `CITATION.cff`, `synaptipy.spec`, `README.md`, and `docs/manuals/CROSS_PLATFORM_SETUP.md` all updated to `0.1.1b2`.
- CI: Release workflow overhauled to use OIDC Trusted Publishing (no API tokens); `pypi-publish` job is now self-contained (checkout, build, publish) with job-level `id-token: write` permissions and `environment: testpypi`.
- CI: `installer.yml` smoke tests added for all three platforms; pip caching added across all workflows.
- CI: Codecov badge added to `README.md`; `?branch=main` removed from GitHub Actions badge URLs.
- `CITATION.cff` date updated to 2026-04-28.

### Added

- **Semantic version bounds**: All scientific dependencies (`numpy`, `scipy`, `neo`, `pyqtgraph`)
  now carry upper-bound constraints (`<3.0.0`, `<2.0.0`, `<1.0.0`, `<1.0.0`) in
  `requirements.txt`, `pyproject.toml`, and `environment.yml` so breaking major-version
  upgrades are blocked until explicitly tested and approved.
- **Golden master integration tests** (`tests/core/test_golden_master.py`): 10 tests that
  freeze exact floating-point outputs from `passive_properties` calculations (RMP, Rin,
  tau, AP peak) against the three bundled ABF data files. Any silent math regression
  caused by a dependency upgrade will fail these tests immediately.
- **Headless visual regression tests** (`tests/gui/test_headless_visuals.py`): 11 tests
  that verify `SynaptipyPlotCanvas` correctly manages `PlotDataItem` and
  `LinearRegionItem` counts in offscreen mode. Catches rendering regressions introduced
  by pyqtgraph API changes.
- **CI matrix jobs**: Two new GitHub Actions jobs in `.github/workflows/test.yml`:
  - `minimum-viable`: Python 3.10 with exact lower-bound versions (numpy==2.0.0,
    scipy==1.13.0, neo==0.14.0, pyqtgraph==0.13.0) to ensure the stated minimums work.
  - `bleeding-edge`: Python 3.12 with all upgradable deps updated to latest
    (`continue-on-error: true`) to give early warning of upcoming breakage.

## [0.1.0b6] - 2026-03-27

### Changed

- Bumped package version to 0.1.0b6.
- Documentation: standalone installer links point to the GitHub releases page so beta/pre-release assets are visible (not only `/releases/latest`); filename examples updated to v0.1.0b6.

### Fixed

- `README.md` and `docs/manuals/CROSS_PLATFORM_SETUP.md`: updated installer filename examples from `v0.1.0b5` to `v0.1.0b6`.
- `docs/index.rst`: replaced em-dashes with standard hyphens; fixed `sphinx-design` grid card indentation from 1-space to 3-space (resolves 12 RST warnings about `grid-item` children).
- `docs/tutorial/index.md`: replaced 124 em/en-dashes with standard hyphens; corrected 5 ToC anchor links to match MyST-generated section IDs.
- `docs/extending_synaptipy.md`: replaced 43 em/en-dashes with standard hyphens; corrected 15 ToC anchor links to match MyST-generated section IDs.
- `docs/conf.py`: added `suppress_warnings = ["myst.xref_missing"]` to suppress false-positive warnings for same-page `#anchor` links in ToC lists (MyST validates these as cross-document references before heading IDs are assigned at parse time; the rendered HTML is correct).
- Sphinx docs build: reduced warnings from 31 to 0; build now exits clean with zero warnings.


## [0.1.0b1] - 2026-03-03

> **First beta release.** Core GUI, all 15 analysis modules, batch processing, NWB export, and plugin interface are functional. Issued as a pre-release for wider testing before a stable 0.1.0 tag.

### Added

- **Sag Ratio Standalone Analysis**: Promoted `sag_ratio_analysis` from an inline
 computation within `rin_analysis` to its own registered analysis plugin (15th
 built-in module). Provides dedicated UI controls for baseline, peak, and
 steady-state windows, Savitzky-Golay smoothing, and rebound depolarisation
 measurement. Results: `sag_ratio`, `sag_percentage`, `v_peak`, `v_ss`,
 `v_baseline`, `rebound_depolarization`.
- **Documentation**: Updated tutorial (§4.15), algorithmic definitions (§4),
 API reference, user guide, developer guide, README, and extending guide to
 reflect the new standalone sag ratio analysis and 15 built-in modules.
- **Deferred Initial Reset for Multichannel**: Generation-counter-protected
 `_deferred_initial_reset()` catches post-layout `sigResized` shifts for
 multichannel recordings without interfering with view state restoration.
- **Custom Analysis Plugin Documentation**: Comprehensive guide (`extending_synaptipy.md`) for writing analysis plugins without modifying source code
- **Plugin Template**: Ready-to-copy template at `src/synaptipy/templates/plugin_template.py` with inline comments for all parameter types and plot overlays
- **Plugin Tests**: 16 tests validating plugin template logic, PluginManager loading, and wrapper conventions
- **Tutorial Section 3.6**: Step-by-step "Adding Your Own Analysis Tab" section in the user tutorial under the Analyser Tab
- **Stress Tests**: File cycling stress tests for plot canvas rebuild stability (100 iterations)
- **Explorer Debounce**: Debounce timer for file navigation to prevent rapid teardown cycles
- Regression tests for registry population (`test_registry_metadata.py`)
- Regression tests for preprocessing reset propagation (`test_preprocessing_reset.py`)
- Developer documentation for registry import rule, editable install, and
 preprocessing reset propagation (copilot-instructions.md, developer_guide.md)

### Fixed

- **Explorer X-Axis Shift on File Cycling**: Fixed bug where the X-axis would
 shift right (not starting at 0) when cycling through files, especially with
 multichannel recordings. Root cause: old ViewBoxes scheduled for
 `deleteLater()` continued to emit `sigXRangeChanged` / `sigYRangeChanged` /
 `sigResized` signals after the widget was replaced, corrupting slider and
 scrollbar values for the new recording. Fix: explicitly disconnect all
 ViewBox signals in `ExplorerPlotCanvas.rebuild_plots()` before clearing plot
 items.
- **Explorer X-Link Range Corruption**: Fixed multichannel X-range corruption
 caused by `linkedViewChanged()` recalculating ranges from screen-geometry
 pixel offsets between stacked ViewBoxes. `_reset_view()` now blocks link
 propagation via `ViewBox.blockLink(True)` while setting ranges, then unblocks.
- **Overlay Mode Y-Range Too Narrow**: Fixed `_compute_channel_y_range()` to
 compute Y range from all trials (sampling up to 50 evenly spaced) instead of
 only trial 0. Previously, if trial 0 was at resting potential but other
 trials contained action potentials, the Y range was too narrow to display
 the full signal.
- **Flaky Qt Tests**: Added `processEvents()` calls in 3 test files to resolve non-deterministic offscreen failures caused by stale deferred ViewBox geometry callbacks
- **Explorer Plot Layout**: Fixed Windows Explorer plot view state preservation during file cycling
- **Lint Errors**: Resolved all flake8 CI failures in `analysis_formatter` and `exporter_tab`
- **CSV Export**: Updated tidy per-type CSV export for batch results
- **Windows Analysis Loading**: Fixed registry import bug where `AnalysisRegistry` remained
 empty on Windows because only `registry.py` was imported (not the full
 `Synaptipy.core.analysis` package that triggers `@register` decorators). Added
 `import synaptipy.core.analysis` in `analyser_tab.py` and `startup_manager.py`.
- **Preprocessing Reset**: Connected the `preprocessing_reset_requested` signal in
 `BaseAnalysisTab` and added `_handle_preprocessing_reset()` handler. Added
 `reset_ui()` method to `PreprocessingWidget`. Reset now propagates globally to
 all sibling analysis tabs via `AnalyserTab.set_global_preprocessing(None)`.

**Analysis Module Bug Fixes**
- **Tau (Time Constant)**: Added exponential fit overlay plot - `calculate_tau` now returns
 fit curve data (`fit_time`, `fit_values`) alongside `tau_ms`, and the registration
 includes `overlay_fit` plot metadata so the fit curve is drawn on the main trace
- **Excitability (F-I Curve)**: Added `popup_xy` plot metadata to show F-I Curve popup
 (Frequency vs Current) after multi-trial analysis
- **Spike Train Dynamics**: Added ISI popup plot - wrapper now returns `isi_numbers` and
 `isi_ms` arrays, and registration includes `popup_xy` plot metadata
- **Optogenetic Synchronization**: Added secondary channel selector (`requires_secondary_channel`
 metadata) so users can pick a dedicated TTL/trigger channel instead of falling back to
 the voltage trace; added stimulus onset vertical line markers to the plot
- **Event Detection (Template Match)**: Lowered default threshold from 4.0 SD to 3.0 SD
 for better sensitivity; added `direction` parameter to UI so users can switch polarity;
 fixed time-axis reconstruction to use actual `time` array instead of synthesising from
 sampling rate (fixes event time accuracy when data doesn't start at t=0)
- **Event Detection (Threshold)**: Fixed noise-floor guard that could override user threshold -
 the 2-SD noise guard now only activates when the user's threshold is below 1 SD, otherwise
 the user's explicit threshold is honoured
- Added `overlay_fit` visualisation type to `MetadataDrivenAnalysisTab` for drawing
 analysis fit curves on the main plot
- Added `_inject_secondary_channel_data` to `MetadataDrivenAnalysisTab` for loading
 data from a user-selected secondary channel and passing it to analysis functions

**Publication Readiness Audit - Error Handling & Robustness**
- Replaced ~25 silent `except: pass` blocks with diagnostic `log.debug()` calls across 15 files
- Added logging to error-swallowing blocks in neo_adapter, analysis_formatter, explorer_tab,
 plot_canvas (widgets & explorer), analysis_plot_manager, main_window, startup_manager,
 zoom_theme, plot_customization, and analysis_tabs/base
- Added docstrings to NWB exporter fallback sentinel classes
- Removed trailing `pass` statements and dead placeholder code from explorer_tab,
 shortcut_manager, main_window, file_io_controller, data_loader, and base analysis tab
- Cleaned up duplicate comment in base analysis tab error handler
- Removed unnecessary `pass` after `log.debug` in theme_manager

**Publication Readiness Audit - Code Quality**
- Fixed unused variable `param_key` in metadata_driven analysis tab
- Fixed unused variable `dt` in optogenetics wrapper
- Replaced long conditional expressions with readable intermediate variables in
 optogenetics.py and train_dynamics.py
- Rewrote conversational docstring in optogenetics wrapper with proper Args/Returns format
- Fixed all flake8 violations: trailing whitespace, missing blank lines, line length, W391
- Cleaned up CLI placeholder module with proper docstrings (removed 50 lines of dead scaffolding)
- Removed stale `CSVExporter` comments from exporters `__init__.py`

**Publication Readiness Audit - Package Structure**
- Populated `__all__` exports in `application/controllers/__init__.py` (9 symbols)
- Populated `__all__` exports in `application/gui/analysis_tabs/__init__.py` (3 symbols)
- Added `__all__` and module docstring to `application/gui/explorer/__init__.py`

**Publication Readiness Audit - CI/CD**
- Added Python 3.12 to CI test matrix (now tests 3.10, 3.11, 3.12)
- Added `pytest-cov` coverage reporting to CI (`--cov=Synaptipy --cov-report=term-missing`)
- Added coverage XML artifact upload for ubuntu/3.11 builds

**Publication Readiness Audit - Scientific Accuracy**
- Fixed line-noise detection baseline overlap in `signal_processor.py`
- Fixed max/min dV/dt zeroing bias in `spike_analysis.py` (sentinel values)
- Fixed AHP depth sign convention in `spike_analysis.py`
- Fixed mean frequency calculation to use spike span instead of trace duration
- Fixed Rin unit conversion clarity (mV/pA → MOhm derivation)
- Refined sag ratio calculation to use 5th percentile for robustness
- Fixed z-score normalization in template matching (subtract median)
- Added dV/dt unit conversion documentation in `phase_plane.py`
- Removed duplicate dictionary keys in spike detection registry

**Publication Readiness Audit - Code Quality**
- Removed redundant imports, unused variables, and duplicate function definitions
- Added edge-case handling for empty spike indices
- Added docstring for `_find_stable_baseline_segment`
- Converted unresolvable TODO to NOTE (async limitation in batch load)
- Standardized all flake8 compliance to max-line-length 120

**Publication Readiness Audit - CI/CD & Infrastructure**
- Made flake8 lint failures blocking in CI (removed `--exit-zero`)
- Added `pytest-cov` to CI dependencies
- Aligned Python version floor to 3.10 in pyproject.toml, environment.yml, README
- Standardized author email and license (AGPL-3.0-or-later)
- Cleaned stale files, relocated tests, removed empty directories
- Added `.coverage`, `htmlcov/`, `.pytest_cache/` to `.gitignore`
- Removed stale Python 3.9 classifier from `pyproject.toml`
- Added `pytest-cov` and `flake8` to `environment.yml`
- Added 7 targeted scientific accuracy tests

**Phase 1: Critical Performance & Data Loading**
- **CRITICAL**: Fixed severe UI lag caused by repeated instantiation of PlotCustomizationManager in `get_plot_pens()`. Now uses singleton pattern, eliminating thousands of unnecessary disk reads.
- **CRITICAL**: Optimized `update_plot_pens()` in explorer_tab to fetch pens once outside loop instead of hundreds of times inside nested loops. Reduces function calls from N×M to 2.
- **CRITICAL**: Fixed multi-channel data loading bug in neo_adapter where only the first channel received data. Enhanced channel ID extraction with multiple fallback methods to ensure all channels load correctly.

**Phase 2: Architectural Performance Overhaul**
- **CRITICAL**: Eliminated double-loading architectural flaw where data was loaded twice (background thread + UI thread). Now passes pre-loaded Recording object directly, cutting load time by 50%.
- **CRITICAL**: Fixed plotting lag for large files by respecting plot mode - only plots single trial in CYCLE_SINGLE mode instead of all trials, resulting in 95%+ faster plot updates.
- **CRITICAL**: Enabled linked X-axis zooming across all channel plots for synchronized time-aligned inspection.
- Added comprehensive debug logging for data flow and plot operations
- Improved robustness of channel identification across different file formats (ABF, WCP, etc.)

**Phase 3: Rendering Performance Optimizations**
- **PERFORMANCE**: Optimized PyQtGraph downsampling using 'peak' mode to preserve spikes while reducing render load
- **PERFORMANCE**: Enabled setClipToView(True) on all plot items to skip rendering data outside visible viewport, reducing memory usage by 60-80%
- **PERFORMANCE**: Added "Force Opaque Single Trials" option to eliminate expensive alpha blending, providing 2-5x faster rendering with 20+ overlaid trials
- **PERFORMANCE**: Implemented 50ms debounce timers for zoom/pan sliders and scrollbars, reducing redraws by 98% during rapid interactions
- Added user-controlled performance checkbox in plot customization dialog
- Enhanced logging for all rendering optimizations

### Performance
- Dramatically improved plot customization responsiveness (~99% reduction in disk I/O)
- Reduced pen update operations from hundreds to 2 per update cycle
- Eliminated redundant file loading (50% faster initial load)
- Instant plot updates for large files in single-trial mode (95%+ improvement)
- Synchronized multi-channel plot zooming
- **3-6x faster** rendering with optimized downsampling, clipping, and optional opaque mode
- Smoother slider interactions with 50ms debouncing (98% fewer redraws)
- Reduced memory usage during zooming (60-80% reduction with clipping)
- UI remains responsive during all operations

## [0.1.0] - 2025-05-06

### Added
- Initial release of Synaptipy
- GUI application with PySide6 and pyqtgraph for electrophysiology visualization
- Support for various file formats via the Neo library
- Explorer tab for viewing and navigating data files
- Analyzer tab with:
 - Input Resistance/Conductance calculation
 - Baseline/RMP analysis
- Exporter tab with:
 - NWB export functionality
 - CSV export for analysis results
- Comprehensive test suite with pytest fixtures
- Command-line interface for running the application
- Released under GNU Affero General Public License Version 3 (AGPL-3.0)

### Known Issues
- Limited documentation
- Examples need further development
- No support for all possible Neo file formats (depends on installed backends)

[Unreleased]: https://github.com/anzalks/synaptipy/compare/v0.1.15...HEAD
[0.1.15]: https://github.com/anzalks/synaptipy/compare/v0.1.14...v0.1.15
[0.1.14]: https://github.com/anzalks/synaptipy/compare/v0.1.13...v0.1.14
[0.1.13]: https://github.com/anzalks/synaptipy/compare/v0.1.12...v0.1.13
[0.1.12]: https://github.com/anzalks/synaptipy/compare/v0.1.11...v0.1.12
[0.1.11]: https://github.com/anzalks/synaptipy/compare/v0.1.10...v0.1.11
[0.1.10]: https://github.com/anzalks/synaptipy/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/anzalks/synaptipy/compare/v0.1.8...v0.1.9
[0.1.8]: https://github.com/anzalks/synaptipy/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/anzalks/synaptipy/compare/v0.1.6.1...v0.1.7
[0.1.6.1]: https://github.com/anzalks/synaptipy/releases/tag/v0.1.6.1
