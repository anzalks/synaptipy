# Synaptipy

<!-- BADGES_START -->
[![CI](https://github.com/anzalks/synaptipy/actions/workflows/test.yml/badge.svg)](https://github.com/anzalks/synaptipy/actions/workflows/test.yml)
[![codecov](https://codecov.io/gh/anzalks/synaptipy/branch/main/graph/badge.svg)](https://app.codecov.io/gh/anzalks/synaptipy)
[![PyPI](https://img.shields.io/pypi/v/synaptipy?color=blue&label=PyPI)](https://pypi.org/project/synaptipy/)
[![PyPI Downloads](https://img.shields.io/pepy/dt/synaptipy?label=pypi%20downloads&color=blue)](https://pepy.tech/projects/synaptipy)
[![App Downloads](https://img.shields.io/github/downloads/anzalks/synaptipy/total?label=app%20downloads&color=orange)](https://github.com/anzalks/synaptipy/releases)
[![Release](https://flat.badgen.net/github/tag/anzalks/synaptipy?color=orange&label=release)](https://github.com/anzalks/synaptipy/releases/latest)
[![Python](https://img.shields.io/badge/python-3.11--3.13-blue?logo=python&logoColor=white)](https://www.python.org/)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](https://github.com/anzalks/synaptipy/blob/main/LICENSE)
[![Documentation Status](https://app.readthedocs.org/projects/synaptipy/badge/?version=latest)](https://synaptipy.readthedocs.io/en/latest/)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)](https://github.com/anzalks/synaptipy)
<!-- BADGES_END -->

## Abstract

Synaptipy is a cross-platform application for the visualization and analysis of electrophysiological recordings. The software implements a modular architecture supporting interactive single-recording analysis, batch processing, and integration of user-written analysis routines via a plugin interface. The primary experimental focus is whole-cell patch-clamp and intracellular recordings; file I/O is handled via the [Neo](https://neo.readthedocs.io) library, enabling import of any supported electrophysiology format including extracellular, sharp-electrode, and multi-channel data.

Full documentation: [synaptipy.readthedocs.io](https://synaptipy.readthedocs.io/en/latest/)

---

## Installation

**Note: PySide6 is pinned to version 6.11.3 across all platforms for cross-platform Qt6 and Python 3.13 stability.**

### Default Install (PyPI)

The recommended approach for most users is to install Synaptipy directly via pip into a standard Python 3.13 environment.

```bash
pip install synaptipy
# Optional: include pyabf fallback reader alongside Neo
pip install "synaptipy[formats]"
# Optional: local MCP server for headless analysis, exports, and plugin drafting
pip install "synaptipy[mcp]"
```

### Standalone Application

Pre-compiled binaries for Windows, macOS, and Linux (bundling all format readers, offline documentation, example plugins, `synaptipy-batch`, and `synaptipy-mcp`) are published at the [Latest Stable Release](https://github.com/anzalks/synaptipy/releases/latest) (historical versions are listed on the [Releases page](https://github.com/anzalks/synaptipy/releases)). Download the asset matching your operating system and CPU architecture:

- **Windows (x64):** `Synaptipy_Setup_<version>.exe` - run the setup wizard
- **macOS (Apple Silicon `arm64`):** `Synaptipy_<version>_macOS_arm64.dmg` - open the disk image and drag `Synaptipy.app` to `Applications` (if Gatekeeper blocks the unsigned/ad-hoc signed bundle on first launch, run `xattr -cr /Applications/Synaptipy.app` or allow it under **System Settings > Privacy & Security**)
- **macOS (Intel `x86_64`):** `Synaptipy_<version>_macOS_x86_64.dmg` - open the disk image and drag `Synaptipy.app` to `Applications` (run `xattr -cr /Applications/Synaptipy.app` if prompted by Gatekeeper)
- **Linux (x86_64):** `Synaptipy-<version>-x86_64.AppImage` - mark as executable (`chmod +x`) and run (on Ubuntu 24.04+ or distros without FUSE 2, install `libfuse2t64`/`libfuse2` or pass `--appimage-extract-and-run`)

### Advanced: From Source

For developers and users who want to modify the application, you can install directly from the source repository using Conda/Miniconda:

```bash
git clone https://github.com/anzalks/synaptipy.git
cd synaptipy
conda env create -f environment.yml
conda activate synaptipy
pip install -e ".[dev]"
synaptipy  # launch the application
```

For detailed installation instructions, a side-by-side comparison of standalone installers versus `pip` / Conda packages, update procedures, and bug-reporting logs, see the [full documentation](https://synaptipy.readthedocs.io/en/latest/user_guide.html#installation).

---

## Usage

### Graphical interface

To launch the graphical user interface:

```bash
synaptipy  # launch the application

# or equivalently:
python -m synaptipy
```

![Synaptipy Interactive Workflow Demonstration](https://raw.githubusercontent.com/anzalks/synaptipy/main/docs/tutorial/workflow_demo.gif)

Load a recording by dragging a file into the **Explorer** tab, then navigate to the **Analyser** tab to select a channel and run an analysis. Results are displayed in a table and can be exported to CSV.

### Programmatic (headless) use

The batch engine operates independently of the graphical interface:

```python
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from pathlib import Path

engine = BatchAnalysisEngine()
pipeline = [
    {
        "analysis": "spike_detection",
        "scope": "all_trials",
        "params": {"threshold": -20.0, "refractory_period": 0.002},
    }
]
results = engine.run_batch([Path("recording.abf")], pipeline)
print(results)
```

The same batch engine is available from the command line for reproducible
methods workflows:

```bash
synaptipy-batch run \
  --pipeline pipeline.json \
  --output results.csv \
  --format wide \
  recording.abf

# Export raw or trial-averaged waveforms to CSV, TSV, MAT, or NPZ:
synaptipy-batch export-traces recording.abf --output waveforms.npz --format npz
```

The CLI writes pure RFC 4180 CSV (or `--format tidy`, `prism`, `xlsx`, `json`) plus a companion `<stem>_provenance.json` file recording the software version, input files, and pipeline configuration.

### Local MCP server (Claude Code, Codex, Gemini CLI, desktop assistants)

`synaptipy-mcp` exposes a Qt-free local Model Context Protocol (`stdio`) server built on `HeadlessWorkspace` and the shared execution kernel. It comes pre-bundled in standalone desktop installers (`.exe`, `.dmg`, `.AppImage`) and is installed on `PATH` via `pip install "synaptipy[mcp]"`.

In default `--mode full`, connected local assistants can inspect recordings, assess sweep quality, assign stimulus protocols, configure signal conditioning, execute single-recording or multi-core batch analyses, render trace and summary PNG figures, export tables (`wide`, `tidy`, `prism`, `xlsx`, `json`), waveforms (`CSV`, `TSV`, `MAT`, `NPZ`), and DANDI-validated NWB 2.x archives, draft Methods text, and author sandbox-validated custom plugins. Use `--allowed-dir` to restrict reads and exports to specific directories, or `--mode drafts` to expose only the three offline synthetic-trace plugin-drafting tools:

```bash
# Claude Code:
claude mcp add synaptipy -- /path/to/synaptipy-mcp --allowed-dir /path/to/recordings

# OpenAI Codex CLI (~/.codex/config.toml):
# [mcp_servers.synaptipy]
# command = "/path/to/synaptipy-mcp"
# args = ["--allowed-dir", "/path/to/recordings"]
# tool_timeout_sec = 60
```

---

## Analysis Capabilities

Synaptipy provides 21 built-in analysis routines covering passive membrane properties, action potential characterisation, firing dynamics, synaptic event detection, evoked responses, and voltage-clamp ion-channel biophysics and pharmacology - organised into six core module tabs alongside 8 registered signal-preprocessing stages for batch and CLI parity. Each routine is available interactively in the graphical interface and as a composable unit in the batch processing pipeline.

### Tab 1: Intrinsic Properties

- **Baseline (RMP)** - mean membrane potential measured over a user-defined quiescent window; reports mean, standard deviation, and an estimate of linear drift
- **Input Resistance** - delta-V / delta-I from a voltage response to a hyperpolarising current step; returns mean, peak, and steady-state Rin separately to distinguish Ih-sag contributions
- **Tau (Time Constant)** - single-exponential or bi-exponential fit to the voltage decay after a current step; fit quality is gated by R² >= 0.80 and NaN is returned with an explicit flag when the gate is not met
- **Sag Ratio (Ih)** - peak-to-steady-state voltage ratio during a hyperpolarising step; includes rebound depolarisation measured after stimulus offset
- **I-V Curve** - current-voltage relationship across a multi-trial step protocol; fits an aggregate Rin from a linear regression and computes a dynamic rectification index
- **Capacitance** - membrane capacitance derived from Tau / Rin in current-clamp, or from capacitive-transient integration and mono-exponential fit in voltage-clamp

### Tab 2: Spike Analysis

- **Spike Detection** - threshold-crossing action-potential detection with refractory-period filtering; extracts per-spike amplitude, half-width, rise time, decay time, threshold voltage, after-hyperpolarisation (AHP), and afterdepolarisation amplitude (adp_amplitude; NaN when absent)
- **Phase Plane** - dV/dt vs. voltage trajectory for action-potential initiation dynamics; threshold voltage is detected via a kink-slope criterion; reports mean threshold voltage and maximum dV/dt

### Tab 3: Excitability

- **Excitability (F-I Curve)** - multi-trial rheobase, F-I slope, maximum firing frequency, and spike-frequency adaptation ratio; generates a popup F-I scatter plot
- **Burst Analysis** - max-ISI burst detection; reports burst count, mean spikes per burst, mean burst duration, and intra-burst frequency
- **Spike Train Dynamics** - inter-spike interval statistics including mean ISI, coefficient of variation (CV), local variation (LV), and CV2; generates a popup ISI plot

### Tab 4: Synaptic Events

- **Event (Amplitude)** - adaptive prominence detection with slow-floor burst preservation and quiescent minimum-variance noise estimation; extracts per-event 10-90% rise time, tau rise, 90-10% decay time, tau decay, FWHM, fitted amplitude, and fitted-curve AUC/charge, with interactive marker curation, optional TTL or manual frequency-train timing, 3 baseline modes (`Individual (Pre-Event)`, `Extrapolated Decay`, `Per-Trial (Recording Start)`), `AnalysePPR` Symlet-4 wavelet + Tukey bisquare bi-exponential stimulus-artifact template subtraction, and independent spike/event separation (`Ignore Spikes` with `Spike Tail Subtracted (Fit to Baseline)`, `Sharp Vertical Cut`, or subthreshold-only filtering)
- **Event (Template)** - causal peak-aligned matched-filter cross-correlation using mono- or bi-exponential kernels across configurable decay multipliers (`1x, 2x, 3x`) to tolerate dendritic cable filtering; shares full per-event kinetics, fitted-curve AUC integration, optional stimulus timing, 3 baseline modes, `AnalysePPR` stimulus-artifact subtraction, and independent spike/event separation

### Tab 5: Evoked Responses

- **Evoked** - correlates TTL-detected or manually configured (`First Stim Onset`, `Stim Frequency (Hz)`, `Number of Pulses`) stimulus pulses with spikes or multi-event postsynaptic responses across `Spikes`, `Window Peak`, `Events (Threshold)`, and `Events (Template)` modes; supports 3 baseline modes (`Extrapolated Decay`, `Per-Trial (Recording Start)`, `Individual (Pre-Pulse)`), negative-capable pre-stimulus baseline windows, fitted-curve AUC extension to baseline, `AnalysePPR` stimulus-artifact subtraction, and independent spike/event separation (`Ignore Spikes` with `Spike Tail Subtracted (Fit to Baseline)` or `Sharp Vertical Cut`)
- **Paired-Pulse Ratio** - N-pulse stimulus-evoked PPR (`Window Peak`, `Events (Threshold)`, or `Events (Template)`) with iterative cumulative residual decay subtraction (Thanawala & Regehr, 2013), 3 baseline modes, `AnalysePPR` Symlet-4 wavelet + Tukey bisquare bi-exponential stimulus-artifact subtraction (with per-sweep least-squares access-resistance rescaling and optional Pass-2 pre-onset residual refinement), independent spike/event separation, and full per-event kinetics and fitted AUC. This is the GUI-accessible PPR analysis (Tab 5); there is no standalone PPR in Tab 4 (Synaptic Events).
- **Stimulus Train** - measures multi-event and primary per-pulse response amplitudes across a multi-pulse stimulus train (`Window Peak`, `Events (Threshold)`, or `Events (Template)`), normalises each pulse to R1, computes `steady_state_ratio`, classifies short-term plasticity (`facilitation`, `depression`, `biphasic`, or `none`), and supports 3 baseline modes, fitted-curve AUC integration, `AnalysePPR` stimulus-artifact subtraction, and independent spike/event separation

### Tab 6: Ion Channels

- **Activation (I-V & G-V)** - multi-sweep voltage-clamp peak or steady-state current-voltage and chord conductance-voltage extraction with automatic command-voltage resolution (recorded voltage channel, embedded DAC epochs, or manual step schedule), LJP and residual series-resistance voltage-drop correction, capacitance normalisation (`pA/pF`, `nS/pF`), subthreshold linear or P/N leak subtraction, single/double Boltzmann and Boltzmann-GHK (`Ca2+` / rectifying permeability) fits, and optional per-step activation/inactivation time-constant (`mono_decay`, `bi_decay`, `hh_mph`) profiles
- **Inactivation (h_inf & Window)** - two-pulse conditioning steady-state availability ($I / I_{\max}$) fitting with optional non-inactivating pedestal ($C$) and double-Boltzmann components, paired with automatic or manual activation $m_{\infty}(V)$ overlay to compute tonic window-current peak voltage and integrated overlap area
- **Dynamic Kinetics** - voltage-clamp tail-current analysis (constant-tail instantaneous G-V or variable-tail deactivation $\tau_{\text{deact}}(V)$), two-pulse recovery from inactivation ($I_2 / I_1$ vs. $\Delta t$ with automatic inter-pulse command tracking and mono- or bi-exponential fits), and repetitive-pulse use-dependent block ($I_n / I_1$ accumulation profiles)
- **Voltage Ramp (Continuous I-V & G-V)** - sample-wise continuous ramp current-voltage and chord conductance-voltage extraction with subthreshold linear leak subtraction, reversal-potential interpolation, inward/outward peak detection, and Boltzmann G-V fitting
- **Unitary & Pharmacology** - sweep-diary time-course tracking (`I(t)` across drug wash-in/wash-out with 4-parameter Hill $\text{IC}_{50}$ / $\text{EC}_{50}$ dose-response fitting), non-stationary fluctuation analysis ($\sigma^2(I) = i I - I^2/N + \sigma_0^2$ estimating unitary current $i$, channel count $N$, and $P_{o,\max}$), and single-channel patch analysis (all-points Gaussian mixture histogram, Colquhoun-Sigworth 50% threshold crossing idealization with filter dead-time rejection, and Sigworth-Sine log-binned dwell-time $\tau_{\text{open}}$ / $\tau_{\text{closed}}$ estimation)

---

## Visualization

Trace rendering is implemented via PyQtGraph's CPU-vectorized native raster engine by default for cross-platform stability; optional hardware-accelerated OpenGL rendering can be enabled under **Edit > Preferences > Performance**. The interface comprises a tree-based multi-file explorer with synchronized trial navigation and per-channel amplitude scaling. View-range management, zooming, and panning are performed explicitly via mouse interactions. Popup plots are generated for I-V and G-V curves, steady-state inactivation and window-current overlays, kinetic time-constant and recovery profiles, non-stationary variance-mean parabolas, single-channel histograms, F-I curves, phase planes, and inter-spike interval distributions.

### Cross-file trial averaging

The Explorer tab constructs grand averages across multiple files and trials. In **Cycle Single Trial** mode, the user marks individual trials via **Mark Current Trial** and moves them into the session set via **Add Marked Trials to Set**, viewing the grand average with **Plot Selected Avg**. When selected recordings differ in duration, time-aligned averaging truncates by default to the full-contributor overlap window so a trial ending early cannot introduce a dropout step artifact (`extend_ragged_tail=True` optionally extends trailing tails with C0 baseline continuity at each contributor boundary). Multi-sweep protocols (I-V, F-I, and voltage-clamp gating curves) collapse technical repeats per command step within each file first so every cell contributes equal weight before step-aligned cross-file pooling, and digital TTL channels aggregate in the event domain via median onset and offset timestamps.

---

## Batch Processing

The batch processing engine implements a composable pipeline architecture in which registered analysis routines and preprocessors (including paired control/blocker `reference_subtraction`) are chained sequentially. Analysis operations execute in a background worker thread and stream completed rows live into the Batch dialog table as each file or sweep finishes. Recording metadata (sampling rate, gain, acquisition datetime) are extracted automatically. Tabular results export across five unified layouts from the Exporter tab, Batch dialog, Session Summary dialog, `synaptipy-batch --format`, HeadlessWorkspace, and MCP: pure RFC 4180 wide CSV (with companion `<stem>_provenance.json`, `<stem>_events.csv`, `<stem>_curves.csv`, `<stem>_spikes.csv`, and `<stem>_cleaned_trace.csv`), tidy long CSV, GraphPad Prism grouped columns (averaging per source recording by default to prevent sweep-level pseudoreplication), single-file multi-sheet Excel `.xlsx` (`Summary`, `Tidy`, `Events`, `Spikes`, `Curves`, `Provenance`), and clean JSON. Raw, preprocessed, and trial-averaged waveforms export to round-trippable `CSV`/`TSV`, compressed MATLAB `.mat`, and NumPy `.npz`, and figures export to `PNG`, lossless `TIFF`, quality-95 `JPG`, peak-preserving 10,000-vertex pure-vector `SVG`, and 300-DPI TrueType `PDF` (`pdf.fonttype = 42`). NWB 2.x export includes icephys sweep tables, a three-step stimulus reconstruction fallback, and `/processing/analysis` `DynamicTable` containers storing scalar metrics, per-event synaptic kinetic arrays, derived gating curve and single-channel dwell-time vectors, and separated `{channel}_{analysis}_spikes` tables for FAIR-compliant data archival.

---

## Plugin Interface

The software architecture comprises a central `AnalysisRegistry` that maps named analysis functions to the graphical interface and batch engine via a decorator pattern. Python scripts placed in `~/.synaptipy/plugins/` that use the `@AnalysisRegistry.register` decorator are discovered at startup and integrated into both the interactive analyser and batch pipeline without modification to the core package.

A documented template at `src/synaptipy/templates/plugin_template.py` defines the required function signature and return schema.

```python
@AnalysisRegistry.register(
    name="my_analysis",
    label="My Analysis",
    ui_params=[{"name": "threshold", "type": "float", "default": -20.0}],
    plots=[{"type": "hlines", "data": ["threshold_mv"], "color": "b", "styles": ["dash"]}],
)
def my_analysis_wrapper(data, time, sampling_rate, **kwargs):
    ...
    return {"threshold_mv": float(kwargs.get("threshold", -20.0))}
```

Wrappers return a flat dictionary of scalar metrics (automatically normalised into the versioned `AnalysisResult` schema by `AnalysisRegistry.execute`). Keys prefixed with `_` pass arrays to plot overlays without appearing in the results table. The full specification is in `docs/extending_synaptipy.md`.

Plugin discovery always includes `~/.synaptipy/plugins/` (user additions). Example plugins can be downloaded on demand from **Help > Download Example Plugins...**; source checkouts and desktop bundles also include them for development and demonstration use. A user copy with an identical filename takes precedence. Toggling **Enable Custom Plugins** in **Edit > Preferences** reloads all plugins and regenerates the Analyser tab UI within the running process. If one or more optional plugins cannot load, Synaptipy continues normally and shows one concise report after startup.

---

## NWB Export and FAIR Compliance

Synaptipy exports raw traces and analysis results to [Neurodata Without Borders (NWB) 2.x](https://www.nwb.org):

- Role-aware channel routing: intracellular traces pre-scaled to SI base units (`volts` / `amperes`, `conversion=1.0`) as `CurrentClampSeries` / `VoltageClampSeries` with hardware clamp-compensation telemetry, digital TTL triggers routed to `/stimulus/presentation` `TimeSeries`, 1-D optical ROI traces exported via `pynwb.ophys` (`ImagingPlane` -> `PlaneSegmentation` -> `DfOverF` or `Fluorescence` -> `RoiResponseSeries`), and auxiliary/field channels stored as `/acquisition` `TimeSeries`
- Monotonic non-overlapping multi-sweep session timelines, protocol-segmented `SequentialRecordingsTable` rows (`IntracellularRecordingsTable` -> `SimultaneousRecordingsTable` -> `SequentialRecordingsTable` -> `RepetitionsTable` -> `ExperimentalConditionsTable`), and table-driven NWB 2.x import supporting third-party DANDI datasets, `<file.nwb>::<protocol>` splitting, metadata round-trip, and linear resampling of `> 2%`-jittered `timestamps`
- Stimulus waveform reconstruction from digitized command channels, ABF step and linear ramp (`nEpochType == 2`) epoch metadata, or `ProtocolMap` step/ramp/pulse synthesis (`stimulus=None` with a warning when absent)
- Top-level `nwbfile.units` spike tables with `obs_intervals`, scalar metrics (`scalar_metrics`), and discrete event (`trial_index`, `time_s`, `session_time_s`, `tau_weighted_ms`), gating curve, variance-mean, and single-channel dwell-time `DynamicTable` containers inside `/processing/analysis`, plus preprocessing provenance in `/processing/preprocessing`
- Tiered and opt-in Strict DANDI validation (`strict_dandi=True`) covering binomial/`NCBITaxon` species normalization (omitting invalid `"unknown species"`), ISO 8601 `age` or `date_of_birth`, BIDS-safe `subject_id`/`session_id`, `"Last, First"` experimenter lists, and typed `NWBFile` provenance (`was_generated_by`, `protocol`, `pharmacology`, `slices`) alongside session `notes`

---

## Supported File Formats

File I/O is handled through the [Neo](https://neo.readthedocs.io) library:

| Format | Extension(s) | Acquisition System |
|---|---|---|
| Axon Binary Format | `.abf` | Axon / Molecular Devices |
| WinWCP | `.wcp` | Strathclyde Electrophysiology Software |
| CED / Spike2 | `.smr`, `.smrx` | Cambridge Electronic Design |
| Igor Pro | `.ibw`, `.pxp` | WaveMetrics |
| Intan | `.rhd`, `.rhs` | Intan Technologies |
| Neurodata Without Borders | `.nwb` | NWB standard |
| BrainVision | `.vhdr` | Brain Products |
| European Data Format | `.edf` | EDF/EDF+ |
| Plexon | `.plx`, `.pl2` | Plexon |
| Open Ephys | `.continuous`, `.oebin` | Open Ephys |
| Tucker Davis Technologies | `.tev`, `.tbk` | TDT |
| Neuralynx | `.ncs`, `.nse`, `.nev` | Neuralynx |
| NeuroExplorer | `.nex` | NeuroExplorer |
| MATLAB | `.mat` | - |
| ASCII / CSV | `.txt`, `.csv`, `.tsv` | - |

Additional formats supported by Neo can be made available by adding the corresponding entry to the `IODict` in the infrastructure layer.

---

## Technical Architecture

Synaptipy follows a separation-of-concerns design with three layers:

- **Core layer** - pure Python analysis logic, fully decoupled from the graphical interface and independently testable
- **Application layer** - PySide6 (Qt6) user interface and plugin manager
- **Infrastructure layer** - file I/O via Neo and PyNWB; NWB export

| Component | Technology | Version |
|---|---|---|
| Language | Python | 3.13 recommended (`>=3.11,<3.14`) |
| GUI Framework | PySide6 | 6.11.3 (pinned) |
| Plotting Engine | PyQtGraph | 0.14.0+ |
| Electrophysiology I/O | Neo | 0.14.0+ |
| NWB Export | PyNWB | 3.1.0+ |
| Numerical Computation | SciPy / NumPy | 1.14.1+ / 2.1.0+ |

PySide6 is pinned to 6.11.3 on all platforms for Python 3.13 compatibility, incorporating upstream fixes for QTBUG-130070, PYSIDE-3115, and PYSIDE-3469 alongside fresh `GraphicsLayoutWidget` replacement in `SynaptipyPlotCanvas`.

---

## Documentation

- [Full documentation](https://synaptipy.readthedocs.io/en/latest/)
- [API reference](https://synaptipy.readthedocs.io/en/latest/api_reference.html)
- [Developer guide](https://synaptipy.readthedocs.io/en/latest/developer_guide.html)
- [Extending Synaptipy (plugin & MCP guide)](https://synaptipy.readthedocs.io/en/latest/extending_synaptipy.html)

---

## Contributing

Contributions are welcome. The preferred contribution pathway for new analysis routines is the plugin interface, which requires no modification to the core package. For changes to the core, infrastructure, or application layers, refer to [CONTRIBUTING.md](https://github.com/anzalks/synaptipy/blob/main/CONTRIBUTING.md) and the [developer guide](https://synaptipy.readthedocs.io/en/latest/developer_guide.html) for project conventions, coding standards, and the contribution workflow.


---

## Dependencies and Citations

Synaptipy builds on the following open-source libraries. When using Synaptipy in published research, please consider citing the relevant upstream packages alongside the Synaptipy repository.

| Library | Role | Citation |
|---|---|---|
| [Neo](https://neo.readthedocs.io) | Electrophysiology file I/O | Garcia S et al. (2014). *Front. Neuroinformatics* 8:10. [doi:10.3389/fninf.2014.00010](https://doi.org/10.3389/fninf.2014.00010) |
| [PyNWB](https://pynwb.readthedocs.io) | NWB data export | Rubel O et al. (2022). *eLife* 11:e78362. [doi:10.7554/eLife.78362](https://doi.org/10.7554/eLife.78362) |
| [SpikeInterface](https://spikeinterface.readthedocs.io) | Spike sorting integration (Plugin) | Buccino AP et al. (2020). *eLife* 9:e61834. [doi:10.7554/eLife.61834](https://doi.org/10.7554/eLife.61834) |
| [miniML](https://github.com/delvendahl/miniML) | Deep learning event detection (Plugin) | O'Neill PS et al. (2025). *eLife* 13:RP98485. [doi:10.7554/eLife.98485](https://doi.org/10.7554/eLife.98485) |
| [PySide6](https://doc.qt.io/qtforpython/) | Qt6 GUI framework | Qt for Python, The Qt Company. https://doc.qt.io/qtforpython/ |
| [PyQtGraph](https://www.pyqtgraph.org) | Signal rendering | Campagnola L et al. PyQtGraph. https://www.pyqtgraph.org |
| [SciPy](https://scipy.org) | Signal processing and curve fitting | Virtanen P et al. (2020). *Nature Methods* 17:261-272. [doi:10.1038/s41592-019-0686-2](https://doi.org/10.1038/s41592-019-0686-2) |
| [NumPy](https://numpy.org) | Array computation | Harris CR et al. (2020). *Nature* 585:357-362. [doi:10.1038/s41586-020-2649-2](https://doi.org/10.1038/s41586-020-2649-2) |
| [pandas](https://pandas.pydata.org) | Tabular result export | McKinney W (2010). *Proc. SciPy 2010*, 56-61. [doi:10.25080/Majora-92bf1922-00a](https://doi.org/10.25080/Majora-92bf1922-00a) |

### Scientific Method References

The analyses implemented in Synaptipy are grounded in peer-reviewed literature. Key references
are listed below; see the [full references page](https://synaptipy.readthedocs.io/en/latest/references.html)
in the documentation for a complete annotated bibliography.

**Action potential detection, phase plane, and kinetics:**
- Bean BP (2007). The action potential in mammalian central neurons. *Nat Rev Neurosci* 8:451-465. [doi:10.1038/nrn2148](https://doi.org/10.1038/nrn2148) - dV/dt threshold default (20 V/s)
- Hodgkin AL & Huxley AF (1952). *J Physiol* 117:500-544. [doi:10.1113/jphysiol.1952.sp004764](https://doi.org/10.1113/jphysiol.1952.sp004764) - foundational AP model
- Jenerick H (1963). *Biophys J* 3:363-377. [doi:10.1016/S0006-3495(63)86827-7](https://doi.org/10.1016/S0006-3495(63)86827-7) - phase-plane trajectory and loop area
- Gouwens NW et al. (2019). *Nat Neurosci* 22:1182-1195. [doi:10.1038/s41593-019-0417-0](https://doi.org/10.1038/s41593-019-0417-0) - standardised AP & subthreshold feature extraction
- Sekerli M et al. (2004). *IEEE Trans Biomed Eng* 51:1665-1672. [doi:10.1109/TBME.2004.827827](https://doi.org/10.1109/TBME.2004.827827) - threshold curvature methodology comparison
- Naundorf B et al. (2006). *Nature* 440:1060-1063. [doi:10.1038/nature04610](https://doi.org/10.1038/nature04610) - artifact ceiling (300 V/s)

**Passive membrane properties and capacitance:**
- Hamill OP et al. (1981). *Pflugers Arch* 391:85-100. [doi:10.1007/BF00656997](https://doi.org/10.1007/BF00656997) - whole-cell patch-clamp; series resistance and capacitance
- Rall W (1969). *Biophys J* 9:1483-1508. [doi:10.1016/S0006-3495(69)86467-2](https://doi.org/10.1016/S0006-3495(69)86467-2) - passive membrane time constants
- Lindau M & Neher E (1988). *Pflugers Arch* 411:137-146. [doi:10.1007/BF00582306](https://doi.org/10.1007/BF00582306) - whole-cell capacitance circuit analysis
- Golowasch J et al. (2009). *J Neurophysiol* 102:2161-2175. [doi:10.1152/jn.00160.2009](https://doi.org/10.1152/jn.00160.2009) - nonisopotential neuronal capacitance estimation
- Taylor AL (2012). *J Comput Neurosci* 32:167-175. [doi:10.1007/s10827-011-0346-8](https://doi.org/10.1007/s10827-011-0346-8) - voltage-clamp step capacitance estimators
- Robinson RB & Siegelbaum SA (2003). *Annu Rev Physiol* 65:453-480. [doi:10.1146/annurev.physiol.65.092101.142734](https://doi.org/10.1146/annurev.physiol.65.092101.142734) - HCN / Ih current; peak vs. steady-state Rin

**After-hyperpolarisation and after-depolarisation:**
- Storm JF (1987). *J Physiol* 385:733-759. [doi:10.1113/jphysiol.1987.sp016517](https://doi.org/10.1113/jphysiol.1987.sp016517) - fast AHP (BK/Kv3, 1-5 ms)
- Sah P & Faber ESL (2002). *Prog Neurobiol* 66:345-353. [doi:10.1016/S0301-0082(02)00004-7](https://doi.org/10.1016/S0301-0082(02)00004-7) - medium AHP (SK, 10-50 ms)
- Azouz R et al. (1996). *J Physiol* 492:211-223. [doi:10.1113/jphysiol.1996.sp021302](https://doi.org/10.1113/jphysiol.1996.sp021302) - spike afterdepolarisation (ADP)

**Excitability and spike-train statistics:**
- Connors BW & Gutnick MJ (1990). *Trends Neurosci* 13:99-104. [doi:10.1016/0166-2236(90)90185-D](https://doi.org/10.1016/0166-2236(90)90185-D) - F-I gain and spike-frequency adaptation
- Shao L-R et al. (1999). *J Physiol* 521:135-146. [doi:10.1111/j.1469-7793.1999.00135.x](https://doi.org/10.1111/j.1469-7793.1999.00135.x) - repetitive spike broadening
- Holt GR et al. (1996). *J Neurophysiol* 75:1806-1814. [doi:10.1152/jn.1996.75.5.1806](https://doi.org/10.1152/jn.1996.75.5.1806) - CV and CV2
- Shinomoto S et al. (2003). *Neural Comput* 15:2823-2842. [doi:10.1162/089976603322518759](https://doi.org/10.1162/089976603322518759) - Local Variation (LV)

**Burst detection:**
- Grace AA & Bunney BS (1984). *J Neurosci* 4:2877-2890. [doi:10.1523/JNEUROSCI.04-11-02877.1984](https://doi.org/10.1523/JNEUROSCI.04-11-02877.1984) - ISI burst criterion
- Harris KD et al. (2001). *Neuron* 32:141-149. [doi:10.1016/S0896-6273(01)00447-0](https://doi.org/10.1016/S0896-6273(01)00447-0) - dynamic ISI fraction (30%)

**Synaptic event detection and kinetics:**
- Clements JD & Bekkers JM (1997). *Biophys J* 73:220-229. [doi:10.1016/S0006-3495(97)78062-7](https://doi.org/10.1016/S0006-3495(97)78062-7) - zero-mean template event detection
- Pernia-Andrade AJ et al. (2012). *Biophys J* 103:1429-1439. [doi:10.1016/j.bpj.2012.08.039](https://doi.org/10.1016/j.bpj.2012.08.039) - bi-exponential synaptic kernel detection
- Jonas P et al. (1993). *J Physiol* 472:615-663. [doi:10.1113/jphysiol.1993.sp019965](https://doi.org/10.1113/jphysiol.1993.sp019965) - bi-exponential EPSC decay and charge integration
- Rall W (1967). *J Neurophysiol* 30:1138-1168. [doi:10.1152/jn.1967.30.5.1138](https://doi.org/10.1152/jn.1967.30.5.1138) - cable theory; dendritic filtering (2-3x tau)
- Hampel FR (1974). *J Am Stat Assoc* 69:383-393. [doi:10.1080/01621459.1974.10482962](https://doi.org/10.1080/01621459.1974.10482962) - MAD noise estimator (1.4826 factor)

**Evoked synchronisation, optogenetics, and short-term plasticity:**
- Sabatini BL & Regehr WG (1999). *Annu Rev Physiol* 61:521-542. [doi:10.1146/annurev.physiol.61.1.521](https://doi.org/10.1146/annurev.physiol.61.1.521) - synaptic latency and jitter
- Boyden ES et al. (2005). *Nat Neurosci* 8:1263-1268. [doi:10.1038/nn1525](https://doi.org/10.1038/nn1525) - optogenetic spike latency and fidelity
- Kim J & Alger BE (2001). *J Neurosci* 21:9608-9618. [doi:10.1523/JNEUROSCI.21-24-09608.2001](https://doi.org/10.1523/JNEUROSCI.21-24-09608.2001) - paired-pulse ratio fluctuation bias
- Zucker RS & Regehr WG (2002). *Annu Rev Physiol* 64:355-405. [doi:10.1146/annurev.physiol.64.092501.114547](https://doi.org/10.1146/annurev.physiol.64.092501.114547) - short-term synaptic plasticity
- Thanawala MS & Regehr WG (2013). *J Neurosci* 33:4625-4633. [doi:10.1523/JNEUROSCI.4031-12.2013](https://doi.org/10.1523/JNEUROSCI.4031-12.2013) - iterative N-pulse residual decay subtraction
- Regehr WG (2012). *Cold Spring Harb Perspect Biol* 4:a005702. [doi:10.1101/cshperspect.a005702](https://doi.org/10.1101/cshperspect.a005702) - PPR facilitation/depression classification

**Signal filtering:**
- Colquhoun D & Sigworth FJ (1995). In *Single-Channel Recording* (2nd ed., Ch. 19). [doi:10.1007/978-1-4419-1229-9_19](https://doi.org/10.1007/978-1-4419-1229-9_19) - -3 dB Gaussian and Bessel patch-clamp filtering
- Gustafsson F (1996). *IEEE Trans Signal Process* 44:988-992. [doi:10.1109/78.492552](https://doi.org/10.1109/78.492552) - forward-backward IIR steady-state initial conditions
- Widmann A et al. (2015). *J Neurosci Methods* 250:34-46. [doi:10.1016/j.jneumeth.2014.08.002](https://doi.org/10.1016/j.jneumeth.2014.08.002) - electrophysiological digital filter design
- Savitzky A & Golay MJE (1964). *Anal Chem* 36:1627-1639. [doi:10.1021/ac60214a047](https://doi.org/10.1021/ac60214a047) - Savitzky-Golay smoothing
- Welch PD (1967). *IEEE Trans Audio Electroacoust* 15:70-73. [doi:10.1109/TAU.1967.1161901](https://doi.org/10.1109/TAU.1967.1161901) - Welch PSD / line noise detection

**Electrode corrections and ion-channel biophysics:**
- Barry PH & Lynch JW (1991). *J Membr Biol* 121:101-117. [doi:10.1007/BF01870526](https://doi.org/10.1007/BF01870526) - liquid junction potential correction
- Armstrong CM & Bezanilla F (1977). *J Gen Physiol* 70:567-590. [doi:10.1085/jgp.70.5.567](https://doi.org/10.1085/jgp.70.5.567) - P/N leak subtraction protocol
- Hodgkin AL & Katz B (1949). *J Physiol* 108:37-77. [doi:10.1113/jphysiol.1949.sp004310](https://doi.org/10.1113/jphysiol.1949.sp004310) - Goldman-Hodgkin-Katz constant-field electrodiffusion
- Sigworth FJ (1980). *J Physiol* 307:97-129. [doi:10.1113/jphysiol.1980.sp013426](https://doi.org/10.1113/jphysiol.1980.sp013426) - non-stationary fluctuation analysis
- Colquhoun D & Sakmann B (1985). *J Physiol* 369:501-557. [doi:10.1113/jphysiol.1985.sp015912](https://doi.org/10.1113/jphysiol.1985.sp015912) - 50% threshold single-channel idealization and dead-time resolution
- Sigworth FJ & Sine SM (1987). *Biophys J* 52:1047-1054. [doi:10.1016/S0006-3495(87)83298-8](https://doi.org/10.1016/S0006-3495(87)83298-8) - logarithmic dwell-time histogram transformation

---

## License

Synaptipy is free and open-source software licensed under the GNU Affero General Public License v3 (AGPLv3). See the [LICENSE](https://github.com/anzalks/synaptipy/blob/main/LICENSE) file for full terms.
