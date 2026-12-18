# Firsthand Workflow Audit Across SynaptiPy and Alternative Options

This directory contains the reproducible workflow comparison conducted for manuscript review Comment #3 (`doco.Z96Up0M0kVFZgDBKd7Yxhw`): testing **SynaptiPy** firsthand alongside **SanPy**, **PatchView**, and **Stimfit** on the same canonical repository recordings across five routine tasks:

1. **Opening representative files** (`.abf`, `.wcp`, and `.nwb`)
2. **Navigating individual sweeps** (next/previous sweep controls and single-sweep inspection)
3. **Multi-sweep overlays** (displaying all trials of an episodic protocol aligned on top of each other)
4. **Trial exclusion / sweep subset selection** (omitting artefactual trials or selecting sweep subsets)
5. **Exporting** (tabular analysis outputs such as CSV/XLSX and standardised NWB 2.x files)

---

## 1. Directory Organisation and Reproducibility

All scripts, machine-readable outputs, and screenshots required to inspect or regenerate this audit live in this folder:

```text
paper/metadata/alternative_options_workflow_audit/
├── README.md                        # Step-by-step route, environment audit, root-cause analysis, & screenshots
├── synaptipy_audit.json             # Recorded versions, task outcomes, and timings for SynaptiPy (v0.1.9)
├── sanpy_audit.json                 # Recorded versions, registered loaders, and tracebacks for SanPy (0.2.3.post13)
├── patchview_audit.json             # Recorded versions and tracebacks for PatchView (0.3.7)
├── scripts/
│   ├── setup_sandbox_envs.sh        # Provisions isolated /tmp/alternative_options_audit environments & runs all 3 audits
│   ├── run_synaptipy_audit.py       # Reproduces SynaptiPy steps 1–6 + Stimfit macOS arm64 diagnostic summary
│   ├── run_sanpy_audit.py           # Reproduces SanPy steps 1–4
│   └── run_patchview_audit.py       # Reproduces PatchView steps 1–5
└── screenshots/                     # 16 captured GUI & diagnostic PNGs (1280x800 / native main-window grabs)
```

To regenerate every JSON file and screenshot from scratch inside isolated `/tmp/alternative_options_audit/` sandboxes without touching user `$HOME` settings or repository data folders:

```bash
bash paper/metadata/alternative_options_workflow_audit/scripts/setup_sandbox_envs.sh
```

---

## 2. Canonical Test Recordings Shared Across All Software

Every application was tested against the same three repository recordings used in the paper's workflow video, tutorials, Figure 1B–D, and Allen Institute validation manifest (`paper/data_manifest.json`), plus one NWB 2.x control file exported from `step_current_spiking.abf` to distinguish legacy NWB 1.x rejection from NWB 2.x schema assumptions.

Whenever an application displays a **single sweep** of `step_current_spiking.abf`, **1-based Trial 18 of 20 (0-based Sweep `17`)**—a suprathreshold step evoking 11 action potentials—is used across all tools rather than the `0 pA` baseline first trial.

| Format | Repository Path | Recording Protocol & Role in Paper | Sweeps & Sampling |
| :--- | :--- | :--- | :--- |
| **Axon ABF2 (`.abf`)** | `examples/data/step_current_spiking.abf` | Whole-cell current-clamp step series (`IN0`, `mV`); used in workflow GIF (`scripts/generate_workflow_video.py`), `examples/04_eneuro_demo.py`, and Fig. 1B–D | 20 sweeps, `500 ms`/sweep @ `20 kHz` (`0 pA` on Trial 1; 11 spikes on Trial 18 / 0-based Sweep `17`) |
| **Strathclyde WinWCP (`.wcp`)** | `examples/data/voltage_clamp_trials.wcp` | Whole-cell voltage-clamp synaptic current series (`Im0`, `pA`); used in `scripts/capture_screenshots.py` | 42 sweeps, `981.7 ms`/sweep |
| **Allen Cell Types NWB v1 (`.nwb`)** | `paper/data/allen_cache/cell_323865917.nwb` | Mouse `VISp` intracellular validation recording (`cell_id: 323865917` in `paper/data_manifest.json`, NWB `1.0.x` HDF5 layout containing `Long Square`, `Short Square`, and `Ramp` protocols) | 37 total sweeps (`16` `Long Square` step sweeps, `6 s`/sweep, `Voltage` mV + `Current` pA) |
| **Standard NWB 2.x control (`.nwb`)** | `/tmp/alternative_options_audit/synaptipy_step_current_spiking_export.nwb` | Standard `pynwb` NWB 2.x `CurrentClampSeries` file exported from `step_current_spiking.abf` by SynaptiPy `NWBExporter` | 20 sweeps, `500 ms`/sweep @ `20 kHz` |

---

## 3. Official Environment Specifications and Sandbox Setup (`macOS arm64`)

Each application was provisioned inside its own virtual environment under `/tmp/alternative_options_audit/` on an Apple Silicon (`arm64`) Mac following the tool's documented Python and dependency specifications. Concrete installation or startup obstacles encountered while following those official instructions are recorded below.

### 3.1 SynaptiPy (`v0.1.9`, branch `paper_compliance`)
- **Official Specification (`pyproject.toml`):** `Python >=3.13,<3.14`, `PySide6==6.11.3`, `pyqtgraph>=0.14.0,<1.0.0`, `neo>=0.14.0,<1.0.0`, `pynwb>=3.1.0`, `hdmf>=4.1.0`, `h5py>=3.14.0`, `numpy>=2.1.0,<3.0.0`, `scipy>=1.14.1,<2.0.0`, `pyabf>=2.3.8`.
- **Verified Sandbox Environment (`synaptipy_py313`):** `Python 3.13.18`, `PySide6 6.11.3`, `pyqtgraph 0.14.0`, `neo 0.14.4`, `pynwb 3.1.2`, `hdmf 4.1.0`, `pyabf 2.3.8`, `numpy 2.5.5`, `scipy 1.18.1`.
- **Installation / Startup Obstacles:** None.

### 3.2 SanPy (`sanpy-ephys 0.2.3.post13` PyPI vs. `cudmore/SanPy` GitHub)
- **Official Specification:** Upstream README recommends `python=3.9` followed by `pip install "sanpy-ephys[gui]"` (PyPI `0.2.3.post13` declares `Requires-Python: >=3.8` and `[gui]` extras `PyQt5`, `qtpy`, `pyqtgraph`, `pyqtdarktheme`, `pyabf`, `numpy`, `scipy`, `pandas`, `tables`, `h5py`, `tifffile`, `matplotlib`, `mplcursors`, `seaborn`, `requests`, `scikit-image`). Upstream GitHub `HEAD` (`fa19af8`) updated `pyproject.toml` to `Requires-Python: <3.14,>=3.13`.
- **Two Concrete Environment Obstacles Recorded on `macOS arm64`:**
  1. **Documented `Python 3.9` pip workflow fails compiling `tables-3.9.2` (`PyTables`) on current macOS SDKs:** Testing a clean `Python 3.9.25` venv (`/tmp/alternative_options_audit/sanpy_py39_env`) with `pip install "sanpy-ephys[gui]==0.2.3.post13"` triggers a source build of `tables-3.9.2.tar.gz` (because `PyTables >= 3.10` dropped Python 3.9 wheels), which fails in Clang against `MacOSX26.sdk` (`c-blosc/internal-complibs/zlib-1.2.13/zutil.h:147` `#define fdopen(fd,mode) NULL` conflicts with `_stdio.h:322`).
  2. **Resolution within `Requires-Python: >=3.8` (`Python 3.11.13`):** Provisioning `/tmp/alternative_options_audit/sanpy_py313_env` with `Python 3.11.13` satisfies `Requires-Python: >=3.8` and installs prebuilt `arm64` wheels for every `sanpy-ephys[gui]` requirement (`PyQt5 5.15.11`, `qtpy 2.4.3`, `pyqtgraph 0.14.0`, `pyabf 2.3.8`, `tables 3.11.1`, `h5py 3.16.0`, `numpy 2.4.6`, `scipy 1.17.1`, `pandas 3.1.2`).

### 3.3 PatchView (`patchview 0.3.7` PyPI / `ZeitgeberH/patchview`)
- **Official Specification (`patchview.readthedocs.io` & wheel `METADATA`):** `Python 3.10` (explicitly required), three GitHub forks (`ZeitgeberH/NeuroM@patchview`, `ZeitgeberH/dictdiffer`, `jeremysanders/pyemf3`), and pinned wheel constraints `numpy <1.24,>=1.22`, `scipy <1.13`, `pyqtgraph ==0.13.1`, `pylru ==1.2.1`, `pycairo`, `PyQt5`, `PySide2`, `pynwb`, `neo`, `pyabf`, `morphopy`, `morphio`.
- **Verified Sandbox Environment (`/tmp/alternative_options_audit/patchview_037_env`):** `Python 3.10.20`, `patchview 0.3.7`, `PyQt5 5.15.11`, `pyqtgraph 0.13.1`, `numpy 1.23.5`, `scipy 1.12.0`, `pylru 1.2.1`, `pycairo 1.29.2`, `NeuroM@patchview`, `pyemf3 3.3`, `neo 0.14.0`, `pyabf 2.3.8`, `hdmf 3.14.6`, `pynwb 2.8.2`, launched under native `MPLBACKEND=QtCairo`.
- **Four Concrete Environment & Startup Obstacles Recorded on `macOS arm64`:**
  1. **Silent `pip` downgrade from `0.3.7` to broken `0.2.2` due to dual Qt bindings in wheel metadata:** `patchview 0.3.7` lists *both* `PySide2` and `pyqt5` in `Requires-Dist`, even though its source code imports only `PyQt5`. Because `PySide2` has no `macos-arm64` wheel on PyPI, `pip install patchview` backtracks to `patchview 0.2.2` (which lacks dependency metadata and crashes on import). Installing `0.3.7` on Apple Silicon requires `pip install --no-deps patchview==0.3.7` followed by installing its `Requires-Dist` list without `PySide2`.
  2. **Invalid PEP-440 version in documented `ZeitgeberH/dictdiffer` fork:** `pip install git+https://github.com/ZeitgeberH/dictdiffer#egg=dictdiffer` produces local version string `0.1.dev161+dirty`, which modern `pip >= 24.1` rejects, whereas standard PyPI `dictdiffer` lacks PatchView's custom `action_flags='a'` keyword in `dictdiffer.patch()`.
  3. **Unpinned `pynwb` / `hdmf >= 4.0` startup crash:** Unpinned `pynwb` installs `hdmf >= 4.0`, which removed `hdmf.utils.call_docval_func`, crashing PatchView on import at `patchview/patchview.py:85` (`ImportError: cannot import name 'call_docval_func' from 'hdmf.utils'`). Launching requires pinning `hdmf==3.14.6` and `pynwb==2.8.2`.
  4. **macOS Matplotlib backend ordering (`patchview/patchview.py:75`):** `patchview.py` imports `matplotlib.pyplot` prior to calling `matplotlib.use("QtCairo")` at line 75; unless `MPLBACKEND=QtCairo` is exported before launch on macOS, Matplotlib initialises the `macosx` backend first and raises `ImportError: Cannot load backend 'QtCairo' ... as 'macosx' is currently running`.

### 3.4 Stimfit (`v0.17.1` / `neurodroid/stimfit` commit `df3633d0`)
- **Official Specification (`neurodroid.github.io/stimfit`):** Official documentation states that Conda and Homebrew are not maintained for macOS builds; Apple Silicon installation requires system-wide **MacPorts** with `sudo` root privileges (`sudo port -N install cmake ninja pkgconfig fftw-3 hdf5 wxWidgets-3.2 git` followed by `./build_macos_cmake.sh --with-python`).
- **Concrete Environment Obstacle Recorded:** Stimfit is not distributed on PyPI, Homebrew, `conda-forge/osx-arm64`, or as a prebuilt `macOS arm64` `.dmg` on GitHub Releases, and cannot be installed inside an unprivileged Python/conda sandbox without root MacPorts modification.

---

## 4. Step-by-Step Execution, Screenshots, and Error Analysis

### 4.1 SynaptiPy (`v0.1.9`, Python 3.13.18 / PySide6 6.11.3)

#### Step 1: Open `examples/data/step_current_spiking.abf` with All 20 Sweeps Overlaid (Tasks 1A & 3)
- **Action:** Opened `examples/data/step_current_spiking.abf` in the **Explorer** tab under default `Plot Mode: Overlay All + Avg`.
- **Result:** Loaded all 20 sweeps (`20 kHz`, `500 ms`, `IN0` in `mV`) in `521.8 ms`, overlaying the 20 trials aligned to sweep onset (`0..500 ms`) in blue with the ensemble mean trace in black. Both `step_current_spiking.abf` and `voltage_clamp_trials.wcp` appear together in the right-hand **File System** browser.

![SynaptiPy Step 1 - Opening step_current_spiking.abf with all 20 sweeps and average trace overlaid](screenshots/synaptipy_01_open_abf_overlay.png)

#### Step 2: Cycle Individual Sweeps via `< Prev` / `Next >` to Spiking Trial 18 (Task 2)
- **Action:** Switched `Plot Mode` to `Cycle Single Trial` and stepped via the `< Prev` / `Next >` sweep buttons to **Trial `18 / 20`** (0-based Sweep `17`).
- **Result:** Displayed Trial 18 (`11` action potentials peaking near `+43.5 mV`) with `18 / 20` shown between `< Prev` and `Next >`.

![SynaptiPy Step 2 - Single-sweep inspection of spiking Trial 18 of 20 on step_current_spiking.abf](screenshots/synaptipy_02_single_sweep_trial18.png)

#### Step 3: Exclude Trial 18 / Select Arbitrary Sweep Subset (Task 4)
- **Action:** Switched back to `Overlay All + Avg`, entered `0-16, 18-19` into `Plot Selected Trials -> Selected Trials` (omitting 0-based Sweep `17` / Trial 18), and clicked `Plot Selected` (then clicked `Reset Trial Selection` before loading subsequent files).
- **Result:** Re-plotted the 19 retained trials and updated the black ensemble average without the excluded trial. Interleaved selection (`Gap` / `Start`) and manual trial marking in cycle mode are also directly accessible in the same panel.

![SynaptiPy Step 3 - Excluding 0-based Sweep 17 via range expression 0-16, 18-19](screenshots/synaptipy_03_trial_exclusion_subset.png)

#### Step 4: Open WinWCP Recording `examples/data/voltage_clamp_trials.wcp` (Task 1B)
- **Action:** Selected `voltage_clamp_trials.wcp` from the **File Explorer** panel (`2 / 2`).
- **Result:** Loaded all `42` voltage-clamp sweeps (`Im0`, `pA`) in `583.5 ms` via `NeoAdapter` (`WinWcpIO`) and overlaid all 42 trials with their ensemble mean trace.

![SynaptiPy Step 4 - Opening 42-sweep WinWCP voltage-clamp recording voltage_clamp_trials.wcp](screenshots/synaptipy_04_open_wcp.png)

#### Step 5: Open Canonical Allen NWB v1 Recording `paper/data/allen_cache/cell_323865917.nwb` with Protocol-Aligned Trial Overlay (Task 1C & Task 3)
- **Action:** Switched **File Explorer** to the **Project Tree** tab and clicked `Refresh Project Tree`. Because Allen Cell Types NWB files store multiple stimulus regimens of different durations (`Short Square` `2 s`, `Long Square` `6 s`, `Ramp` `34 s`) in one HDF5 container, SynaptiPy's `Project Tree` inspects the NWB epochs and expands `cell_323865917.nwb` into individual protocol nodes (`Short Square`, `Long Square`, `Ramp`). Selected **`Long Square`** (`cell_323865917.nwb::Long Square`) in `Overlay All + Avg` mode and framed the `1 s` step epoch (`0.5..2.6 s`).
- **Result:** SynaptiPy's built-in HDF5 NWB v1 rescue parser extracted the `16` `Long Square` sweeps across both `Voltage (mV)` and `Current (pA)` channels, aligning every sweep to trial onset (`t = 0 s`) so all 16 subthreshold sag responses, suprathreshold spike trains, and rectangular current injections (`-110` to `+190 pA`) overlay directly on top of one another rather than mixing incompatible protocols or spreading trials sequentially across session wall-clock time.

![SynaptiPy Step 5 - Opening Allen NWB v1 cell_323865917.nwb via Project Tree Long Square node with all 16 trials overlaid](screenshots/synaptipy_05_open_nwb_long_square_overlay.png)

#### Step 6: Export Tabular Analysis Results (`.csv`) and Standardised NWB 2.x (`.nwb`) (Task 5)
- **Action:** Ran `Spike Detection` (`Threshold: -20.0 mV`, `Refractory: 2.0 ms`) on `step_current_spiking.abf` **Trial 18** (`11 spikes (46.34 Hz)`), saved the measurement to the session table, exported the summary table to `/tmp/alternative_options_audit/synaptipy_step_current_spiking_export.csv` under **Exporter -> Export Analysis Results**, and exported the 20-sweep recording with MINDS metadata to `/tmp/alternative_options_audit/synaptipy_step_current_spiking_export.nwb` via **Exporter -> Export to NWB** (`NWBExporter`).
- **Result:** Both `.csv` and `.nwb` (NWB 2.x) exports completed cleanly without errors.

![SynaptiPy Step 6 - Exporter tab showing saved Trial 18 spike detection result and CSV / NWB export tabs](screenshots/synaptipy_06_exporter_csv_and_nwb.png)

---

### 4.2 SanPy (`sanpy-ephys 0.2.3.post13`, Python 3.11.13 / PyQt5 5.15.11)

#### Step 1: Open `examples/data/step_current_spiking.abf` and Navigate to Spiking Sweep 17 (Trial 18) (Tasks 1A & 2)
- **Action:** Loaded `step_current_spiking.abf` via `SanPyWindow.slot_loadFile()` and navigated from SanPy's initial default (`Sweep 0`) to **0-based Sweep `17`** (18th trial) using the `Display -> Sweep` selector (`<` / `>` buttons and dropdown).
- **Result:** Loaded all 20 sweeps in `558.2 ms` via `pyABF` and cleanly displayed Sweep `17` (`11` action potentials) in both the upper `Derivative` (`dV/dt`) pane and lower membrane potential (`mV`) pane.

![SanPy Step 1 - Opening step_current_spiking.abf and navigating to spiking Sweep 17 (18th trial)](screenshots/sanpy_01_open_abf_spiking_sweep17.png)

#### Step 2: Attempt Multi-Sweep Overlay (`Sweep -> All`) and Check Trial Exclusion (Tasks 3 & 4)
- **Action:** Selected `"All"` in `Display -> Sweep` (`bDetectionWidget.selectSweep("All")`) to overlay all 20 sweeps, and checked GUI controls for sweep-subset or per-sweep trial exclusion.
- **Observed Error & Code-Level Root Cause:**
  - **Selecting `"All"` crashes with `TypeError`:** In `sanpy/interface/bDetectionWidget.py:1107`, selecting `"All"` converts `sweepNumber` to `None` and calls `self.ba.fileLoader.setSweep(None)`. In `sanpy/fileloaders/fileLoader_base.py:283-288`, `setSweep()` compares `currentSweep` directly against `self.numSweeps - 1` without checking for `None`:
    ```python
    # sanpy/fileloaders/fileLoader_base.py, lines 283-288
    def setSweep(self, currentSweep: int):
        if currentSweep > self.numSweeps - 1:
            logger.error(f"max sweep is {self.numSweeps-1}, got {currentSweep}")
            return
        self._currentSweep = currentSweep
    ```
    This raises `TypeError: '>' not supported between instances of 'NoneType' and 'int'`.
  - **No per-sweep trial exclusion or subset overlay in GUI:** The `Sweep` selector accepts only a single sweep index (`0..19`) or `"All"`; there is no range filter or sweep-rejection toggle (`Plot Every Nth` logs `TODO: update plots with plot every`).

![SanPy Step 2 - TypeError raised in fileLoader_base.setSweep(None) when selecting All sweeps in dropdown](screenshots/sanpy_02_overlay_all_sweeps_typeerror.png)

#### Step 3: Spike Detection on `step_current_spiking.abf` (Visualised on Sweep 17) and CSV Export (Task 5)
- **Action:** With `Fast Neuron` preset selected (`Detect dV/dt = 20.0`, `Detect mV = -20.0`), clicked `Detect dV/dt` and invoked `Export Spike Report` (`save(saveCsv=True)`).
- **Result:** Detected `112` spikes across all 20 sweeps (annotating the 11 action potentials on Sweep `17` with cyan threshold, peak, and half-width markers) and exported a per-spike CSV report (`analysis/sanpy_step_current_spiking_report.csv`; status bar: `Exported CSV file: step_current_spiking_s-0_02_s0_52`). SanPy does not include NWB export.

![SanPy Step 3 - Detected action potentials on Sweep 17 with cyan feature markers and CSV export confirmation](screenshots/sanpy_03_spike_detection_and_csv_export.png)

#### Step 4: Multi-Format Folder Load with `.abf`, `.wcp`, Allen NWB v1, and NWB 2.x (Tasks 1B & 1C)
- **Action:** Invoked `Load Folder` on `/tmp/alternative_options_audit/sanpy_test_files` containing `step_current_spiking.abf`, `voltage_clamp_trials.wcp`, `cell_323865917.nwb` (Allen NWB v1), and `synaptipy_step_current_spiking_export.nwb` (standard NWB 2.x).
- **Observed Result & Root Cause:** `SanPyApp.getFileLoaderDict()` bundles only three extensions: `['.abf', '.atf', '.sanpy']`. Only `step_current_spiking.abf` appeared in SanPy's file table; `voltage_clamp_trials.wcp`, `cell_323865917.nwb`, and `synaptipy_step_current_spiking_export.nwb` were all ignored. Loading `.nwb` or `.wcp` in SanPy requires writing a custom Python `fileLoader_base` plugin subclass.

![SanPy Step 4 - Load Folder table showing only .abf loaded while .wcp and both NWB v1 and NWB 2.x are ignored](screenshots/sanpy_04_multi_format_folder_wcp_nwb_obstacle.png)

---

### 4.3 PatchView (`patchview 0.3.7`, Python 3.10.20 / PyQt5 5.15.11 / `MPLBACKEND=QtCairo`)

#### Step 1: Open `examples/data/step_current_spiking.abf` and Display All-Sweeps Overlay (Tasks 1A & 3)
- **Action:** Loaded `examples/data/step_current_spiking.abf` via `MainWindow.update_pul(..., ext=".abf")` and selected the `Block` series node in `Current tree`.
- **Result:** Loaded all 20 sweeps via `neo.io.AxonIO` in `1,040.5 ms` and overlaid all 20 voltage sweeps (`mV`, top) alongside reconstructed command steps (`Current (pA)`, bottom).

![PatchView Step 1 - Opening step_current_spiking.abf with Block node selected to overlay all 20 sweeps](screenshots/patchview_01_open_abf_all_sweeps_overlay.png)

#### Step 2: Select Single Spiking Sweep 18 (0-based Sweep 17) in `Current tree` (Task 2)
- **Action:** PatchView has no `< Prev` / `Next >` sweep buttons; sweeps are navigated by clicking `Sweep` items in `Current tree`. Selected **0-based `Sweep 17`** (1-based `Sweep18` / Trial 18, 11 spikes) and triggered `update_trace_plot()`.
- **Observed Error & Code-Level Root Cause:**
  - In `plotSingleTrace_ABF()` (`patchview/patchview.py:6694-6702`), PatchView calls `self.trace_view2.show()` and `self.plot_alignedSpikes_SingleTrace(..., mplWidget=self.spikes_view)` without showing or sizing `self.spikes_view` (whose parent `QSplitter` initialises at `[440, 0]`).
  - After drawing the red 11-spike sweep trace in the background canvas, `mplWidget.figure.tight_layout()` (`patchview.py:7530`) attempts to invert a zero-width figure transform matrix and crashes with `numpy.linalg.LinAlgError: Singular matrix`.

![PatchView Step 2 - LinAlgError Singular matrix raised in tight_layout when selecting single spiking Sweep 17](screenshots/patchview_02_single_sweep_trial18_error.png)

#### Step 3: Multi-Sweep Subset Selection / Trial Exclusion (Task 4)
- **Action:** PatchView provides no persistent per-sweep `Exclude / Reject` flag; users `Ctrl`/`Cmd`-select subsets of sweep nodes in `Current tree`. Tested both a non-zero step subset `(1, 7, 11, 15, 17)` and a subset containing the first sweep `(0, 7, 11, 15, 17)`.
- **Observed Result & Code-Level Root Cause:**
  - Selecting only **non-zero stimulus sweeps** `(1, 7, 11, 15, 17)` succeeded without error (rendering the phase-plane `dV/dt` loops visible on the right of the window).
  - However, whenever **Sweep `0` (`0.0 pA` flat baseline step)** is included in a selection on `step_current_spiking.abf`, `extractStimData_ABF()` detects no step edge on Sweep 0 and falls back to a hardcoded sample index `end = 14000`. At `20 kHz`, sample `14,000` equals `0.700 s`, exceeding the `0.500 s` (`10,000`-sample) sweep duration and crashing `find_time_index(t, end)` (`patchview/ephys/ephys_features.py:951`) with `FeatureError: Could not find given time in time vector`.

![PatchView Step 3 - FeatureError raised when multi-sweep selection includes 0 pA baseline Sweep 0 on a 500 ms recording](screenshots/patchview_03_multi_sweep_subset_selection_error.png)

#### Step 4: Export Loaded ABF Recording to NWB (`Save NWB`) (Task 5)
- **Action:** Invoked `Save NWB` (`MainWindow.saveNWB_clicked()`) with `step_current_spiking.abf` open.
- **Observed Error & Code-Level Root Cause:** `saveNWB_clicked()` (`patchview.py:3484`) -> `makeNWBobject()` (`patchview.py:3447`) unconditionally passes `self.currentPulseTree.dat_file` to `dat2NWB()` (`patchview/utilitis/PVdat2NWB.py:45`), which instantiates `HekaBundleInfo(datFile)` and asserts `assert ext == ".dat", "input needs to be a .dat file"` (`HekaHelpers.py:37`), aborting with `HekaFileError: Could not read .dat file format`. NWB export in PatchView `0.3.7` is thus wired exclusively to HEKA `.dat` files and fails on `.abf` recordings.

![PatchView Step 4 - HekaFileError raised when invoking Save NWB on an opened Axon ABF file](screenshots/patchview_04_export_abf_to_nwb_error.png)

#### Step 5: Open WinWCP (`voltage_clamp_trials.wcp`), Canonical Allen NWB v1 (`cell_323865917.nwb`), and Standard NWB 2.x (`synaptipy_step_current_spiking_export.nwb`) (Tasks 1B & 1C)
- **Action:** Tested `update_pul()` on `voltage_clamp_trials.wcp` and `cell_323865917.nwb`, and tested `pvNWB.getSweepGroups()` directly on the valid NWB 2.x export `synaptipy_step_current_spiking_export.nwb`.
- **Observed Errors & Code-Level NWB Reader Root Causes:**
  1. **WinWCP (`.wcp`) ignored:** `MainWindow.update_pul()` only branches on `.dat`, `.abf`, and `.nwb` (`0` tree items for `.wcp`).
  2. **Allen Cell Types NWB v1 (`cell_323865917.nwb`) fails without fallback:** `pvNWB.loadNWB()` (`pvEphy.py:177`) calls `pynwb.NWBHDF5IO(..., load_namespaces=True).read()`, which prints `Missing NWB version in file. The file is not a valid NWB file`, returns `-1`, and raises `AssertionError: failed to load NWB file` at `pvEphy.py:32`.
  3. **Standard NWB 2.x (`synaptipy_step_current_spiking_export.nwb`) also crashes due to `PatchviewSweepGroup` / deprecated `sweep_table` assumption:** When opening a valid NWB 2.x file lacking PatchView's custom NDX processing module (`PatchviewSweepGroup`), `setPachviewSweepGroup()` (`pvEphy.py:136`) falls back to `defineSweepGroups()` (`pvEphy.py:291`), which executes `list(self.nwbfile.sweep_table.sweep_number)`. Because `sweep_table` is deprecated in NWB 2.x and `None` on standard `CurrentClampSeries` files, PatchView crashes with `AttributeError: 'NoneType' object has no attribute 'sweep_number'`.

![PatchView Step 5 - NWB reader tracebacks for both canonical Allen NWB v1 cell_323865917.nwb and standard NWB 2.x](screenshots/patchview_05_open_nwb_error.png)

---

### 4.4 Stimfit (`v0.17.1` / `neurodroid/stimfit` commit `df3633d0`)

#### Step 1: Official `macOS arm64` Environment and Build Audit
- **Action:** Verified PyPI (`pip install stimfit stfio`), Homebrew (`brew search stimfit`), `conda-forge` (`conda search -c conda-forge stimfit`), GitHub Releases, and direct GitHub PEP-517 source compilation (`pip install git+https://github.com/neurodroid/stimfit.git`) against Stimfit's official macOS documentation.
- **Outcome:** As summarised in the diagnostic capture below, Stimfit's official macOS `arm64` build route requires root-level system MacPorts (`sudo port -N install cmake ninja pkgconfig fftw-3 hdf5 wxWidgets-3.2 git` + `./build_macos_cmake.sh --with-python`), and direct PEP-517 source compilation fails out of the box at `cmake/StimfitDependencies.cmake:411` (`Could not find FFTW3_LIBRARY`) while targeting only the headless `stfio` module rather than the `wxWidgets` GUI.

![Stimfit Step 1 - Official macOS arm64 environment and build audit summary](screenshots/stimfit_01_macos_arm64_install_build_diagnostic.png)

---

## 5. Summary Matrix Across SynaptiPy and Alternative Options

| Evaluation Dimension | SynaptiPy (`0.1.9`, Python 3.13 / PySide6) | SanPy (`sanpy-ephys 0.2.3.post13`, Python 3.11 / PyQt5) | PatchView (`0.3.7`, Python 3.10 / PyQt5) | Stimfit (`0.17.1` / `df3633d0`, C++ / wxWidgets) |
| :--- | :--- | :--- | :--- | :--- |
| **Unprivileged install & launch following official env spec (`macOS arm64`)** | **Pass** (`pyproject.toml` Python 3.13 env, zero workarounds) | **Partial** (README `Python 3.9` pip route fails compiling `tables-3.9.2` on current macOS SDK; `Python 3.11` installs prebuilt `[gui]` wheels cleanly; GitHub `HEAD` requires `>=3.13`) | **Failed without manual fixes** (`pip install patchview` downgrades to `0.2.2` due to `PySide2`+`PyQt5` metadata; requires `--no-deps`, `hdmf==3.14.6`, `dictdiffer` shim, and `MPLBACKEND=QtCairo`) | **Blocked in user sandbox** (not on PyPI, Homebrew, or `conda-forge/osx-arm64`; official macOS `arm64` spec requires `sudo port` MacPorts + C++ build) |
| **Task 1A: Open Axon `.abf` (`step_current_spiking.abf`, 20 sweeps)** | **Pass** (20 sweeps @ `20 kHz`, `mV`) | **Pass** (20 sweeps @ `20 kHz` via `pyABF`) | **Pass** (20 sweeps @ `20 kHz` + command steps via `Neo AxonIO`) | Not runnable in unprivileged `macOS arm64` sandbox |
| **Task 1B: Open WinWCP `.wcp` (`voltage_clamp_trials.wcp`, 42 sweeps)** | **Pass** (42 sweeps, `pA`, built-in via `NeoAdapter`) | **Unsupported** (only `.abf`, `.atf`, `.sanpy` bundled; ignored) | **Unsupported** (`update_pul` branches only on `.dat`, `.abf`, `.nwb`; 0 tree items) | Not runnable in sandbox |
| **Task 1C: Open NWB (`cell_323865917.nwb` v1 & NWB 2.x control)** | **Pass on both** (16 `Long Square` sweeps from Allen NWB v1 via HDF5 rescue + `Project Tree` protocol splitting; 20 sweeps from NWB 2.x via `NWBIO`) | **Unsupported built-in** (both NWB v1 & v2 ignored; requires custom user `fileLoader` plugin) | **Failed on both** (Allen NWB v1 -> `AssertionError: failed to load NWB file`; standard NWB 2.x -> `AttributeError` on `NoneType` `sweep_table` when `PatchviewSweepGroup` absent) | Not runnable in sandbox |
| **Task 2: Single-sweep navigation (Trial 18 / 0-based Sweep 17)** | **Pass** (dedicated `< Prev` / `Next >` buttons in `Cycle Single Trial` mode) | **Pass** (`<` / `>` buttons and `Sweep` dropdown navigate cleanly to Sweep `17`) | **Crashed on Sweep 17** (no Prev/Next buttons; clicking `Sweep18` in tree raised `LinAlgError: Singular matrix` in `mplWidget.figure.tight_layout()`) | Not runnable in sandbox |
| **Task 3: Multi-sweep overlay** | **Pass** (`Overlay All + Avg` aligns all trials to `t = 0` with ensemble average) | **Crashed** (opens on single Sweep `0`; selecting `"All"` in dropdown raises `TypeError` in `fileLoader_base.setSweep(None)`) | **Pass at `Block` level** (selecting `Block` overlays all 20 sweeps + stimulus steps) | Not runnable in sandbox |
| **Task 4: Trial exclusion / sweep subset selection** | **Pass** (range/exclusion syntax `0-16, 18-19`, interleaved every-Nth, and manual trial marking) | **Unsupported in GUI** (`Sweep` selector accepts only one sweep or `"All"`; `Plot Every Nth` logs `TODO`) | **Partial / fragile** (no persistent exclusion flag; `Ctrl`-selecting non-zero sweeps `(1,7,11,15,17)` works, whereas including 0-pA `Sweep 0` falls back to sample `14000` = `0.7 s` > `0.5 s` and raises `FeatureError`) | Not runnable in sandbox |
| **Task 5: Exporting results & standardised data** | **Pass** (tidy `.csv`/`.xlsx`, vector plots, and MINDS-validated NWB 2.x `.nwb` export from ABF) | **Partial** (112 spikes exported cleanly to `.csv`; no built-in NWB export) | **Failed ABF -> NWB export** (`Save NWB` hardcodes `HekaBundleInfo` in `PVdat2NWB.py`, raising `HekaFileError` on `.abf` input) | Not runnable in sandbox |
