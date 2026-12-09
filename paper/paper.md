---
title: 'SynaptiPy: An open-source Python platform for interactive and automated analysis of electrophysiology data'
short_title: 'SynaptiPy'
tags:
  - Python
  - neuroscience
  - electrophysiology
  - patch-clamp
  - optogenetics
  - GUI
authors:
  - name: Anzal K. Shahul
    orcid: 0009-0006-9932-7944
    affiliation: "1, 2"
affiliations:
 - name: Institute of Cellular and Integrative Neurosciences (INCI), Centre National de la Recherche Scientifique (CNRS), Strasbourg, France.
   index: 1
 - name: University of Strasbourg, Strasbourg, France.
   index: 2
date: 2026-04-24
bibliography: paper.bib
link-citations: true
---

# Abstract
SynaptiPy is an open-source, all-in-one Python software developed for the visualization and automated analysis of intracellular electrophysiology data. It addresses the methodological divide between inflexible proprietary software and complex programmatic libraries by providing a responsive PyQt-based graphical user interface (GUI). Distributed across three major operating systems (macOS, Windows, Linux) via standard installation modes (`pip`, source, and standalone binaries), SynaptiPy natively incorporates broad amplifier-agnostic data parsing (e.g., Axon ABF, HEKA, WCP, NWB) via the `neo` library (Garcia et al., 2014). This multi-format compatibility allows diverse research groups to standardize their analytical pipelines regardless of the acquisition software used. Algorithmic accuracy was validated against standardized intracellular waveforms from adult male and female mouse cortical neurons (Allen Institute Cell Types Database). SynaptiPy introduces a metadata-driven plugin architecture that enables researchers to integrate custom algorithms as interactive GUI modules, effectively bridging the gap between exploratory visual inspection and headless batch processing.

# Significance Statement
Analyzing intracellular electrophysiology data presents a persistent methodological bottleneck; researchers frequently face a trade-off between rigid proprietary applications that limit automation and code-heavy libraries that require advanced programming expertise. This software divide creates equipment-based data silos and hinders reproducible research. SynaptiPy resolves this challenge by providing an open-source, unified analysis environment. By integrating interactive visual validation with automated batch processing and native multi-format compatibility, it enables laboratories to standardize analytical protocols regardless of the recording software they use. Ultimately, this tool eliminates proprietary silos, democratizes data analysis, and drives transparency and open science across the neuroscience community.

# Introduction
The automated analysis of electrophysiological data has a rich history of foundational tools that have vastly simplified researchers' workflows. Commercial applications such as **pClamp (Clampfit)** and **Axograph** established the gold standard for reliable visual inspection. Concurrently, community-driven environments like **Neuromatic** (Rothman and Silver, 2018) provided researchers with immense algorithmic extensibility within Igor Pro, while modern open-source applications like **WinWCP** (Dempster, 1997), **Stimfit** (Guzman et al., 2014), and **EasyElectrophysiology** (www.easyelectrophysiology.com) brought sophisticated analytics to standalone desktop environments.

However, as the field increasingly adopts open-source Python-based data science ecosystems, a methodological friction has emerged. Researchers often face a difficult transition between these established graphical applications and headless Python libraries (e.g., IPFX, eFEL). While recent Python-based visualizers like **PatchView** (Hu and Jiang, 2022) provide excellent standalone interfaces, they operate as pre-packaged applications that isolate users from integrating custom analysis workflows. Conversely, headless libraries require advanced scripting expertise and break the interactive visual validation loop that experimentalists rely upon.

SynaptiPy was designed specifically for experimentalists to address these limitations by prioritizing three core pillars: cross-platform accessibility, acquisition-agnostic data parsing, and decoupled plugin extensibility. Deploying natively on macOS, Windows, and Linux provides the stability needed to run identical analyses across diverse hardware. By leveraging community standards such as Neo (Garcia et al., 2014) to natively parse dozens of proprietary file formats, the application enables multi-lab collaborations to standardize pipelines regardless of the underlying amplifier. Driven by auto-detecting and a hot-reload plugin system, SynaptiPy allows users to seamlessly convert standard Python functions into interactive GUI modules, ensuring that graphical configurations and headless batch scripts share the exact same analytical code.

# Materials and Methods

## Metadata-Driven Plugin Architecture 
To maximize long-term extensibility, SynaptiPy employs a decoupled, metadata-driven architecture. Rather than relying on hard-coded user interfaces for individual analytical functions, the software is built around a centralized `@AnalysisRegistry` decorator. Researchers can implement custom algorithms via standard Python functions. By passing explicit keyword arguments (e.g., `ui_params`) into the registration decorator, users define parameter bounds and data types. The application then dynamically maps these inputs to corresponding Qt frontend widgets (e.g., `SpinBox`, `ComboBox`), ensuring custom coding logic is immediately accessible within the graphical interface.

![Figure 1](figures/figure_01.png)

## Multi-Format Parsing and GUI-to-Batch Parameter Serialization
SynaptiPy uses the Neo library (Garcia et al., 2014) to parse proprietary software files alongside native ABF, WinWCP and NWB (v1 and v2) readers. Interactive parameter adjustments made in the GUI are reproducible in the headless `BatchAnalysisEngine`. Every analysis widget maps to a named entry in the `ui_params` list. When the user saves a session, these parameters are serialized to JSON format (`pipeline.json`). The `BatchAnalysisEngine` accepts this identical dictionary format and invokes the same registered Python callable (`AnalysisRegistry.execute`) on full-resolution NumPy arrays as the GUI tab. Numerical parity between interactive and batch execution was verified across all 16 built-in analysis modules, channel unit conversions and preprocessing chains in automated regression tests (`tests/gui/test_gui_batch_parity.py`). Because registered functions run without an active GUI event loop during batch execution, plugins must accept `(data, time, sampling_rate, **params)` inputs (1-D trace arrays by default, or per-trial array lists when `expects_list=True`), return a serializable dictionary, and declare visual overlays through `plots` metadata and underscore-prefixed array keys rather than creating Qt widgets or Matplotlib windows directly (manual mouse-click event curation remains interactive-only).

## Experimental Design and Statistical Analysis
We compared measurements extracted by SynaptiPy (`v0.1.9`) with those obtained using BlueBrain eFEL (`v5.7.24`; Mandge et al., 2026) and Allen IPFX (`v2.1.2`; Gouwens et al., 2019) on whole-cell current-clamp recordings downloaded in NWB v1 format from the Allen Institute Cell Types Database via AllenSDK (`v2.16.2`). The validation cohort comprised *N* = 6 adult male and female mouse primary visual cortex (`VISp`) neurons (specimen IDs `323865917`, `476135066`, `480087928`, `481127932`, `502614426`, and `504615116`, sampled at 200 kHz). From each recording, `Long Square` sweeps were selected by detecting the sustained current-injection epoch (`>= 0.2 s`, typically `1.0 s`) directly from the recorded stimulus command channel while ignoring brief pre-sweep test pulses. Active comparisons included suprathreshold depolarizing steps (`> +120 pA`) evoking at least one action potential across all three tools, yielding *n* = 43 sweeps across the *N* = 6 cells (3–11 sweeps per cell, median 7.5). Passive comparisons included hyperpolarizing steps (`< -15 pA`), yielding *n* = 34 sweeps across the *N* = 6 cells (4–11 sweeps per cell, median 5.0).

Detection settings were aligned to a derivative onset threshold of $dV/dt > 20$ V/s (with a $-20$ mV voltage peak threshold and 2 ms refractory period in SynaptiPy). SynaptiPy and IPFX (`SpikeFeatureExtractor`) applied a 9.9 kHz 4-pole Bessel low-pass filter for spike onset detection, with SynaptiPy applying a 0.1 ms moving-average smoothing window to derivative extrema; eFEL used `DerivativeThreshold = 20` V/s with linear resampling capped at `interp_step = max(dt, 0.02 ms)` (50 kHz) and stimulus-window firing rates computed from `Spikecount_stimint`. Sweeps where a conditional feature was undefined (for example, spike frequency adaptation on single-spike sweeps or afterdepolarization amplitude on sweeps without a post-trough inflection) were excluded pairwise as `NaN`, with exact contributing cell and sweep counts (*N*, *n*) reported per metric in Tables 2-1 and 2-2. Because multiple sweeps were recorded per neuron, statistical inference was performed at the cell level by averaging paired measurements within each cell before computing two-sided Pearson correlation *p*-values (*r*_cell, *p*_cell; *df* = *N* − 2) and cell-cluster 95% confidence intervals on mean bias (*df* = *N* − 1), while 95% Bland-Altman limits of agreement (RM-LoA) were estimated from one-way random-effects variance components across and within cells (Bland and Altman, 2007). Pooled sweep-level Pearson *r* and Spearman *rho* values are reported alongside cell-level statistics in the Statistical Table.

## Code Accessibility
The code/software described in the paper is freely available online at https://github.com/anzalks/synaptipy (documentation at https://synaptipy.readthedocs.io/en/latest/). SynaptiPy (`v0.1.9`) is licensed under the GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`). All analyses were performed on an Apple MacBook Pro (Apple M3 Pro, 18 GB RAM) running macOS 15.5 (Sequoia) and verified on Ubuntu 22.04 (`x86_64`). Core application dependencies target Python 3.13 (`conda-forge` / PyPI) with PySide6 (`v6.11.3`), PyQtGraph (`>= v0.14.0`; Moore et al., 2023), Neo (`>= v0.14.0`; Garcia et al., 2014), NumPy (`>= v2.1.0`; Harris et al., 2020), SciPy (`>= v1.14.1`; Virtanen et al., 2020), and Pandas (`>= v2.3.0`; McKinney, 2010); external validation benchmarks against AllenSDK (`v2.16.2`), eFEL (`v5.7.24`), and IPFX (`v2.1.2`) were executed in a dedicated Python 3.11 environment (`NumPy v2.0.2`, `SciPy v1.17.1`, `Pandas v3.0.2`, `Neo v0.14.4`).

# Results

The primary objective of SynaptiPy is to provide a unified analytical pipeline for intracellular electrophysiology that integrates interactive visual exploration with automated batch processing. The software encompasses data parsing, signal conditioning, feature extraction, and modular extensibility via a plugin architecture. In practice, a standard user workflow consists of three stages: data ingestion, visual configuration, and batch execution. First, native data parsing enables direct loading of proprietary file formats (e.g., ABF, WCP, NWB, etc.). Second, users configure and validate signal conditioning and feature extraction parameters on representative recordings through the graphical user interface (GUI). Finally, these optimized parameters are serialized and applied programmatically across full datasets utilizing a headless processing engine. This architecture ensures that interactive parameter selection translates directly to standardized, reproducible high-throughput analysis, without requiring advanced programming expertise. Comprehensive step-by-step tutorials detailing this workflow are available in the official documentation at https://synaptipy.readthedocs.io/en/latest/.

## Signal Conditioning and Dynamic Baseline Estimation 
Before feature extraction, SynaptiPy employs a robust signal-conditioning pipeline (Colquhoun and Sigworth, 1995; Widmann et al., 2015) to mitigate experimental noise. For dynamic baseline estimation, the algorithm utilises localized detrending using a rolling median filter over the target epoch. To determine precise thresholds for active and miniature synaptic event detection (Clements and Bekkers, 1997; Hampel, 1974), the pipeline isolates a minimum-variance sliding window to calculate a quiescent root-mean-square (RMS) noise floor. This approach mathematically isolates random high-frequency thermal noise from slow biological baseline drift, ensuring highly reliable feature extraction across variable recording conditions.

## Biophysically Accurate Passive Property Extraction 
To accurately capture subthreshold membrane dynamics, SynaptiPy abandons naive fixed-window subtractions in favor of biophysically representative calculations (Hamill et al., 1981; Rall, 1969; Taylor, 2012). Specifically, the passive properties module actively separates peak input resistance $R_{in}$ from steady-state $R_{in}$. This separation effectively isolates hyperpolarization-activated cyclic nucleotide-gated $I_h$ channel conductance (Robinson and Siegelbaum, 2003), allowing for precise quantification of the voltage sag ratio. Because $I_h$ activation kinetics vary significantly across cell types and experimental temperatures, this analysis is exposed as a built-in plugin with dedicated UI controls, enabling experimentalists to dynamically adjust baseline, peak, and steady-state extraction windows to match specific biological realities while maintaining interactive visual validation.

## Comparison with Feature-Extraction Libraries
We processed the *N* = 6 Allen `VISp` recordings through `BatchAnalysisEngine` (with archival export support for NWB 2.x; Rubel et al., 2022) and compared the extracted active and subthreshold measurements against deterministic outputs from eFEL (Mandge et al., 2026) and IPFX (Gouwens et al., 2019).

For active properties (*n* = 43 sweeps across *N* = 6 cells; Table 2-1, Figure 2), action potential peak voltage, threshold, amplitude, half-width, first-spike delay, and stimulus-window firing frequency closely matched both reference libraries (*r*_sweep >= 0.9797, *r*_cell >= 0.9880, *p*_cell <= 2.15e-4; mean firing frequency bias 0.000 Hz vs. eFEL and −0.047 Hz vs. IPFX). Maximum upstroke velocity ($dV/dt$) correlated strongly across cells (*r*_cell = 0.9964 vs. IPFX and 0.9781 vs. eFEL) while exhibiting expected negative biases (−9.436 V/s vs. IPFX, RM-LoA [−22.68, +3.81] V/s; −37.288 V/s vs. eFEL, RM-LoA [−81.03, +6.46] V/s) because SynaptiPy smooths derivatives over a 0.1 ms moving window after 9.9 kHz Bessel filtering, whereas IPFX differentiates the 9.9 kHz Bessel-filtered trace directly and eFEL computes unsmoothed finite differences at 50 kHz (`0.02 ms` resampling). Afterdepolarization (ADP) amplitude differed in sample coverage and bias because SynaptiPy (*n* = 20 sweeps, *N* = 5 cells) and IPFX (*n* = 4 overlapping sweeps, *N* = 1 cell; bias −0.110 mV) require a post-trough depolarizing inflection, whereas eFEL reports the unconditional post-trough maximum across all sweeps (bias +5.048 mV across *n* = 20 paired sweeps).

For subthreshold properties (*n* = 34 hyperpolarizing sweeps across *N* = 6 cells; Table 2-2), resting membrane potential, membrane time constant, and sag percentage agreed closely with both libraries (*r*_sweep >= 0.9861, *r*_cell >= 0.9902, *p*_cell <= 1.43e-4; time constant bias −1.053 ms vs. eFEL and −0.496 ms vs. IPFX; sag percentage bias −0.848% vs. eFEL and +0.217% vs. IPFX). Steady-state input resistance matched eFEL (`ohmic_input_resistance_vb_ssse`) within +0.149 MOhm (*r*_sweep = 0.9999, *r*_cell = 1.0000, RM-LoA [−1.56, +1.86] MOhm), whereas peak input resistance correlated with IPFX (`voltage_deflection`, *r*_sweep = 0.9809, *r*_cell = 0.9804) with a −10.337 MOhm bias reflecting SynaptiPy's 2 ms smoothing of the $I_h$ sag trough versus IPFX's unsmoothed single-sample minimum across 200 kHz traces.

<!-- TABLES_START -->

**Table 2-1: Statistical summary of SynaptiPy AP extraction vs. eFEL and IPFX benchmarks (Allen Dataset, per-sweep means nested within cells).**

| Metric | SynaptiPy vs IPFX (*r*_sweep; *r*_cell, *p*_cell; *N*, *n*) | Mean bias vs IPFX | RM-LoA vs IPFX | SynaptiPy vs eFEL (*r*_sweep; *r*_cell, *p*_cell; *N*, *n*) | Mean bias vs eFEL | RM-LoA vs eFEL |
|--------|-------------------------------|-------------------|-------------|-------------------------------|-------------------|-------------|
| AP peak voltage (mV) | 0.9975 (*r*_cell = 1.0000, *p*_cell = 4.26e-11; *N* = 6, *n* = 43)<sup>a</sup> | +0.020 mV | [-1.07, +1.11] mV | 0.9991 (*r*_cell = 0.9999, *p*_cell = 3.78e-09; *N* = 6, *n* = 43)<sup>b</sup> | -0.014 mV | [-0.63, +0.60] mV |
| AP threshold (mV) | 0.9797 (*r*_cell = 0.9962, *p*_cell = 2.16e-05; *N* = 6, *n* = 43)<sup>c</sup> | +0.182 mV | [-0.70, +1.07] mV | 0.9814 (*r*_cell = 0.9991, *p*_cell = 1.30e-06; *N* = 6, *n* = 43)<sup>d</sup> | -0.418 mV | [-1.26, +0.43] mV |
| AP amplitude (mV) | 0.9983 (*r*_cell = 0.9997, *p*_cell = 1.69e-07; *N* = 6, *n* = 43)<sup>e</sup> | -0.162 mV | [-1.09, +0.77] mV | 0.9998 (*r*_cell = 1.0000, *p*_cell = 1.41e-09; *N* = 6, *n* = 43)<sup>f</sup> | +0.388 mV | [+0.05, +0.73] mV |
| AP half-width (ms) | 0.9879 (*r*_cell = 0.9880, *p*_cell = 0.0002; *N* = 6, *n* = 43)<sup>g</sup> | -0.094 ms | [-0.19, +0.00] ms | 0.9995 (*r*_cell = 0.9999, *p*_cell = 4.11e-09; *N* = 6, *n* = 43)<sup>h</sup> | +0.002 ms | [-0.01, +0.02] ms |
| Max dV/dt (V/s) | 0.9946 (*r*_cell = 0.9964, *p*_cell = 1.91e-05; *N* = 6, *n* = 43)<sup>i</sup> | -9.436 V/s | [-22.68, +3.81] V/s | 0.9829 (*r*_cell = 0.9781, *p*_cell = 0.0007; *N* = 6, *n* = 43)<sup>j</sup> | -37.288 V/s | [-81.03, +6.46] V/s |
| Min dV/dt (V/s) | 0.9981 (*r*_cell = 0.9999, *p*_cell = 2.81e-08; *N* = 6, *n* = 43)<sup>k</sup> | -0.496 V/s | [-12.68, +11.69] V/s | 0.9980 (*r*_cell = 0.9998, *p*_cell = 4.86e-08; *N* = 6, *n* = 43)<sup>l</sup> | +2.877 V/s | [-12.02, +17.77] V/s |
| AP Delay (Time to first spike) (ms) | 1.0000 (*r*_cell = 1.0000, *p*_cell = 0.00e+00; *N* = 6, *n* = 43)<sup>m</sup> | -0.000 ms | [-0.00, +0.00] ms | 1.0000 (*r*_cell = 1.0000, *p*_cell = 2.06e-17; *N* = 6, *n* = 43)<sup>n</sup> | -0.002 ms | [-0.01, +0.01] ms |
| Upstroke/Downstroke Ratio | 0.9998 (*r*_cell = 0.9999, *p*_cell = 4.60e-09; *N* = 6, *n* = 43)<sup>o</sup> | -0.083 Ratio | [-0.14, -0.02] Ratio | 0.9990 (*r*_cell = 0.9993, *p*_cell = 7.95e-07; *N* = 6, *n* = 43)<sup>p</sup> | -0.220 Ratio | [-0.33, -0.11] Ratio |
| Fast AHP depth (mV) | 0.9889 (*r*_cell = 0.9939, *p*_cell = 5.64e-05; *N* = 6, *n* = 43)<sup>q</sup> | +0.907 mV | [-2.83, +4.64] mV | 0.9846 (*r*_cell = 0.9849, *p*_cell = 0.0003; *N* = 6, *n* = 36)<sup>r</sup> | +1.083 mV | [-2.98, +5.14] mV |
| ADP amplitude (mV) | 0.9061 (*r*_cell = N/A, *p*_cell = N/A; *N* = 1, *n* = 4)<sup>s</sup> | -0.110 mV | [-0.25, +0.03] mV | 0.7584 (*r*_cell = 0.9101, *p*_cell = 0.0319; *N* = 5, *n* = 20)<sup>t</sup> | +5.048 mV | [-8.27, +18.36] mV |
| Mean Firing Frequency (Hz) | 1.0000 (*r*_cell = 1.0000, *p*_cell = 7.67e-10; *N* = 6, *n* = 43)<sup>u</sup> | -0.047 Hz | [-0.47, +0.38] Hz | 1.0000 (*r*_cell = 1.0000, *p*_cell = 0.00e+00; *N* = 6, *n* = 43)<sup>v</sup> | -0.000 Hz | [-0.00, +0.00] Hz |
| Spike Frequency Adaptation | 0.9999 (*r*_cell = 1.0000, *p*_cell = 1.16e-10; *N* = 6, *n* = 30)<sup>w</sup> | -0.000 Ratio | [-0.00, +0.00] Ratio | 0.8215 (*r*_cell = 0.9705, *p*_cell = 0.0013; *N* = 6, *n* = 28)<sup>x</sup> | +0.012 Ratio | [-0.02, +0.04] Ratio |

*Pooled sweep-level Pearson r and cell-averaged Pearson r_cell with two-sided cell-level p_cell (df = N - 2) are reported across up to n = 43 suprathreshold Long Square sweeps nested within N = 6 primary visual cortex (VISp) cells (3-11 sweeps/cell; cell-cluster 95% bias CIs and Spearman rho are reported in the Statistical Table). Bias = mean signed difference (SynaptiPy minus benchmark, per-sweep means). RM-LoA = repeated-measures 95% Bland-Altman limits of agreement accounting for between- and within-cell variance components (Bland and Altman, 2007). SynaptiPy: BatchAnalysisEngine spike_detection (dV/dt threshold 20 V/s, refractory 2 ms, 9.9 kHz 4-pole Bessel onset filter, 0.1 ms derivative smoothing window). eFEL: BlueBrain eFEL (v5.7.24, DerivativeThreshold 20 V/s, interp_step = max(dt, 0.02 ms), stimulus-window firing rate via Spikecount_stimint). IPFX: Allen IPFX SpikeFeatureExtractor (v2.1.2, 9.9 kHz 4-pole Bessel low-pass filter). Superscript letters refer to the Statistical Table. N/A = insufficient independent cells (N < 3) or no direct benchmark equivalent.*

**Table 2-2: Subthreshold passive properties benchmark on hyperpolarising steps (Allen Dataset).**

| Metric | Valid (*N*, *n*) | SynaptiPy vs eFEL (*r*_sweep; *r*_cell, *p*_cell) | Mean bias vs eFEL | RM-LoA vs eFEL | SynaptiPy vs IPFX (*r*_sweep; *r*_cell, *p*_cell) | Mean bias vs IPFX | RM-LoA vs IPFX |
|--------|-------------------------|-------------------------------|-------------------|-------------|-------------------------------|-------------------|-------------|
| Resting Membrane Potential (mV) | *N* = 6, *n* = 34 | 0.9997 (*r*_cell = 0.9999, *p*_cell = 1.46e-08)<sup>y</sup> | +0.010 mV | [-0.10, +0.12] mV | 1.0000 (*r*_cell = 1.0000, *p*_cell = 3.91e-13)<sup>z</sup> | -0.001 mV | [-0.01, +0.01] mV |
| Input Resistance - Steady-State (MOhm) | *N* = 6, *n* = 34 | 0.9999 (*r*_cell = 1.0000, *p*_cell = 2.17e-09)<sup>aa</sup> | +0.149 MOhm | [-1.56, +1.86] MOhm | N/A | N/A | N/A |
| Input Resistance - Peak (MOhm) | *N* = 6, *n* = 34 | N/A | N/A | N/A | 0.9809 (*r*_cell = 0.9804, *p*_cell = 0.0006)<sup>ab</sup> | -10.337 MOhm | [-34.67, +14.00] MOhm |
| Membrane Time Constant (ms) | *N* = 6, *n* = 34 | 0.9861 (*r*_cell = 0.9903, *p*_cell = 0.0001)<sup>ac</sup> | -1.053 ms | [-4.51, +2.41] ms | 0.9873 (*r*_cell = 0.9902, *p*_cell = 0.0001)<sup>ad</sup> | -0.496 ms | [-3.56, +2.57] ms |
| Sag Percentage (%) | *N* = 6, *n* = 34 | 0.9961 (*r*_cell = 0.9986, *p*_cell = 2.95e-06)<sup>ae</sup> | -0.848 % | [-2.01, +0.31] % | 0.9969 (*r*_cell = 0.9996, *p*_cell = 2.84e-07)<sup>af</sup> | +0.217 % | [-0.81, +1.24] % |

*Pooled sweep-level Pearson r and cell-averaged Pearson r_cell with two-sided cell-level p_cell (df = N - 2) are reported across n = 34 hyperpolarising Long Square sweeps nested within N = 6 VISp cells (4-11 sweeps/cell; cell-cluster 95% bias CIs and Spearman rho are reported in the Statistical Table). RM-LoA = repeated-measures 95% Bland-Altman limits of agreement (Bland and Altman, 2007). Steady-State Rin compares SynaptiPy terminal steady-state deflection against eFEL ohmic_input_resistance_vb_ssse (IPFX subthresh_features provides only peak trough deflection and is marked N/A). Peak Rin compares SynaptiPy 2-ms smoothed minimum sag trough deflection against IPFX unfiltered single-sample voltage_deflection('min') (eFEL provides only steady-state Rin and is marked N/A). Superscript letters refer to the Statistical Table.*


**Statistical Table**

| | Data structure | Type of test | Statistical value |
|---|---|---|---|
| a | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 1.0000 (*p*_cell = 4.26e-11, *N* = 6 cells); sweep *r* = 0.9975 (*n* = 43 sweeps); Spearman *rho* = 0.9998; cell-cluster bias 95% CI [-0.01, +0.04] mV; Shapiro-Wilk *W* = 0.2778 (*p* = 2.96e-13) |
| b | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9999 (*p*_cell = 3.78e-09, *N* = 6 cells); sweep *r* = 0.9991 (*n* = 43 sweeps); Spearman *rho* = 1.0000; cell-cluster bias 95% CI [-0.09, +0.09] mV; Shapiro-Wilk *W* = 0.2396 (*p* = 1.33e-13) |
| c | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9962 (*p*_cell = 2.16e-05, *N* = 6 cells); sweep *r* = 0.9797 (*n* = 43 sweeps); Spearman *rho* = 0.9547; cell-cluster bias 95% CI [-0.03, +0.40] mV; Shapiro-Wilk *W* = 0.5057 (*p* = 7.74e-11) |
| d | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9991 (*p*_cell = 1.30e-06, *N* = 6 cells); sweep *r* = 0.9814 (*n* = 43 sweeps); Spearman *rho* = 0.9597; cell-cluster bias 95% CI [-0.49, -0.32] mV; Shapiro-Wilk *W* = 0.3088 (*p* = 5.84e-13) |
| e | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9997 (*p*_cell = 1.69e-07, *N* = 6 cells); sweep *r* = 0.9983 (*n* = 43 sweeps); Spearman *rho* = 0.9947; cell-cluster bias 95% CI [-0.40, +0.06] mV; Shapiro-Wilk *W* = 0.5384 (*p* = 1.98e-10) |
| f | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 1.0000 (*p*_cell = 1.41e-09, *N* = 6 cells); sweep *r* = 0.9998 (*n* = 43 sweeps); Spearman *rho* = 0.9986; cell-cluster bias 95% CI [+0.32, +0.47] mV; Shapiro-Wilk *W* = 0.8412 (*p* = 3.16e-05) |
| g | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9880 (*p*_cell = 0.0002, *N* = 6 cells); sweep *r* = 0.9879 (*n* = 43 sweeps); Spearman *rho* = 0.9833; cell-cluster bias 95% CI [-0.13, -0.05] ms; Shapiro-Wilk *W* = 0.8335 (*p* = 2.06e-05) |
| h | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9999 (*p*_cell = 4.11e-09, *N* = 6 cells); sweep *r* = 0.9995 (*n* = 43 sweeps); Spearman *rho* = 0.9975; cell-cluster bias 95% CI [-0.00, +0.01] ms; Shapiro-Wilk *W* = 0.7110 (*p* = 6.97e-08) |
| i | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9964 (*p*_cell = 1.91e-05, *N* = 6 cells); sweep *r* = 0.9946 (*n* = 43 sweeps); Spearman *rho* = 0.9890; cell-cluster bias 95% CI [-13.47, -4.18] V/s; Shapiro-Wilk *W* = 0.8066 (*p* = 5.00e-06) |
| j | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9781 (*p*_cell = 0.0007, *N* = 6 cells); sweep *r* = 0.9829 (*n* = 43 sweeps); Spearman *rho* = 0.9819; cell-cluster bias 95% CI [-53.30, -15.57] V/s; Shapiro-Wilk *W* = 0.8287 (*p* = 1.58e-05) |
| k | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9999 (*p*_cell = 2.81e-08, *N* = 6 cells); sweep *r* = 0.9981 (*n* = 43 sweeps); Spearman *rho* = 0.9881; cell-cluster bias 95% CI [-2.14, +1.46] V/s; Shapiro-Wilk *W* = 0.2472 (*p* = 1.55e-13) |
| l | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9998 (*p*_cell = 4.86e-08, *N* = 6 cells); sweep *r* = 0.9980 (*n* = 43 sweeps); Spearman *rho* = 0.9881; cell-cluster bias 95% CI [-1.67, +6.84] V/s; Shapiro-Wilk *W* = 0.5290 (*p* = 1.50e-10) |
| m | Zero-variance paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson (*n* = 43) | cell-mean *r* = 1.0000 (*p*_cell = 0.00e+00, *N* = 6 cells); sweep *r* = 1.0000 (*n* = 43 sweeps); Spearman *rho* = 1.0000; cell-cluster bias 95% CI [-0.00, +0.00] ms; Shapiro-Wilk N/A (exact identity) |
| n | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 1.0000 (*p*_cell = 2.06e-17, *N* = 6 cells); sweep *r* = 1.0000 (*n* = 43 sweeps); Spearman *rho* = 1.0000; cell-cluster bias 95% CI [-0.00, +0.00] ms; Shapiro-Wilk *W* = 0.8358 (*p* = 2.34e-05) |
| o | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9999 (*p*_cell = 4.60e-09, *N* = 6 cells); sweep *r* = 0.9998 (*n* = 43 sweeps); Spearman *rho* = 0.9964; cell-cluster bias 95% CI [-0.11, -0.06] Ratio; Shapiro-Wilk *W* = 0.8102 (*p* = 6.00e-06) |
| p | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9993 (*p*_cell = 7.95e-07, *N* = 6 cells); sweep *r* = 0.9990 (*n* = 43 sweeps); Spearman *rho* = 0.9902; cell-cluster bias 95% CI [-0.27, -0.17] Ratio; Shapiro-Wilk *W* = 0.9034 (*p* = 0.0016) |
| q | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 0.9939 (*p*_cell = 5.64e-05, *N* = 6 cells); sweep *r* = 0.9889 (*n* = 43 sweeps); Spearman *rho* = 0.9476; cell-cluster bias 95% CI [-0.53, +2.61] mV; Shapiro-Wilk *W* = 0.9461 (*p* = 0.0432) |
| r | Normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson (*n* = 36) | cell-mean *r* = 0.9849 (*p*_cell = 0.0003, *N* = 6 cells); sweep *r* = 0.9846 (*n* = 36 sweeps); Spearman *rho* = 0.9192; cell-cluster bias 95% CI [-0.68, +3.04] mV; Shapiro-Wilk *W* = 0.9703 (*p* = 0.4337) |
| s | Small sample (*N* = 1, *n* = 4) | Cell-clustered Pearson (*N* = 1) + sweep Pearson (*n* = 4) | cell-mean *r* = N/A (*N* = 1 cell); sweep *r* = 0.9061 (*n* = 4 sweeps); Spearman *rho* = 0.4000; Shapiro-Wilk N/A |
| t | Normal paired differences | Cell-clustered Pearson (*N* = 5) + sweep Pearson (*n* = 20) | cell-mean *r* = 0.9101 (*p*_cell = 0.0319, *N* = 5 cells); sweep *r* = 0.7584 (*n* = 20 sweeps); Spearman *rho* = 0.6135; cell-cluster bias 95% CI [+0.15, +8.77] mV; Shapiro-Wilk *W* = 0.9133 (*p* = 0.0738) |
| u | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 43) | cell-mean *r* = 1.0000 (*p*_cell = 7.67e-10, *N* = 6 cells); sweep *r* = 1.0000 (*n* = 43 sweeps); Spearman *rho* = 0.9997; cell-cluster bias 95% CI [-0.14, +0.04] Hz; Shapiro-Wilk *W* = 0.2189 (*p* = 8.68e-14) |
| v | Zero-variance paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson (*n* = 43) | cell-mean *r* = 1.0000 (*p*_cell = 0.00e+00, *N* = 6 cells); sweep *r* = 1.0000 (*n* = 43 sweeps); Spearman *rho* = 1.0000; cell-cluster bias 95% CI [-0.00, +0.00] Hz; Shapiro-Wilk N/A (exact identity) |
| w | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 30) | cell-mean *r* = 1.0000 (*p*_cell = 1.16e-10, *N* = 6 cells); sweep *r* = 0.9999 (*n* = 30 sweeps); Spearman *rho* = 0.9991; cell-cluster bias 95% CI [-0.00, +0.00] Ratio; Shapiro-Wilk *W* = 0.2343 (*p* = 2.05e-11) |
| x | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 28) | cell-mean *r* = 0.9705 (*p*_cell = 0.0013, *N* = 6 cells); sweep *r* = 0.8215 (*n* = 28 sweeps); Spearman *rho* = 0.8084; cell-cluster bias 95% CI [+0.00, +0.02] Ratio; Shapiro-Wilk *W* = 0.8261 (*p* = 0.0003) |
| y | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 34) | cell-mean *r* = 0.9999 (*p*_cell = 1.46e-08, *N* = 6 cells); sweep *r* = 0.9997 (*n* = 34 sweeps); Spearman *rho* = 0.9976; cell-cluster bias 95% CI [-0.03, +0.04] mV; Shapiro-Wilk *W* = 0.9189 (*p* = 0.0150) |
| z | Normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson (*n* = 34) | cell-mean *r* = 1.0000 (*p*_cell = 3.91e-13, *N* = 6 cells); sweep *r* = 1.0000 (*n* = 34 sweeps); Spearman *rho* = 0.9997; cell-cluster bias 95% CI [-0.00, +0.00] mV; Shapiro-Wilk *W* = 0.9696 (*p* = 0.4497) |
| aa | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 34) | cell-mean *r* = 1.0000 (*p*_cell = 2.17e-09, *N* = 6 cells); sweep *r* = 0.9999 (*n* = 34 sweeps); Spearman *rho* = 0.9994; cell-cluster bias 95% CI [-0.48, +0.76] MOhm; Shapiro-Wilk *W* = 0.9103 (*p* = 0.0087) |
| ab | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 34) | cell-mean *r* = 0.9804 (*p*_cell = 0.0006, *N* = 6 cells); sweep *r* = 0.9809 (*n* = 34 sweeps); Spearman *rho* = 0.9872; cell-cluster bias 95% CI [-24.26, +0.81] MOhm; Shapiro-Wilk *W* = 0.7745 (*p* = 8.53e-06) |
| ac | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 34) | cell-mean *r* = 0.9903 (*p*_cell = 0.0001, *N* = 6 cells); sweep *r* = 0.9861 (*n* = 34 sweeps); Spearman *rho* = 0.9737; cell-cluster bias 95% CI [-2.39, -0.09] ms; Shapiro-Wilk *W* = 0.9059 (*p* = 0.0066) |
| ad | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 34) | cell-mean *r* = 0.9902 (*p*_cell = 0.0001, *N* = 6 cells); sweep *r* = 0.9873 (*n* = 34 sweeps); Spearman *rho* = 0.9948; cell-cluster bias 95% CI [-1.79, +0.60] ms; Shapiro-Wilk *W* = 0.6481 (*p* = 8.62e-08) |
| ae | Non-normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson/Spearman (*n* = 34) | cell-mean *r* = 0.9986 (*p*_cell = 2.95e-06, *N* = 6 cells); sweep *r* = 0.9961 (*n* = 34 sweeps); Spearman *rho* = 0.9786; cell-cluster bias 95% CI [-1.27, -0.50] %; Shapiro-Wilk *W* = 0.8277 (*p* = 9.22e-05) |
| af | Normal paired differences | Cell-clustered Pearson (*N* = 6) + sweep Pearson (*n* = 34) | cell-mean *r* = 0.9996 (*p*_cell = 2.84e-07, *N* = 6 cells); sweep *r* = 0.9969 (*n* = 34 sweeps); Spearman *rho* = 0.9587; cell-cluster bias 95% CI [-0.03, +0.43] %; Shapiro-Wilk *W* = 0.9734 (*p* = 0.5601) |

<!-- TABLES_END -->

![Figure 2](figures/figure_02.png)

## Biological Use-Case Demonstration 
Beyond standalone mathematical validation, SynaptiPy offers immediate utility for experimental workflows (Figure 3). End-to-end benchmarking indicates that the software maintains stable execution times even as recording complexity scales. In headless batch mode, core spike detection completes in approximately 68.5 ms per multi-sweep recording, allowing high-throughput processing across multiple CPU cores (Figure 3A). Furthermore, under software rendering, the full end-to-end application loop remains responsive, ranging from 14 to 18 ms for 10 to 20 overlaid trials (Figure 3C).

![Figure 3](figures/figure_03.png)

# Discussion
Within the current landscape of intracellular electrophysiology software, SynaptiPy provides a unified analytical utility explicitly tailored to experimental workflows. It is not intended to replace the deep, highly specialized functionality of established suites such as **Neuromatic** or **EasyElectrophysiology**, but rather to serve as a complementary bridge to the Python ecosystem.

While software packages like **Clampfit** and **Axograph** remain robust industry standards, their proprietary formats and platform dependencies can create friction in multi-lab collaborations spanning macOS and Linux. By combining the interactive GUI experience of tools like **Stimfit** with a pure Python backend, SynaptiPy allows researchers to sync their analysis protocols using a universal standard (Table 3).

**Table 3: Feature comparison of SynaptiPy against prominent electrophysiology tools.**

| Feature | SynaptiPy | Clampfit | Stimfit | Neuromatic (Igor) | EasyElectrophysiology |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Interactive GUI** | Yes | Yes | Yes | Yes | Yes |
| **Batch Engine** | Yes (Python) | Limited | Yes (Python/C++) | Yes (Igor Pro) | Limited |
| **Multi-Format Loading** | Yes | No | Yes | Limited | Yes |
| **OS Compatibility** | Win, macOS, Linux | Win | Win, macOS, Linux | Win, macOS | Win, macOS, Linux |

**Limitations**: SynaptiPy currently focuses exclusively on *in vitro* patch-clamp and optogenetic datasets. It does not implement clustering or spike-train heuristics for *in vivo* extracellular multi-electrode arrays (MEAs), a domain already expertly served by broader Python ecosystem libraries such as **Elephant** and **Pynapple**. The open-source community is actively invited to leverage the decoupled `@AnalysisRegistry` to expand these functionalities.

# References

Bean BP (2007) The action potential in mammalian central neurons. *Nat Rev Neurosci* 8:451-465. doi:10.1038/nrn2148

Clements JD, Bekkers JM (1997) Detection of spontaneous synaptic events with an optimally scaled template. *Biophys J* 73:220-229. doi:10.1016/S0006-3495(97)78062-7

Colquhoun D, Sigworth FJ (1995) Fitting and statistical analysis of single-channel records. In: *Single-Channel Recording* (Sakmann B, Neher E, eds), 2nd ed, pp483-587. New York: Springer. doi:10.1007/978-1-4419-1229-9_19

Dempster J (1997) A new version of the Strathclyde Electrophysiology software package running within the Microsoft Windows environment. *J Physiol* 504:P57-P57.

Garcia S, Guarino D, Jaillet F, Jennings TR, Pröpper R, Rautenberg PL, Rodgers C, Sobolev A, Wachtler T, Yger P, Davison AP (2014) Neo: an object model for handling electrophysiology data in multiple formats. *Front Neuroinform* 8:10. doi:10.3389/fninf.2014.00010

Gouwens NW et al. (2019) Classification of electrophysiological and morphological neuron types in the mouse visual cortex. *Nat Neurosci* 22:1182-1195. doi:10.1038/s41593-019-0417-0

Guzman SJ, Schlögl A, Schmidt-Hieber C (2014) Stimfit: quantifying electrophysiological data with Python. *Front Neuroinform* 8:16. doi:10.3389/fninf.2014.00016

Hamill OP, Marty A, Neher E, Sakmann B, Sigworth FJ (1981) Improved patch-clamp techniques for high-resolution current recording from cells and cell-free membrane patches. *Pflugers Arch* 391:85-100. doi:10.1007/BF00656997

Hampel FR (1974) The influence curve and its role in robust estimation. *J Am Stat Assoc* 69:383-393. doi:10.1080/01621459.1974.10482962

Harris CR, Millman KJ, van der Walt SJ, Gommers R, Virtanen P, Cournapeau D, Wieser E, Taylor J, Berg S, Smith NJ, Kern R, Picus M, Hoyer S, van Kerkwijk MH, Brett M, Haldane A, del Río JF, Wiebe M, Peterson P, Gérard-Marchant P, Sheppard K, Reddy T, Weckesser W, Abbasi H, Gohlke C, Oliphant TE (2020) Array programming with NumPy. *Nature* 585:357-362. doi:10.1038/s41586-020-2649-2

Hodgkin AL, Huxley AF (1952) A quantitative description of membrane current and its application to conduction and excitation in nerve. *J Physiol* 117:500-544. doi:10.1113/jphysiol.1952.sp004764

Hu M, Jiang X (2022) PatchView: a Python package for patch-clamp data analysis and visualization. *J Open Source Softw* 7:4706. doi:10.21105/joss.04706

Jenerick H (1963) Phase plane trajectories of the muscle spike potential. *Biophys J* 3:363-377. doi:10.1016/S0006-3495(63)86827-7

Mandge D, Tuncel A, Jaquier A, Kilic I, Damart T, Markram H, Van Geit W, Ranjan R (2026) eFEL: electrophysiology feature extraction library. *Bioinformatics* 42:btag328. doi:10.1093/bioinformatics/btag328

McKinney W (2010) Data structures for statistical computing in Python. In: Proceedings of the 9th Python in Science Conference, pp56-61. doi:10.25080/Majora-92bf1922-00a

Rall W (1969) Time constants and electrotonic length of membrane cylinders and neurons. *Biophys J* 9:1483-1508. doi:10.1016/S0006-3495(69)86467-2

Robinson RB, Siegelbaum SA (2003) Hyperpolarization-activated cation currents: from molecules to physiological function. *Annu Rev Physiol* 65:453-480. doi:10.1146/annurev.physiol.65.092101.142734

Rothman JS, Silver RA (2018) NeuroMatic: an integrated open-source software toolkit for acquisition, analysis and simulation of electrophysiological data. *Front Neuroinform* 12:14. doi:10.3389/fninf.2018.00014

Rubel O et al. (2022) The Neurodata Without Borders ecosystem for neurophysiological data science. *eLife* 11:e78362. doi:10.7554/eLife.78362

Taylor AL (2012) What we talk about when we talk about capacitance measured with the voltage-clamp step method. *J Comput Neurosci* 32:167-175. doi:10.1007/s10827-011-0346-8

Thanawala MS, Regehr WG (2013) Presynaptic calcium influx controls neurotransmitter release in part by regulating the effective size of the readily releasable pool. *J Neurosci* 33:4625-4633. doi:10.1523/JNEUROSCI.4031-12.2013

Virtanen P, Gommers R, Oliphant TE, Haberland M, Reddy T, Cournapeau D, Burovski E, Peterson P, Weckesser W, Bright J, van der Walt SJ, Brett M, Wilson J, Millman KJ, Mayorov N, Nelson ARJ, Jones E, Kern R, Larson E, Carey CJ, Polat İ, Feng Y, Moore EW, VanderPlas J, Laxalde D, Perktold J, Cimrman R, Henriksen I, Quintero EA, Harris CR, Archibald AM, Ribeiro AH, Pedregosa F, van Mulbregt P (2020) SciPy 1.0: fundamental algorithms for scientific computing in Python. *Nat Methods* 17:261-272. doi:10.1038/s41592-019-0686-2

Widmann A, Schröger E, Maess B (2015) Digital filter design for electrophysiological data: a practical approach. *J Neurosci Methods* 250:34-46. doi:10.1016/j.jneumeth.2014.08.002

Zucker RS, Regehr WG (2002) Short-term synaptic plasticity. *Annu Rev Physiol* 64:355-405. doi:10.1146/annurev.physiol.64.092501.114547

# Figure Legends

**Figure 1.** SynaptiPy architectural workflow and graphical user interface. **(A)** Vector schematic of recording import, visual parameter selection, shared analysis routines (built-in and plugin), and CSV/NWB export. The traces and table entries in A are illustrative. The same parameter set and analysis functions serve interactive inspection and headless batch processing. **(B)** The Data Explorer interface, enabling hierarchical file navigation and interactive inspection of raw electrophysiological sweeps. **(C)** The Analysis Pipeline Builder, configuring modular analysis workflows for intrinsic and active properties. **(D)** The Data Exporter module for consolidating and exporting batch results.

**Figure 2.** Algorithmic parity against established computational benchmarks. **(A-D)** Scatter plots comparing SynaptiPy feature extractions against eFEL (blue circles) and IPFX (red squares) for core action potential metrics: Peak Voltage (A), Half-Width (B), Maximum dV/dt (C), and Minimum dV/dt (D). Black triangles represent SynaptiPy plotted against itself to define the unity line of perfect agreement. Pearson correlation coefficients ($r$) and mean biases are provided in each panel.

**Figure 3.** Computational scaling and UI rendering benchmarks. **(A, B)** Multi-core scaling efficiency of the `BatchAnalysisEngine`, resolving execution times into active compute (blue bars) versus I/O overhead (grey bars) for a lightweight spike detection task (A) and a CPU-bound event detection task (B). **(C, D)** Rendering latency as a function of overlaid experimental sweeps. Latency is compared between the raw `pyqtgraph` rendering layer (black circles) and the full end-to-end application GUI loop (blue squares) under both software (C) and OpenGL-accelerated (D) modes. The 16.6 ms latency threshold required to maintain 60 FPS interactivity is indicated by the horizontal dashed line.

# Extended Data Legends

**Extended Data 1.** SynaptiPy source code (ZIP archive). The complete source code for the SynaptiPy software package, including all analysis modules, GUI components, plugin architecture, and batch processing engine.
