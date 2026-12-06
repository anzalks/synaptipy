**Table 2-1: Statistical summary of SynaptiPy AP extraction vs. eFEL and IPFX benchmarks (Allen Dataset, per-sweep means).**

| Metric | SynaptiPy vs IPFX Pearson *r* | Mean bias vs IPFX | LoA vs IPFX | SynaptiPy vs eFEL Pearson *r* | Mean bias vs eFEL | LoA vs eFEL |
|--------|-------------------------------|-------------------|-------------|-------------------------------|-------------------|-------------|
| AP peak voltage (mV) | 0.9975 (*p* = 7.80e-49, *n* = 43)<sup>a</sup> | +0.020 mV | [-1.00, +1.04] mV | 0.9991 (*p* = 3.73e-58, *n* = 43)<sup>b</sup> | -0.014 mV | [-0.62, +0.59] mV |
| AP threshold (mV) | 0.9797 (*p* = 3.04e-30, *n* = 43)<sup>c</sup> | +0.182 mV | [-0.69, +1.05] mV | 0.9814 (*p* = 5.24e-31, *n* = 43)<sup>d</sup> | -0.418 mV | [-1.23, +0.40] mV |
| AP amplitude (mV) | 0.9983 (*p* = 2.85e-52, *n* = 43)<sup>e</sup> | -0.162 mV | [-1.07, +0.75] mV | 0.9998 (*p* = 4.58e-70, *n* = 43)<sup>f</sup> | +0.388 mV | [+0.05, +0.73] mV |
| AP half-width (ms) | 0.9879 (*p* = 8.16e-35, *n* = 43)<sup>g</sup> | -0.094 ms | [-0.18, -0.00] ms | 0.9995 (*p* = 5.02e-63, *n* = 43)<sup>h</sup> | +0.002 ms | [-0.01, +0.02] ms |
| Max dV/dt (V/s) | 0.9946 (*p* = 6.77e-42, *n* = 43)<sup>i</sup> | -9.436 V/s | [-22.07, +3.20] V/s | 0.9829 (*p* = 9.71e-32, *n* = 43)<sup>j</sup> | -37.288 V/s | [-77.53, +2.95] V/s |
| Min dV/dt (V/s) | 0.9981 (*p* = 4.55e-51, *n* = 43)<sup>k</sup> | -0.496 V/s | [-12.53, +11.54] V/s | 0.9980 (*p* = 5.12e-51, *n* = 43)<sup>l</sup> | +2.877 V/s | [-11.59, +17.34] V/s |
| AP Delay (Time to first spike) (ms) | 1.0000 (*p* = 0.00e+00, *n* = 43)<sup>m</sup> | -0.000 ms | [-0.00, +0.00] ms | 1.0000 (*p* = 1.51e-153, *n* = 43)<sup>n</sup> | -0.002 ms | [-0.01, +0.01] ms |
| Upstroke/Downstroke Ratio | 0.9998 (*p* = 1.56e-70, *n* = 43)<sup>o</sup> | -0.083 Ratio | [-0.14, -0.02] Ratio | 0.9990 (*p* = 4.50e-57, *n* = 43)<sup>p</sup> | -0.220 Ratio | [-0.32, -0.12] Ratio |
| Fast AHP depth (mV) | 0.9889 (*p* = 1.32e-35, *n* = 43)<sup>q</sup> | +0.907 mV | [-2.55, +4.37] mV | 0.9846 (*p* = 2.34e-27, *n* = 36)<sup>r</sup> | +1.083 mV | [-2.69, +4.85] mV |
| ADP amplitude (mV) | 0.9061 (*p* = 0.0939, *n* = 4)<sup>s</sup> | -0.110 mV | [-0.25, +0.03] mV | 0.7584 (*p* = 0.0001, *n* = 20)<sup>t</sup> | +5.048 mV | [-8.16, +18.25] mV |
| Mean Firing Frequency (Hz) | 1.0000 (*p* = 6.93e-92, *n* = 43)<sup>u</sup> | -0.047 Hz | [-0.46, +0.37] Hz | 0.4501 (*p* = 0.0025, *n* = 43)<sup>v</sup> | -22.496 Hz | [-111.15, +66.16] Hz |
| Spike Frequency Adaptation | 0.9999 (*p* = 1.97e-52, *n* = 30)<sup>w</sup> | -0.000 Ratio | [-0.00, +0.00] Ratio | 0.8215 (*p* = 8.43e-08, *n* = 28)<sup>x</sup> | +0.012 Ratio | [-0.02, +0.04] Ratio |

*All correlations are Pearson's r (two-sided) with exact *p*-values and valid pair counts reported across *n* = 43 sweeps nested within *N* = 6 independent cells (cell-clustered mean correlations and non-parametric Spearman *rho* are reported in the Statistical Table). Bias = mean signed difference (SynaptiPy minus benchmark, per-sweep means). LoA = 95% Bland-Altman limits of agreement. SynaptiPy: BatchAnalysisEngine spike_detection (dV/dt threshold 20 V/s, refractory 2 ms). eFEL: BlueBrain eFEL at native sampling interval. IPFX: Allen IPFX SpikeFeatureExtractor, 9.9 kHz Bessel filter. Superscript letters refer to the statistical table. N/A = no direct benchmark equivalent.*

**Table 2-2: Subthreshold passive properties benchmark on hyperpolarizing steps (Allen Dataset).**

| Metric | Valid *N* (eFEL / IPFX) | SynaptiPy vs eFEL Pearson *r* | Mean bias vs eFEL | LoA vs eFEL | SynaptiPy vs IPFX Pearson *r* | Mean bias vs IPFX | LoA vs IPFX |
|--------|-------------------------|-------------------------------|-------------------|-------------|-------------------------------|-------------------|-------------|
| Resting Membrane Potential (mV) | 34 | 0.9997 (*p* = 3.38e-52)<sup>y</sup> | +0.010 mV | [-0.10, +0.12] mV | 1.0000 (*p* = 3.76e-91)<sup>z</sup> | -0.001 mV | [-0.01, +0.01] mV |
| Input Resistance - Steady-State (MOhm) | 34 | 0.9985 (*p* = 4.11e-42)<sup>aa</sup> | -1.232 MOhm | [-8.01, +5.55] MOhm | 0.9777 (*p* = 2.97e-23)<sup>ab</sup> | -14.390 MOhm | [-38.71, +9.93] MOhm |
| Input Resistance - Peak (MOhm) | 34 | 0.9988 (*p* = 1.34e-43)<sup>ac</sup> | +4.203 MOhm | [-1.88, +10.28] MOhm | 0.9809 (*p* = 2.56e-24)<sup>ad</sup> | -10.337 MOhm | [-32.61, +11.93] MOhm |
| Membrane Time Constant (ms) | 34 | 0.9861 (*p* = 1.64e-26)<sup>ae</sup> | -1.053 ms | [-4.43, +2.32] ms | 0.9873 (*p* = 3.62e-27)<sup>af</sup> | -0.496 ms | [-3.47, +2.48] ms |
| Sag Percentage (%) | 34 | 0.9961 (*p* = 2.60e-35)<sup>ag</sup> | -0.848 % | [-2.00, +0.30] % | 0.9969 (*p* = 6.01e-37)<sup>ah</sup> | +0.217 % | [-0.79, +1.23] % |

*All correlations are Pearson's r (two-sided) with exact *p*-values reported across sweeps from *N* = 6 independent cells (cell-clustered mean correlations and Spearman *rho* are reported in the Statistical Table). LoA = 95% Bland-Altman limits of agreement (mean +/- 1.96 SD of sweep-level differences). Steady-State Rin uses the terminal step steady-state deflection; Peak Rin uses maximum hyperpolarizing deflection. Superscript letters refer to the statistical table. N/A = no direct benchmark equivalent.*


**Statistical Table**

| | Data structure | Type of test | Statistical value |
|---|---|---|---|
| a | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9975 (*p* = 7.80e-49); Spearman *rho* = 0.9998 (*p* = 8.59e-74); Shapiro-Wilk *W* = 0.2778 (*p* = 2.96e-13); cell-mean *r* = 1.0000 |
| b | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9991 (*p* = 3.73e-58); Spearman *rho* = 1.0000 (*p* = 3.90e-86); Shapiro-Wilk *W* = 0.2396 (*p* = 1.33e-13); cell-mean *r* = 0.9999 |
| c | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9797 (*p* = 3.04e-30); Spearman *rho* = 0.9547 (*p* = 3.39e-23); Shapiro-Wilk *W* = 0.5057 (*p* = 7.74e-11); cell-mean *r* = 0.9962 |
| d | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9814 (*p* = 5.24e-31); Spearman *rho* = 0.9597 (*p* = 3.26e-24); Shapiro-Wilk *W* = 0.3088 (*p* = 5.84e-13); cell-mean *r* = 0.9991 |
| e | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9983 (*p* = 2.85e-52); Spearman *rho* = 0.9947 (*p* = 3.68e-42); Shapiro-Wilk *W* = 0.5384 (*p* = 1.98e-10); cell-mean *r* = 0.9997 |
| f | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9998 (*p* = 4.58e-70); Spearman *rho* = 0.9986 (*p* = 3.09e-54); Shapiro-Wilk *W* = 0.8412 (*p* = 3.16e-05); cell-mean *r* = 1.0000 |
| g | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9879 (*p* = 8.16e-35); Spearman *rho* = 0.9833 (*p* = 5.96e-32); Shapiro-Wilk *W* = 0.8335 (*p* = 2.06e-05); cell-mean *r* = 0.9880 |
| h | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9995 (*p* = 5.02e-63); Spearman *rho* = 0.9975 (*p* = 7.69e-49); Shapiro-Wilk *W* = 0.7110 (*p* = 6.97e-08); cell-mean *r* = 0.9999 |
| i | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9946 (*p* = 6.77e-42); Spearman *rho* = 0.9890 (*p* = 1.22e-35); Shapiro-Wilk *W* = 0.8066 (*p* = 5.00e-06); cell-mean *r* = 0.9964 |
| j | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9829 (*p* = 9.71e-32); Spearman *rho* = 0.9819 (*p* = 3.04e-31); Shapiro-Wilk *W* = 0.8287 (*p* = 1.58e-05); cell-mean *r* = 0.9781 |
| k | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9981 (*p* = 4.55e-51); Spearman *rho* = 0.9881 (*p* = 6.12e-35); Shapiro-Wilk *W* = 0.2472 (*p* = 1.55e-13); cell-mean *r* = 0.9999 |
| l | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9980 (*p* = 5.12e-51); Spearman *rho* = 0.9881 (*p* = 6.12e-35); Shapiro-Wilk *W* = 0.5290 (*p* = 1.50e-10); cell-mean *r* = 0.9998 |
| m | Zero-variance paired differences | Pearson correlation (two-sided, *n* = 43 sweeps) | *r* = 1.0000 (*p* = 0.00e+00); Spearman *rho* = 1.0000 (*p* = 0.00e+00); Shapiro-Wilk N/A (exact identity); cell-mean *r* = 1.0000 |
| n | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 1.0000 (*p* = 1.51e-153); Spearman *rho* = 1.0000 (*p* = 0.00e+00); Shapiro-Wilk *W* = 0.8358 (*p* = 2.34e-05); cell-mean *r* = 1.0000 |
| o | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9998 (*p* = 1.56e-70); Spearman *rho* = 0.9964 (*p* = 1.63e-45); Shapiro-Wilk *W* = 0.8102 (*p* = 6.00e-06); cell-mean *r* = 0.9999 |
| p | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9990 (*p* = 4.50e-57); Spearman *rho* = 0.9902 (*p* = 1.14e-36); Shapiro-Wilk *W* = 0.9034 (*p* = 0.0016); cell-mean *r* = 0.9993 |
| q | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.9889 (*p* = 1.32e-35); Spearman *rho* = 0.9476 (*p* = 6.26e-22); Shapiro-Wilk *W* = 0.9461 (*p* = 0.0432); cell-mean *r* = 0.9939 |
| r | Normal paired differences | Pearson correlation (two-sided, *n* = 36 sweeps) | *r* = 0.9846 (*p* = 2.34e-27); Spearman *rho* = 0.9192 (*p* = 2.56e-15); Shapiro-Wilk *W* = 0.9703 (*p* = 0.4337); cell-mean *r* = 0.9799 |
| s | Small sample (*n* < 8) | Pearson correlation (two-sided, *n* = 4 sweeps) | *r* = 0.9061 (*p* = 0.0939); Spearman *rho* = 0.4000 (*p* = 0.6000); Shapiro-Wilk N/A |
| t | Normal paired differences | Pearson correlation (two-sided, *n* = 20 sweeps) | *r* = 0.7584 (*p* = 0.0001); Spearman *rho* = 0.6135 (*p* = 0.0040); Shapiro-Wilk *W* = 0.9133 (*p* = 0.0738); cell-mean *r* = 0.9188 |
| u | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 1.0000 (*p* = 6.93e-92); Spearman *rho* = 0.9997 (*p* = 1.37e-67); Shapiro-Wilk *W* = 0.2189 (*p* = 8.68e-14); cell-mean *r* = 1.0000 |
| v | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 43 sweeps) | *r* = 0.4501 (*p* = 0.0025); Spearman *rho* = 0.4187 (*p* = 0.0052); Shapiro-Wilk *W* = 0.5265 (*p* = 1.40e-10); cell-mean *r* = 0.9373 |
| w | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 30 sweeps) | *r* = 0.9999 (*p* = 1.97e-52); Spearman *rho* = 0.9991 (*p* = 4.76e-40); Shapiro-Wilk *W* = 0.2343 (*p* = 2.05e-11); cell-mean *r* = 1.0000 |
| x | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 28 sweeps) | *r* = 0.8215 (*p* = 8.43e-08); Spearman *rho* = 0.8084 (*p* = 1.95e-07); Shapiro-Wilk *W* = 0.8261 (*p* = 0.0003); cell-mean *r* = 0.8755 |
| y | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9997 (*p* = 3.38e-52); Spearman *rho* = 0.9976 (*p* = 1.47e-38); Shapiro-Wilk *W* = 0.9189 (*p* = 0.0150); cell-mean *r* = 0.9999 |
| z | Normal paired differences | Pearson correlation (two-sided, *n* = 34 sweeps) | *r* = 1.0000 (*p* = 3.76e-91); Spearman *rho* = 0.9997 (*p* = 5.29e-53); Shapiro-Wilk *W* = 0.9696 (*p* = 0.4497); cell-mean *r* = 1.0000 |
| aa | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9985 (*p* = 4.11e-42); Spearman *rho* = 0.9972 (*p* = 9.63e-38); Shapiro-Wilk *W* = 0.7639 (*p* = 5.51e-06); cell-mean *r* = 0.9999 |
| ab | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9777 (*p* = 2.97e-23); Spearman *rho* = 0.9844 (*p* = 9.94e-26); Shapiro-Wilk *W* = 0.8092 (*p* = 3.87e-05); cell-mean *r* = 0.9786 |
| ac | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9988 (*p* = 1.34e-43); Spearman *rho* = 0.9979 (*p* = 1.74e-39); Shapiro-Wilk *W* = 0.8716 (*p* = 0.0009); cell-mean *r* = 0.9999 |
| ad | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9809 (*p* = 2.56e-24); Spearman *rho* = 0.9872 (*p* = 4.54e-27); Shapiro-Wilk *W* = 0.7745 (*p* = 8.53e-06); cell-mean *r* = 0.9804 |
| ae | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9861 (*p* = 1.64e-26); Spearman *rho* = 0.9737 (*p* = 3.94e-22); Shapiro-Wilk *W* = 0.9059 (*p* = 0.0066); cell-mean *r* = 0.9903 |
| af | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9873 (*p* = 3.62e-27); Spearman *rho* = 0.9948 (*p* = 2.49e-33); Shapiro-Wilk *W* = 0.6481 (*p* = 8.62e-08); cell-mean *r* = 0.9902 |
| ag | Non-normal paired differences | Pearson + Spearman correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9961 (*p* = 2.60e-35); Spearman *rho* = 0.9786 (*p* = 1.51e-23); Shapiro-Wilk *W* = 0.8277 (*p* = 9.22e-05); cell-mean *r* = 0.9986 |
| ah | Normal paired differences | Pearson correlation (two-sided, *n* = 34 sweeps) | *r* = 0.9969 (*p* = 6.01e-37); Spearman *rho* = 0.9587 (*p* = 4.81e-19); Shapiro-Wilk *W* = 0.9734 (*p* = 0.5601); cell-mean *r* = 0.9996 |

