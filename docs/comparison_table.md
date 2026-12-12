# Feature Comparison: Synaptipy vs. Existing Tools

This table compares Synaptipy with established electrophysiology analysis
software to demonstrate its contribution and positioning within the ecosystem.

## Tool Overview

| Feature | Synaptipy | Stimfit[^1] | EasyElectrophysiology[^2] | pyABF[^5] | Clampfit[^3] | AxoGraph[^4] |
|---------|-----------|---------|----------------------|-------|----------|----------|
| **License** | AGPL-3.0 | GPL-2.0 | Commercial GUI / GPL-2.0 core | MIT | Commercial | Commercial |
| **Language** | Python | C++/Python | Python | Python | C++ | C++ |
| **GUI** | Yes (Qt6) | Yes (wxWidgets) | Yes (Qt) | No | Yes | Yes |
| **Headless/batch** | Yes (GUI + headless CLI/API) | Scriptable (`stfio`) | In-GUI Batch Mode | Scripted | In-GUI macro/batch | No |
| **Plugin system** | Yes (`@AnalysisRegistry` + optional `synaptipy-mcp` validator) | Script shell (`stfio`) | Source-editable core | No | Formula/macro | No |
| **Cross-platform** | Win/Mac/Linux | Win/Mac/Linux | Win/Mac installers (Python core cross-platform) | Any | Windows | Mac |

## File Format Support

| Format | Synaptipy | Stimfit | EasyElectrophysiology | pyABF | Clampfit |
|--------|-----------|---------|----------------------|-------|----------|
| Axon ABF 1/2 | Yes (via Neo + pyABF rescue) | Yes | Yes | Yes | Yes |
| WinWCP / WinEDR | Yes (via Neo) | Yes (.wcp) | Yes (.wcp) | No | No |
| HEKA PatchMaster (.dat) | Yes (native bundle reader) | Yes | Yes | No | No |
| AxoGraph (.axgx/.axgd) | Yes (via Neo) | Yes | Yes | No | No |
| CED/Spike2 (.smr) | Yes (via Neo) | No | Yes | No | No |
| Igor IBW/PXP | Yes (via Neo + `igor2`) | Yes (.ibw) | Yes (.ibw) | No | No |
| Intan RHD/RHS | Yes (via Neo) | No | No | No | No |
| NWB 2.x (+ NWB v1) | Read+Write | No | No | No | No |
| Tabular / Optical 1-D (.csv/.tsv) | Yes (native) | No | Yes (.csv) | No | No |
| Open Ephys | Experimental (via Neo) | No | No | No | No |
| **Total formats** | **19 validated + 30+ via Neo** | ~10 | ~7 | 1 | ~2 |

## Analysis Capabilities

| Analysis | Synaptipy | Stimfit | EasyElectrophysiology | pyABF |
|----------|-----------|---------|----------------------|-------|
| Spike detection | dV/dt + threshold | Threshold | Template | Manual |
| AP feature extraction | 18 features | 5 features | 8 features | No |
| Phase plane (dV/dt vs V) | Yes | No | Yes | No |
| Input resistance | Yes (peak + SS) | Yes | Yes | No |
| Membrane tau (mono+bi) | Yes + CI | Yes | Yes | No |
| Capacitance (CC+VC) | Yes | Partial | Yes | No |
| Sag ratio / I_h | Yes | No | Yes | No |
| I-V curve | Yes | No | Yes | No |
| F-I curve + slope | Yes (R^2, p) | No | Yes | No |
| Burst detection | Yes (static+dynamic) | No | No | No |
| Spike train dynamics (CV, CV2, LV) | Yes | No | No | No |
| Synaptic event detection | 2 methods | Yes (template) | Yes (threshold) | No |
| Paired-pulse ratio | Yes (N-pulse, iterative decay subtraction) | No | Yes | No |
| Stimulus train (STP) | Yes | No | No | No |
| Voltage-clamp gating (Boltzmann / GHK G-V, h_inf & Window Current) | Yes | No | No | No |
| Tail, recovery & use-dependent kinetics | Yes | No | No | No |
| Non-stationary fluctuation & single-channel dwell analysis | Yes (variance-mean + 50% dead-time idealization) | No | No | No |
| Paired reference / blocker trace subtraction | Yes (GUI + batch token/CSV pairing) | No | No | No |
| Cross-file averaging | Yes | No | No | No |
| Batch processing | Yes (GUI + headless pipeline) | Scriptable (`stfio`) | Yes (sequential in-GUI Batch Mode) | Scripted |

## Reproducibility & Data Standards

| Feature | Synaptipy | Stimfit | EasyElectrophysiology | pyABF |
|---------|-----------|---------|----------------------|-------|
| NWB 2.x export | Yes (FAIR) | No | No | No |
| Methods text generation | Yes | No | No | No |
| Parameter provenance | Yes (in results) | No | Partial | N/A |
| Algorithmic documentation | Yes (LaTeX) | Partial | Partial | No |
| Sensitivity analysis | Yes | No | No | No |
| Cross-validation framework | Yes | No | No | No |
| Docker reproducibility | Yes | No | No | No |
| CI/CD (3 OS x 3 Python) | Yes | Yes | No | N/A |
| Test coverage (>90%) | Yes | Partial | No | Partial |

## Design Priorities

1. **Unified format support** - 30+ formats via Neo, with NWB 2.x read and write.

2. **Reproducibility infrastructure** - pinned environments, Docker container, methods text generator, parameter provenance tracking.

3. **Dual-interface architecture** - interactive GUI and headless batch engine share the same analysis core.

4. **Algorithmic documentation** - every analysis has LaTeX-specified mathematics with citations, validated against synthetic ground truth.

5. **Plugin system** - custom analyses added without modifying core code, using a decorator-based registry.

6. **Fit quality reporting** - confidence intervals on fitted parameters, goodness-of-fit metrics (R^2, p-values), and quality flags on results.

## Sources

All capability entries for alternative packages are drawn from published documentation or
peer-reviewed descriptions listed below. Last verified: December 2026.

[^1]: Guzman SN et al. (2014). Stimfit: quantifying electrophysiological
data with Python. *Frontiers in Neuroinformatics* 8:16.
https://doi.org/10.3389/fninf.2014.00016

[^2]: EasyElectrophysiology documentation.
https://easyelectrophysiology.com/documentation (accessed June 2026)

[^3]: pCLAMP 11 User Guide. Molecular Devices, 2021.
https://support.moleculardevices.com

[^4]: AxoGraph Scientific User Manual.
https://axograph.com/manual (accessed June 2026)

[^5]: Harden SW (2022). pyABF: A Python interface for files in Axon
Binary Format. *Journal of Open Source Software* 7(71):4517.
https://doi.org/10.21105/joss.04517
