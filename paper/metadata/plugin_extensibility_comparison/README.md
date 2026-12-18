# Reproducible Custom Plugin Comparison Across SynaptiPy, SanPy, and Spyke Viewer

This directory archives the empirical code and configuration comparison conducted for manuscript Comment #21: implementing the identical 3-parameter custom analysis (**Windowed Baseline-Subtracted Voltage Integral & Peak Deflection**, `baseline_end_s = 0.04 s`, `window_start_s = 0.05 s`, `window_end_s = 0.45 s`) across **SynaptiPy (`v0.1.9`)**, **SanPy (`sanpy-ephys 0.2.3.post13`)**, and **Spyke Viewer (`v0.4.2`; Pröpper and Obermayer, 2013)**.

## Contents

- `synaptipy_window_auc_plugin.py`: Single pure-Python function registered via `@AnalysisRegistry.register` with declarative `ui_params` and `plots` metadata.
- `sanpy_window_auc_plugin.py`: Equivalent two-class SanPy implementation combining `baseUserAnalysis` (headless per-spike statistics) and `sanpyPlugin(QtWidgets.QWidget)` (interactive `PyQt5` parameter spinboxes and trace plot).
- `spykeviewer_window_auc_plugin.py`: Documented reference implementation using `spykeutils.plugin.analysis_plugin.AnalysisPlugin` and `gui_data.FloatItem` (`guidata`).
- `run_comparison.py`: AST line-count analyzer and headless verification runner on `examples/data/step_current_spiking.abf` (1-based Trial 18 / 0-based Sweep `17`).
- `comparison_results.json`: Machine-readable LOC counts and numerical parity outputs.

## Reproduction

```bash
python paper/metadata/plugin_extensibility_comparison/run_comparison.py
```

When `/tmp/alternative_options_audit/sanpy_py313_env` is provisioned (via `bash paper/metadata/alternative_options_workflow_audit/scripts/setup_sandbox_envs.sh`), `run_comparison.py` also executes both SanPy classes headlessly (`QT_QPA_PLATFORM=offscreen`) on the same sweep and verifies numerical identity.

## Summary of Findings

| Metric | SynaptiPy (`0.1.9`, Python 3.13 / PySide6) | SanPy (`0.2.3.post13`, Python 3.11 / PyQt5) | Spyke Viewer (`0.4.2`, Python 2.7 / PyQt4, documented API) |
| :--- | :--- | :--- | :--- |
| **Extension entry point** | Single `@AnalysisRegistry.register` function | Two separate subclasses: `baseUserAnalysis` (headless per-spike stats) + `sanpyPlugin(QWidget)` (GUI tool) | Single `AnalysisPlugin` subclass with `gui_data` (`guidata`) class attributes |
| **Executable lines of code (Black-formatted, non-comment, non-docstring)** | `59` LOC (`1` function, `0` classes) | `76` LOC (`2` classes + `1` shared helper) | `34` LOC (`1` class) |
| **Explicit Qt / Matplotlib UI & plot boilerplate** | `0` lines (widgets and main-canvas trace overlays generated from `ui_params` and `plots` dicts) | Explicit `QDoubleSpinBox`, `QLabel`, `QHBoxLayout`, `valueChanged.connect`, and `pg.PlotWidget` setup | `0` Qt widget lines (`guidata` auto-renders parameter dialog); imperative `matplotlib.pyplot` calls inside `start()` for plots |
| **GUI-to-headless parameter sharing** | Shared `ui_params` JSON schema drives both `MetadataDrivenAnalysisTab` and `BatchAnalysisEngine` | Separate paths: `sanpyPlugin` spinbox state is not automatically serialized into `baseUserAnalysis` batch runs; `baseUserAnalysis` attaches only to `bAnalysis.spikeDetect()` | Shared `guidata` schema renders GUI dialog and serializes `.cfg` files for headless `spykeplugin` CLI execution |
| **Verified output on `step_current_spiking.abf` Trial 18 (Sweep `17`)** | `baseline = -66.650276 mV`, `AUC = 5.672587 mV*s`, `peak_deflection = 110.143929 mV` (`0.0` GUI-vs-batch diff) | `baseline = -66.650276 mV`, `AUC = 5.672587 mV*s`, `peak_deflection = 110.143929 mV` (`0.0` SynaptiPy-vs-SanPy diff) | Static API reference (`Python 2.7` / `PyQt4` runtime not installable on `macOS arm64`) |

### Key Takeaway for Manuscript Claims

Spyke Viewer (`Pröpper and Obermayer, 2013`) already established concise declarative GUI parameter dialogs (`guidata`) paired with headless CLI execution (`34` LOC vs. `59` Black-formatted LOC in SynaptiPy), so SynaptiPy does **not** reduce parameter-declaration code relative to Spyke Viewer. Instead:
1. Relative to **SanPy (`0.2.3.post13`)**, which separates interactive `PyQt5` widget plugins (`sanpyPlugin`) from headless per-spike statistics (`baseUserAnalysis`, `76` LOC across two classes), SynaptiPy avoids manual `QWidget`/signal-slot boilerplate and unifies sweep- or trial-list functions across interactive tabs and `BatchAnalysisEngine`.
2. Relative to **Spyke Viewer (`0.4.2`)**, SynaptiPy brings single-definition declarative plugin registration to a modern Python 3.13 / PySide6 / NWB 2.x intracellular and evoked-response stack while adding declarative main-canvas sweep overlays (`interactive_region`, `hlines`, `markers`, `fill_between`) without embedding Matplotlib window calls inside the analysis callable.
