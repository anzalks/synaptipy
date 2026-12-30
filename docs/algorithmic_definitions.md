# Algorithmic Definitions

This page provides formal mathematical definitions for all metrics computed by
Synaptipy's analysis modules. Every formula below corresponds directly to the
implementation in `src/synaptipy/core/analysis/`. Parameter names in the
equations match the variable names in the source code.

---

## Scope and Validated Conditions

All default parameter values in Synaptipy are calibrated for and validated
against the following experimental conditions:

| Parameter | Validated Range |
|-----------|----------------|
| Preparation | Acute brain slices, dissociated cultures, *in vitro* cellular recordings |
| Species | Mammalian (mouse, rat); configurable for invertebrate and ectothermic preparations |
| Cell types | Cortical/hippocampal pyramidal neurons, fast-spiking and regular-spiking interneurons |
| Recording mode | Whole-cell patch-clamp (current-clamp, voltage-clamp) |
| Temperature | Physiological mammalian bath temperature (32-37 degC; benchmarked at 34 +/- 1 degC); adjustable for room-temperature (18-25 degC) and invertebrate recordings |
| Sampling rate | 10-200 kHz (intracellular electrophysiology); < 100 Hz supported for 1-D optical/generic time series |
| Holding potential | -60 to -80 mV (current-clamp) |

**Users working with room-temperature, invertebrate, or non-standard preparations**
(e.g., *Drosophila*, *C. elegans*, *Aplysia*, crustacean STG, unheated slices at
18-25 degC, or cardiac myocytes) can adjust kinetic windows directly in the GUI
or batch JSON configuration:

- Room-temperature (18-25 degC) and invertebrate recordings exhibit slower ion-channel
  kinetics ($Q_{10} \approx 2\text{-}3\times$ per 10 degC) and may benefit from
  widening `fahp_start_ms`/`fahp_end_ms` (default 1.0-5.0 ms) and
  `mahp_start_ms`/`mahp_end_ms` (default 10.0-50.0 ms) or lowering `dvdt_threshold`
  (default 20 V/s) and `dvdt_artifact_ceiling_vs` (default 1000 V/s)
- Slow-spiking cells (e.g., dopaminergic neurons) may use lower `dvdt_threshold`
  (10 V/s) and wider AHP windows
- Uniformly sampled 1-D optical or generic time series (`dF/F`, `ΔF/F`, `%`, `a.u.`)
  imported from `.csv`, `.tsv`, or NWB `ophys` `RoiResponseSeries` / `TimeSeries`
  containers are accepted at frame rates below 100 Hz (whereas electrical `mV`/`pA`
  channels enforce the `< 100 Hz` kHz-unit safety check unless explicitly overridden)

---

## 1. Baseline / Resting Membrane Potential (RMP)

**Module:** `passive_properties.py` | **Registry name:** `rmp_analysis`

$$
V_{\text{RMP}} = \frac{1}{N} \sum_{i \in \mathcal{W}} V_i
$$

where $\mathcal{W} = \{ i : t_{\text{start}} \le t_i \le t_{\text{end}} \}$ is
the set of sample indices within the baseline window (after optional
`rs_artifact_blanking_ms` offset and per-sweep `ljp_correction_mv` subtraction
$V_{\text{true}} = V_{\text{recorded}} - \text{LJP}$).

**Baseline standard deviation:**

$$
\sigma_{\text{RMP}} = \sqrt{ \frac{1}{N} \sum_{i \in \mathcal{W}} (V_i - V_{\text{RMP}})^2 }
$$

**Single-sweep baseline drift** (`RmpResult.drift`) is the slope $\beta_1$ of
the ordinary least-squares linear fit $V_i = \beta_0 + \beta_1 \, t_i + \varepsilon_i$
over $\mathcal{W}$ (`numpy.polyfit(..., 1)`), reported in mV/s. To prevent
high-frequency electronic noise from inflating the slope estimate, the voltage
slice is pre-smoothed with a **uniform moving average** of width
$w_{50} = \min\!\bigl(\max(3, \lfloor N/3 \rfloor),\; \max(3, \operatorname{round}(50\,\text{ms} / \Delta t))\bigr)$
samples using valid-mode convolution:

$$
\tilde{V}_i = \frac{1}{w_{50}} \sum_{k=0}^{w_{50}-1} V_{i+k},
\quad i = 0,\ldots, N - w_{50}
$$

Across multi-trial recordings, `run_rmp_analysis_wrapper` also fits OLS slope
across valid per-sweep RMP values to report `rmp_drift_rate_mv_per_sweep`.

**Auto-detect baseline** (`find_stable_baseline`) selects the window
$\mathcal{W}^*$ that minimises the sliding-window variance while rejecting
saturated/clipped rails ($\operatorname{Var} \le 10^{-15}$ far from the trace
median):

$$
\mathcal{W}^* = \arg\min_{\mathcal{W}_k}
 \operatorname{Var}\!\bigl(V_{i \in \mathcal{W}_k}\bigr)
$$

where $\mathcal{W}_k$ slides in steps of `step_duration_s` with width
`window_duration_s`.

---

## 2. Input Resistance ($R_{\text{in}}$)

**Module:** `passive_properties.py` | **Registry name:** `rin_analysis`

$$
R_{\text{in}} \;(\text{M}\Omega) = \frac{|\Delta V|}{|\Delta I_{\text{nA}}|}
$$

where

$$
\Delta V = \bar{V}_{\text{response}} - \bar{V}_{\text{baseline}},
\qquad
\Delta I_{\text{nA}} = \frac{|I_{\text{step}} \;(\text{pA})|}{1000}
$$

and $\bar{V}$ denotes the arithmetic mean over the respective time window.

**Conductance:**

$$
G \;(\mu\text{S}) = \frac{1}{R_{\text{in}} \;(\text{M}\Omega)}
$$

### 2.1 Series-Resistance Artifact Blanking

An uncompensated bridge balance produces an instantaneous voltage jump at
stimulus onset. To prevent this $R_s$ artifact from inflating $\Delta V$, the
first `rs_artifact_blanking_ms` milliseconds (default `0.5 ms`) of the response
window are excluded from all voltage measurements:

$$
\mathcal{W}_{\text{resp}}^{\text{blanked}} =
 \{ i : t_{\text{resp,start}} + t_{\text{blank}} \le t_i < t_{\text{resp,end}} \}
$$

where $t_{\text{blank}} = \texttt{rs\_artifact\_blanking\_ms} \times 10^{-3}$.

### 2.2 Peak $R_{\text{in}}$ and Steady-State $R_{\text{in}}$ ($I_h$ separation)

*(HCN channel physiology and $I_h$ current: Robinson & Siegelbaum, 2003.)*

Cells expressing HCN channels ($I_h$) exhibit a voltage sag during sustained
hyperpolarisation: the voltage first reaches a maximum deflection (Peak) and
then partially recovers toward a smaller steady-state deflection.

**Peak $R_{\text{in}}$** (`rin_peak_mohm`) uses the sample of maximum absolute
voltage deflection within the blanked response window:

$$
V_{\text{peak}} = V\!\left[\arg\max_{i \in \mathcal{W}_{\text{resp}}^{\text{blanked}}} |V_i - \bar{V}_{\text{baseline}}|\right],
\qquad
R_{\text{in,peak}} = \frac{|V_{\text{peak}} - \bar{V}_{\text{baseline}}|}{|\Delta I_{\text{nA}}|}
$$

**Steady-State $R_{\text{in}}$** (`rin_steady_state_mohm`) uses the mean voltage
over the **last 20%** of $\mathcal{W}_{\text{resp}}^{\text{blanked}}$,
reflecting the membrane resistance after $I_h$ sag settles:

$$
R_{\text{in,ss}} = \frac{|\bar{V}_{\text{last 20\%}} - \bar{V}_{\text{baseline}}|}{|\Delta I_{\text{nA}}|}
$$

> **Windowing note:** To extract both `rin_peak_mohm` and `rin_steady_state_mohm`
> from a single call, `response_window` should span the full current-injection
> step $[t_{\text{stim,start}}, t_{\text{stim,end}}]$ so the early $I_h$ sag
> trough (after `rs_artifact_blanking_ms`) and the terminal 20% steady-state
> plateau are both contained within $\mathcal{W}_{\text{resp}}^{\text{blanked}}$.

---

## 3. Membrane Time Constant ($\tau$)

**Module:** `passive_properties.py` | **Registry name:** `tau_analysis`

### 3.1 Fit window, sag truncation, and initial-guess estimation

1. **Artifact blanking:** Fitting starts at
   $t_0 = \texttt{stim\_start\_time} + \texttt{artifact\_blanking\_ms} \times 10^{-3}$
   (default blanking `0.5 ms`) and extends to $\texttt{stim\_start\_time} + \texttt{fit\_duration}$.
2. **Dynamic sag-peak truncation:** If the voltage extremum within the fit
   window ($\arg\max V$ for depolarising steps where $V_{\text{end}} > V_0$, or
   $\arg\min V$ for hyperpolarising steps) occurs strictly inside the window
   ($2 < i_{\text{peak}} < N_{\text{fit}} - 1$) and leaves at least 3 samples,
   the fit window is truncated at $i_{\text{peak}}$ so post-peak $I_h$ sag
   rebound does not bias the passive charging time constant.
3. **Deterministic log-linear OLS initial seed:** Using $\hat{V}_{\text{ss}} = \bar{V}_{-5:}$,
   a first-degree polynomial (`numpy.polyfit`) is fitted to
   $\ln(|V(t) - \hat{V}_{\text{ss}}| + 10^{-10})$ versus $t$ across samples
   with $|V - \hat{V}_{\text{ss}}| > 10^{-6}$. When the slope $m < 0$,
   $\tau_{\text{est}} = \operatorname{clip}(-1 / m,\; \tau_{\min},\; \tau_{\max})$;
   otherwise $\tau_{\text{est}}$ falls back deterministically to $10\,\text{ms}$ (`0.01 s`).

### 3.2 Mono-exponential model (`tau_model = "mono"`)

$$
V(t) = V_{\text{ss}} + (V_0 - V_{\text{ss}}) \, e^{-t/\tau}
$$

Fitted via bounded Trust-Region Reflective non-linear least squares
(`scipy.optimize.curve_fit`, `maxfev=5000`, default $\tau \in [0.1\,\text{ms}, 1000\,\text{ms}]$).

### 3.3 Bi-exponential model (`tau_model = "bi"`)

$$
V(t) = V_{\text{ss}}
 + A_{\text{fast}} \, e^{-t/\tau_{\text{fast}}}
 + A_{\text{slow}} \, e^{-t/\tau_{\text{slow}}}
$$

Requires $\ge 6$ samples (`maxfev=10000`). Enforces $\tau_{\text{fast}} \le \tau_{\text{slow}}$
by swapping $(\tau_{\text{fast}}, A_{\text{fast}}, \text{SE}_{\text{fast}})$ and
$(\tau_{\text{slow}}, A_{\text{slow}}, \text{SE}_{\text{slow}})$ post-fit if needed.

### 3.4 Fit quality gate, 95% confidence intervals, and off-relaxation $\tau$

- **Fit Quality Gate (`min_r_squared`, default `0.80`):** Enforced on **both**
  `mono` and `bi` models. The coefficient of determination is
  $R^2 = 1 - \frac{\sum (V_i - \hat{V}_i)^2}{\sum (V_i - \bar{V})^2}$; if
  $R^2 < \texttt{min\_r\_squared}$, the fit is rejected and time constants
  (`tau_ms` or `tau_fast_ms`/`tau_slow_ms`) are returned as `NaN`.
- **95% Confidence Intervals:** Standard errors are computed from the diagonal
  of the parameter covariance matrix $\mathbf{P}_{\text{cov}}$:
  $$
  \text{SE}_{\tau} = \sqrt{[\mathbf{P}_{\text{cov}}]_{\tau\tau}},
  \qquad
  \text{CI}_{95\%} = \tau \pm 1.96 \, \text{SE}_{\tau}
  $$
  `calculate_tau` returns `tau_se_ms`, `tau_ci_lower`, and `tau_ci_upper` (and
  `tau_fast_ci_lower`/`upper`, `tau_slow_ci_lower`/`upper` for `bi`), while
  `run_tau_analysis_wrapper` exposes `tau_ci_95_low` and `tau_ci_95_high`.
- **Post-stimulus off-relaxation (`tau_decay_after_stimulus_ms`):**
  `run_tau_analysis_wrapper` additionally fits a mono-exponential model starting
  at `stim_end_time` (plus `artifact_blanking_ms`) over `fit_duration` to
  quantify membrane discharge after step offset.

---

## 4. Sag Ratio

**Module:** `passive_properties.py` | **Registry name:** `sag_ratio_analysis`

### 4.1 Ratio form (default)

$$
\text{Sag Ratio} = \frac{V_{\text{ss}} - V_{\text{baseline}}}{V_{\text{peak}} - V_{\text{baseline}}}
$$

A value $< 1$ indicates hyperpolarisation-activated sag ($I_h$ current).
A value of $1$ indicates no sag.

**Numerical stability guard:** when $|V_{\text{peak}} - V_{\text{baseline}}| < 10^{-9}\,\text{mV}$,
all sag metrics return `NaN` (via `_sag_nan_payload`) to prevent division by zero.

### 4.2 Percentage form

*(Sag and rebound are hallmarks of HCN-mediated $I_h$; Robinson & Siegelbaum, 2003.)*

$$
\text{Sag} \;(\%) = 100 \times \frac{V_{\text{peak}} - V_{\text{ss}}}{V_{\text{peak}} - V_{\text{baseline}}}
$$

**$V_{\text{peak}}$** is the minimum of the Savitzky-Golay smoothed voltage in
`response_peak_window` (`peak_smoothing_ms`, default `5.0 ms`, polynomial order 3,
odd window length $\ge 5$).

**$V_{\text{ss}}$** is the arithmetic mean of `response_steady_state_window`.

### 4.3 Rebound depolarisation

$$
\Delta V_{\text{rebound}} = \max_{i \in \mathcal{R}} \tilde{V}_i - V_{\text{baseline}}
$$

where $\mathcal{R}$ spans `rebound_window_ms` (default `100.0 ms`) immediately
following `response_steady_state_window[1]`, smoothed with the same
Savitzky-Golay window when sufficient samples are present (returning `NaN` when
no samples fall within $\mathcal{R}$).

---

## 5. Capacitance ($C_m$)

**Module:** `passive_properties.py` | **Registry name:** `capacitance_analysis`

### 5.1 Current-clamp mode

Accounts for the series (access) resistance $R_s$, which acts in series with
$R_{\text{in}}$ (Golowasch et al., 2009):

$$
C_m \;(\text{pF}) = \frac{\tau \;(\text{ms})}{R_{\text{in}} - R_s \;(\text{M}\Omega)} \times 10^3
$$

When $R_s$ is unavailable or $R_s \ge R_{\text{in}}$, the fallback
$C_m = (\tau / R_{\text{in}}) \times 10^3\;\text{pF}$ is used and a warning is
logged (requiring finite positive $\tau$ and $R_{\text{in}}$ with effective
resistance $\ge 0.1\,\text{M}\Omega$). Both $\tau$ and $R_{\text{in}}$ are
computed from the same current-step trace, and $R_s^{\text{CC}}$ (`rs_cc_mohm`)
is estimated via `calculate_cc_series_resistance_fast` (Section 5.3).

### 5.2 Voltage-clamp mode

*(Follows Hamill et al., 1981; Lindau & Neher, 1988; Marty & Neher, 1995;
Taylor, 2012; see Section 15.1 for step-by-step derivation.)*

Given baseline-subtracted transient current $I_{\text{trans}}(t) = I(t) - \bar{I}_{\text{baseline}}$,
steady-state leak $I_{\text{ss}} = \bar{I}_{\text{trans, last 20\%}}$, and purely
capacitive component $\Delta I(t) = I_{\text{trans}}(t) - I_{\text{ss}}$,
`calculate_capacitance_vc` **always computes both** capacitance estimators
alongside series resistance:

1. **Exponential-fit capacitance (`capacitance_pf`) and back-extrapolated $R_s$ (`series_resistance_mohm`):**
   Fits an **unrectified** polarity-oriented mono-exponential
   $s \cdot \Delta I(t) = A e^{-(t - t_{\text{peak}})/\tau_{\text{trans}}}$
   ($s = \operatorname{sign}(\Delta I(t_{\text{peak}}))$) from $t_{\text{peak}}$
   onward so zero-mean Gaussian tail noise is never folded positive. When filter
   lag separates step onset $t_0$ from $t_{\text{peak}}$ within
   $0 < t_{\text{peak}} - t_0 \le 2\tau_{\text{trans}}$, initial current is
   back-extrapolated to $I_0 = A e^{(t_{\text{peak}} - t_0)/\tau_{\text{trans}}}$
   (otherwise $I_0 = \max_t |\Delta I(t)|$):
   $$
   R_s \;(\text{M}\Omega) = \frac{|\Delta V \;(\text{mV})|}{I_0 \;(\text{pA})} \times 10^3,
   \qquad
   C_m \;(\text{pF}) = \frac{\tau_{\text{trans}} \;(\text{s})}{R_s \;(\text{M}\Omega) \times 10^6} \times 10^{12}
   $$
   falling back to the signed charge-integral estimate if the mono-exponential
   fit fails or has fewer than 4 decay samples.
2. **Signed charge-integral capacitance (`capacitance_charge_pf`):** Integrates
   signed $\Delta I(t)$ via `numpy.trapezoid` **before** taking absolute value
   so zero-mean thermal noise cancels rather than rectifying into positive charge:
   $$
   C_{m,\text{charge}} \;(\text{pF}) = \frac{\left|\int_{t_0}^{t_1} \Delta I(t) \, dt\right| \;(\text{pA}\cdot\text{s})}{|\Delta V \;(\text{mV})|} \times 10^3
   $$

### 5.3 Current-clamp series resistance ($R_s^{\text{CC}}$)

`calculate_cc_series_resistance_fast` evaluates the fast resistive voltage jump
at current-step onset over an initial window `artifact_window_ms` (default
**`0.5 ms`**). When the window contains $\ge 5$ samples, `_extrapolate_rs_at_t0`
fits $V_{\text{art}}(t) = A e^{-t/\tau} + C$ over $[0, \texttt{artifact\_window\_ms})$
and evaluates $\Delta V_{\text{fast}} = V_{\text{art}}(0) = A + C$ to recover
the instantaneous resistive drop before membrane RC charging; when fewer than 5
samples are present (or `curve_fit` does not converge), it falls back to
$\operatorname{mean}(V_{\text{art}})$:

$$
R_s^{\text{CC}} \;(\text{M}\Omega)
= \frac{|\Delta V_{\text{fast}} \;(\text{mV})|}{|I_{\text{step}} \;(\text{pA})|} \times 10^3
$$

> **Sampling-rate dependency note:** With the default `0.5 ms` window, the
> artifact slice contains **5 samples at 10 kHz** (the minimum threshold for
> exponential extrapolation to $t = 0$), **10 samples at 20 kHz**, and
> **25 samples at 50 kHz**. Recordings sampled below 10 kHz contain fewer than
> 5 samples in `0.5 ms` and therefore fall back to the window mean; for highest
> $R_s^{\text{CC}}$ and $C_m$ accuracy in current clamp, sampling at
> $\ge 20\,\text{kHz}$ (or using voltage-clamp transient analysis, Section 5.2)
> is recommended.

---

## 6. Spike Detection and Action Potential Features

**Module:** `single_spike.py` | **Registry name:** `spike_detection`

### 6.1 Two-stage $dV/dt$ + voltage threshold spike detection

`detect_spikes_threshold` identifies action potentials in four steps:

1. **5 kHz zero-phase Butterworth pre-filter:** When $5000\,\text{Hz} < f_{\text{Nyquist}}$,
   the trace is low-pass filtered with a 4th-order Butterworth SOS filter via
   `_sosfiltfilt_safe` (`scipy.signal.butter(4, 5000.0, btype="low", output="sos", fs=fs)`),
   suppressing high-frequency acquisition noise before differentiation.
2. **Upward $dV/dt$ crossing:** Computes $\frac{dV}{dt} = \frac{\nabla V_{\text{filt}}}{\Delta t}$
   (mV/s) and finds candidate onset indices where
   $\frac{dV}{dt}[i-1] < 1000\,\theta_{dV/dt}$ and
   $\frac{dV}{dt}[i] \ge 1000\,\theta_{dV/dt}$ (default $\theta_{dV/dt} = 20.0\,\text{V/s}$).
3. **Peak search and voltage gate:** Searches forward over
   `peak_search_window_samples` (default `5 ms`, strictly bounded before any
   subsequent upward $dV/dt$ crossing) for the local maximum
   $i_{\text{peak}} = \arg\max V$.
4. **Conditional refractory commit and deduplication:** Accepts $i_{\text{peak}}$
   (requiring $i_{\text{peak}} > i_{\text{peak,prev}}$) and commits
   `refractory_samples` suppression **only** when $V[i_{\text{peak}}] \ge V_{\text{threshold}}$
   (default `-20.0 mV`), preventing sub-threshold $dV/dt$ glitches from masking
   subsequent genuine spikes and preventing duplicate peaks in $>200\,\text{Hz}$
   fast-spiking trains.

### 6.2 Action potential onset / threshold (`calculate_spike_features`)

*(Default threshold $\theta_{dV/dt} = 20\,\text{V/s}$, Bean, 2007; 9.9 kHz Bessel
convention, Gouwens et al., 2019; window-edge artifact ceiling
`DVDT_ARTIFACT_CEILING_VS = 1000 V/s`; minimum rising phase
`MIN_RISING_PHASE_MS = 0.2 ms`.)*

1. **9.9 kHz 4th-order Bessel pre-filter:** When $9900\,\text{Hz} < f_{\text{Nyquist}}$,
   `calculate_spike_features` filters the trace with a zero-phase 4th-order
   Bessel low-pass filter (`scipy.signal.bessel(4, 9900.0, btype="low", output="sos", fs=fs)`
   via BLAS-safe `_sosfiltfilt_safe`), preserving linear phase across fast
   upstrokes before computing $\frac{dV}{dt} = \nabla V_{\text{filt}} / \Delta t$.
2. **Inter-spike bounded backward search from peak $dV/dt$:** Within the pre-peak
   `onset_lookback` window (default `10 ms`, bounded after the preceding
   inter-spike voltage minimum for spike trains), Synaptipy locates the upstroke
   velocity maximum $k_{\max} = \arg\max_{k} \frac{dV}{dt}[k]$ and scans
   **backward** from $k_{\max}$ to find the last sample $k_{\text{below}} \le k_{\max}$
   with $\frac{dV}{dt}[k_{\text{below}}] < 1000\,\theta_{dV/dt}$. The discrete
   crossing index is $k_{\text{thresh}} = \min(k_{\text{below}} + 1,\; N_{\text{lookback}} - 1)$
   (with a $2\,\text{ms}$ pre-peak fallback if no sample falls below threshold),
   and both `ap_threshold` and `ap_delay` are refined by **sub-sample linear
   interpolation** between $k_{\text{thresh}} - 1$ and $k_{\text{thresh}}$ at
   $\frac{dV}{dt} = 1000\,\theta_{dV/dt}$ when bracketed.
3. **Boundary artifact QC (`at_edge`):** When the threshold crossing is pinned at
   the start edge of the lookback window **and** either
   $\max \frac{dV}{dt} > \texttt{dvdt\_artifact\_ceiling\_vs}$ (default $1000\,\text{V/s}$)
   or $(i_{\text{peak}} - i_{\text{thresh}})\Delta t < 0.2\,\text{ms}$,
   `ap_threshold` is set to `NaN`.

### 6.3 Amplitude

$$
A_{\text{spike}} = V_{\text{peak}} - V_{\text{threshold}}
$$

### 6.4 Half-width

The half-amplitude voltage level is

$$
V_{50} = V_{\text{threshold}} + 0.5 \, A_{\text{spike}}
$$

Half-width (`half_width`, in ms) is the elapsed time between the upward and
downward crossings of $V_{50}$, computed via **sub-sample linear interpolation**
between the bracketing discrete samples on both the rising and falling phases.

### 6.5 Rise time (10-90%)

$$
t_{\text{rise}} = t_{V_{90,\text{rise}}} - t_{V_{10,\text{rise}}}
$$

where $V_x = V_{\text{threshold}} + (x/100) \, A_{\text{spike}}$, with both
$t_{V_{10}}$ and $t_{V_{90}}$ evaluated by sub-sample linear interpolation.

### 6.6 Decay time (90-10%)

$$
t_{\text{decay}} = t_{V_{10,\text{fall}}} - t_{V_{90,\text{fall}}}
$$

evaluated on the post-peak falling phase via sub-sample linear interpolation.

### 6.7 Afterhyperpolarisation (AHP)

*(Fast AHP: BK/Kv3 channel kinetics, 1-5 ms window, Storm, 1987; Medium AHP:
SK channel kinetics, 10-50 ms window, Sah & Faber, 2002; Savitzky-Golay filter:
Savitzky & Golay, 1964.)*

The post-peak search window `ahp_window_sec` (default `50 ms`) is bounded per
spike before the next spike peak ($N_{\text{AHP},i} = \min(N_{\text{AHP}},\; i_{\text{peak},i+1} - i_{\text{peak},i})$):

1. **Dynamic trough localisation (`ahp_time`, `trough_v`):** After the post-peak
   downward crossing below $V_{\text{threshold}}$, the waveform is lightly
   smoothed with a `1.0 ms` cubic Savitzky-Golay filter (odd window
   $w = \max(5, \lfloor 1\,\text{ms}/\Delta t \rfloor)$) to suppress single-sample
   quantisation noise without ringing across repolarisation, and Synaptipy
   locates the first upward zero-crossing of $dV/dt$ ($dV/dt_{k-1} < 0$ and
   $dV/dt_k \ge 0$), falling back to $\arg\min$ of the smoothed post-spike
   segment. It then snaps to the **exact raw-trace minimum within a $\pm 0.5\,\text{ms}$
   neighbourhood** (`max(1, int(0.0005 / dt))` samples on each side) so
   `trough_v` ($V_{\text{AHP,min}}$) and `ahp_time` lie directly on the recorded
   waveform.
2. **Component AHP depths (`fahp_depth`, `mahp_depth`):** Separate raw-voltage
   minima over `[fahp_start_ms, fahp_end_ms)` (default `[1.0 ms, 5.0 ms)`) and
   `[mahp_start_ms, mahp_end_ms)` (default `[10.0 ms, 50.0 ms)`) post-peak yield
   `fahp_depth` and `mahp_depth` relative to $V_{\text{threshold}}$ (Section 15.3).
3. **AHP duration (`ahp_duration_half`):** Time (ms) from the post-peak downward
   crossing below $V_{\text{threshold}}$ to post-trough recovery back to
   $\ge V_{\text{threshold}} - 0.1 \, A_{\text{spike}}$.

### 6.8 Afterdepolarisation (`adp_amplitude`)

To avoid Savitzky-Golay overshoot ringing while preserving genuine depolarising
humps:

1. **Variation-diminishing Gaussian smoothing:** The post-peak `ahp_window`
   waveform is smoothed with `scipy.ndimage.gaussian_filter1d` (`mode="nearest"`)
   using $\sigma = \max(1.0,\; 0.2\,\text{ms} / \Delta t)$ samples.
2. **Next-spike onset bound:** For spike trains, the search window for spike $i$
   is strictly bounded before the **onset** (`thresh_indices[i+1]`) of spike
   $i + 1$: $B_i = \min\bigl(N_{\text{AHP},i},\; \max(1,\; i_{\text{thresh},i+1} - i_{\text{peak},i})\bigr)$.
3. **Fast trough and prominence-gated peak:** Within $V_{\text{smooth}}[0:B_i]$,
   Synaptipy locates the first strict local minimum below $V_{\text{threshold}}$
   ($V_k \le V_{k-1}$, $V_k < V_{k+1}$, and $V_k < V_{\text{threshold}}$) as
   $i_{\text{trough}}$, then scans subsequent local maxima
   ($V_m > V_{m-1}$ and $V_m \ge V_{m+1}$) and accepts the first candidate
   satisfying **both** prominence conditions:
   $$
   A_{\text{ADP}} = V_m - V_{i_{\text{trough}}} > 0.25\,\text{mV}
   \quad \text{and} \quad
   V_m - \min_{j \in (m, B_i)} V_j \ge 0.20\,\text{mV}
   $$
   If no candidate satisfies both conditions, `adp_amplitude` is `NaN`.

### 6.9 Maximum and minimum $dV/dt$, ratio, and phase-plane area

Central-difference derivatives (`numpy.gradient`) computed directly on the
**unfiltered** spike waveform ($\nabla V / \Delta t / 1000$, in V/s, without the
9.9 kHz Bessel onset pre-filter) are smoothed with
a uniform rolling-mean kernel (`scipy.ndimage.convolve1d`, `mode="nearest"`) of
odd width $w = \max(3, \lfloor 0.1\,\text{ms} / \Delta t \rfloor)$:

$$
\left(\frac{dV}{dt}\right)_{\max} = \max_{t \in [t_{\text{thresh}}, t_{\text{peak}})} \frac{dV}{dt}(t),
\qquad
\left(\frac{dV}{dt}\right)_{\min} = \min_{t > t_{\text{peak}}} \frac{dV}{dt}(t)
$$

$$
\text{Upstroke/Downstroke Ratio} = \frac{(dV/dt)_{\max}}{|(dV/dt)_{\min}|}
$$

**Phase-plane loop area (`phase_plane_area`, Jenerick, 1963):** Enclosed area of
the closed $(V, dV/dt)$ polygon from $i_{\text{thresh}}$ to post-peak threshold
crossing ($M$ vertices) via the closed Shoelace formula (strictly invariant to
scalar LJP voltage offsets):

$$
\text{Area} = \frac{1}{2} \left| \sum_{k=0}^{M-2} \bigl(V_k \dot{V}_{k+1} - V_{k+1} \dot{V}_k\bigr) + V_{M-1}\dot{V}_0 - V_0\dot{V}_{M-1} \right|
$$

### 6.10 Absolute Peak Voltage, Overshoot, and AP Delay

$$
V_{\text{peak,abs}} = V[i_{\text{peak}}],
\qquad
\text{Overshoot} \;(\text{mV}) = \max(0,\; V_{\text{peak,abs}}),
\qquad
t_{\text{delay}} = t_{\text{thresh,interp}}
$$

Together with `ap_width_arbitrary`, `SingleSpikeResult` provides 18 extracted
scalar features per action potential.

---

## 7. Synaptic Event Detection

**Module:** `synaptic_events.py`

### 7.1 Adaptive prominence threshold detection (`event_detection_threshold`)

1. **Rolling baseline subtraction (`rolling_baseline_method`):** Subtracts a
   sliding baseline of odd window length
   $\lfloor \texttt{rolling\_baseline\_window\_ms} \cdot 10^{-3} f_s \rfloor$
   (default `100.0 ms`) when $\ge 3$ samples. By default
   (`"Median (50th Percentile)"`), the 50th-percentile running median is used.
   For dense synaptic barrages whose overlapping decays occupy $> 50\%$ of the
   window, selecting `"Polarity Quantile (Dense Barrage)"` (`rolling_baseline_quantile`
   $q \in [0.50, 0.98]$, default `0.85`) evaluates the polarity-aware resting
   envelope (`100 * q`th percentile for negative events, `100 * (1 - q)`th
   percentile for positive events) via `scipy.ndimage.percentile_filter`.
2. **Noise floor estimation (`use_quiescent_noise_floor=True` default, optional `barrage_sigma_clip`):**
   - When `use_quiescent_noise_floor=True` (default), $\hat{\sigma}$ is computed
     by `find_quiescent_baseline_rms` over `quiescent_window_ms` (default `20.0 ms`;
     see Section 7.2.1 and Section 15.7). Enabling `barrage_sigma_clip=True`
     activates a 10th-percentile linearly detrended micro-window ($\le 4\,\text{ms}$)
     and first-difference MAD ($\text{MAD}(\Delta x)/\sqrt{2}$) fallback when
     continuous high-frequency barrages leave zero event-free `20 ms` windows.
   - When `use_quiescent_noise_floor=False`, $\hat{\sigma}$ falls back to the
     Gaussian-consistent Median Absolute Deviation (Hampel, 1974;
     Rousseeuw & Croux, 1993): $\hat{\sigma} = 1.4826 \times \text{MAD}$.
3. **Peak detection and refinement:** `scipy.signal.find_peaks` runs on the
   polarity-oriented trace with prominence $p = \max(|\text{threshold}|, 2\hat{\sigma})$,
   height $|\text{threshold}|$, minimum separation $\max(1, \lfloor \texttt{refractory\_period} \cdot f_s \rfloor)$,
   and minimum width $\max(2, \lfloor 0.2\,\text{ms} \cdot f_s \rfloor)$ samples,
   followed by optional slope-artifact masking and local raw-peak refinement
   within $\pm \max(10, d_{\text{min}} // 2)$ samples.
4. **Dynamic charge and optional decay kinetics:** Each event's area under the
   curve (`calculate_event_charge_dynamic`) is integrated via `numpy.trapezoid`
   up to baseline return or the $3\sigma_{dV/dt}$ onset of a subsequent summating
   event; when `compute_kinetics=True`, `fit_biexponential_decay` fits mono- and
   bi-exponential decay time constants (`tau_mono_ms`, `tau_fast_ms`, `tau_slow_ms`).
5. **Zero-event `NaN` convention:** When zero events are detected
   (`event_count == 0`), `frequency_hz` is `0.0` while all amplitude, charge,
   and kinetic summaries (`mean_amplitude`, `amplitude_sd`,
   `mean_local_amplitude`, `mean_event_charge`, `tau_mono_ms`, `tau_fast_ms`,
   `tau_slow_ms`) return `NaN` rather than `0.0`.

### 7.2 Multi-scale matched-filter template detection (`event_detection_deconvolution`)

Synaptipy builds a bank of $K$ templates scaled by user-configurable
`kernel_multipliers` $\{m_1, \ldots, m_K\}$ (default `[1.0, 2.0, 3.0]`, UI string
`"1.0, 2.0, 3.0"`) and user-configurable `kernel_shape` (`"bi-exponential"`
default or `"mono-exponential"`):

$$
\tilde{k}_s(t) =
\begin{cases}
e^{-t/(s \cdot \tau_{\text{decay}})} - e^{-t/\tau_{\text{rise}}} & \text{bi-exponential } (s\tau_{\text{decay}} \neq \tau_{\text{rise}}) \\
t \, e^{-t/\tau_{\text{rise}}} & \text{alpha limit } (s\tau_{\text{decay}} = \tau_{\text{rise}}) \\
e^{-t/(s \cdot \tau_{\text{decay}})} & \text{mono-exponential}
\end{cases}
$$

sampled over $t \in [0, 5 \max(s\tau_{\text{decay}}, \tau_{\text{rise}}))$ and
normalised to **unit peak amplitude**:

$$
k_s(t) = \frac{\tilde{k}_s(t)}{\max_t |\tilde{k}_s(t)|}
$$

Each unit-peak-normalised kernel is **mean-centred** ($\hat{k}_s = k_s - \bar{k}_s$;
Clements & Bekkers, 1997) so matched-filter projection is orthogonal to DC
holding offsets and immune to zero-padded FFT edge ramps, then cross-correlated
with the polarity-oriented baseline-corrected signal $x[n]$ via
`scipy.signal.fftconvolve(x, k_s_zm[::-1], mode="same")` and z-scored using its
Gaussian-scaled MAD (Pernia-Andrade et al., 2012):

$$
c_s[n] = (x \star \hat{k}_s)[n],
\qquad
z_s[n] = \frac{c_s[n] - \operatorname{median}(c_s)}{1.4826 \times \operatorname{MAD}(c_s)}
$$

Each $z_s$ trace is circularly shifted (with zero-fill at boundaries) so its
template peak aligns with the primary ($m_1$) kernel reference, and combined
pointwise across scales:

$$
z_{\text{combined}}[n] = \max_{s \in \{m_1, \ldots, m_K\}} z_{s,\text{aligned}}[n]
$$

**Peak selection and minimum distance rule:** Peaks are detected on
$z_{\text{combined}}$ where $z_{\text{combined}}[n] \ge \texttt{threshold\_sd}$
(default `4.0`) with minimum inter-event separation:

$$
d_{\min} =
\begin{cases}
\max\!\bigl(1,\; \lfloor \texttt{min\_event\_distance\_ms} \cdot 10^{-3} f_s \rfloor\bigr) & \text{if } \texttt{min\_event\_distance\_ms} > 0 \\
\max\!\bigl(1,\; \lfloor \tau_{\text{decay}} \cdot f_s \rfloor\bigr) & \text{if } \texttt{min\_event\_distance\_ms} = 0
\end{cases}
$$

Detected peaks are refined to the local raw extremum within a Voronoi-bounded
radius $\max(20, \lfloor \tau_{\text{decay}} f_s \max_k m_k \rfloor)$. When
`event_count == 0`, `mean_amplitude`, `amplitude_sd`, and `mean_local_amplitude`
return `NaN`.

### 7.2.1 Quiescent Baseline Noise Floor (`find_quiescent_baseline_rms`)

The quiescent noise floor is estimated via a sliding minimum-variance window of
length $W = \max(2, \lfloor \texttt{window\_ms} \cdot 10^{-3} f_s \rfloor)$
samples (default `window_ms = 20.0 ms`) advancing in **50%-overlapping steps**
$S = \max(1, \lfloor W / 2 \rfloor)$ across the entire trace:

$$
k^* = \arg\min_{k} \operatorname{Var}\!\bigl(\tilde{x}_{kS : kS + W}\bigr),
\qquad
\hat{\sigma}_{\text{noise}} = \max\!\left(10^{-6},\; \sqrt{\frac{1}{W} \sum_{i=0}^{W-1} \tilde{x}_{k^* S + i}^{\,2}}\right)
$$

where $\tilde{x}$ is the linearly detrended chunk
(`scipy.signal.detrend(chunk, type="linear")`). Detrending removes slow
electrode drift before computing variance, while minimum-variance selection
across the full trace automatically avoids spontaneous bursts regardless of when
they occur. When `sigma_clip=True` (`barrage_sigma_clip`), Synaptipy bounds
$\hat{\sigma}_{\text{noise}}$ against the 10th percentile of linearly detrended
micro-windows ($\min(4\,\text{ms}, W/4)$, isolating smooth inter-onset decay
segments between synaptic upstrokes) and the Donoho-Johnstone first-difference
estimator $1.4826 \cdot \operatorname{MAD}(\Delta \tilde{x}) / \sqrt{2}$ so
continuous synaptic barrages lacking any event-free `20 ms` interval do not
inflate the detection prominence floor.

### 7.3 Local Pre-Event Baseline (Dynamic Amplitude for Summating Events)

For each detected event peak index $i_k$, `compute_local_pre_event_baseline`
searches `pre_event_window_ms` (default `2.0 ms`) immediately preceding $i_k$:

$$
V_{\text{foot},k} =
\begin{cases}
\max_{j \in \mathcal{P}_k} V_j & \text{(negative polarity, } \texttt{baseline\_method="local\_extrema"}\text{)} \\
\min_{j \in \mathcal{P}_k} V_j & \text{(positive polarity, } \texttt{baseline\_method="local\_extrema"}\text{)} \\
\bar{V}_{\mathcal{P}_k} & \text{(}\texttt{baseline\_method="mean"}\text{)}
\end{cases}
$$

where $\mathcal{P}_k = \{j : \max(0, i_k - N_{\text{pre}}) \le j < i_k\}$. The
local amplitude (`_local_amplitudes`, summarised by `mean_local_amplitude`) is:

$$
A_{\text{local},k} =
\begin{cases}
V_{\text{foot},k} - V_{i_k} & \text{(negative polarity)} \\
V_{i_k} - V_{\text{foot},k} & \text{(positive polarity)}
\end{cases}
$$

In template detection (`detect_events_template`), the pre-onset guard scales with the template rise time constant ($\text{onset\_guard\_ms} = \operatorname{clip}(3\,\tau_{\text{rise,ms}}, 0.8, 15.0)$) so the local foot window precedes slow rising phases. Across detected events, `characterize_detected_events` reports both parametric summaries (`mean_amplitude`, `amplitude_sd`) and skewed-distribution summaries (`median_amplitude`, `amplitude_iqr`, `median_iei_ms`, `iei_iqr_ms`), alongside the amplitude-weighted bi-exponential decay time constant (`mean_tau_weighted_ms`, `tau_weighted_sd_ms`, $\tau_w = (|A_f|\tau_f + |A_s|\tau_s) / (|A_f| + |A_s|)$, bounded to 500 nonlinear fits per sweep).

---

## 8. I-V Curve

**Module:** `passive_properties.py` | **Registry name:** `iv_curve_analysis`

For each sweep $n$:

$$
I_n = I_{\text{start}} + n \times I_{\text{step}}, \qquad
\Delta V_n = \bar{V}_{\text{response},n} - \bar{V}_{\text{baseline},n}
$$

**Replicate step grouping and suprathreshold spike excision:** Replicate sweeps sharing the same injected current step (within $\max(0.5\,\text{pA}, 1\%$ of the command span$)$) are averaged per unique step level before regression. On depolarising sweeps that cross $-15.0\,\text{mV}$ (`spiking_sweep_indices`), action potentials and fast afterhyperpolarisations (`-1.5 ms` before to `+12.0 ms` after each crossing) are excised prior to computing the plateau voltage $\bar{V}_{\text{response},n}$, and purely subthreshold steps anchor the ordinary least-squares slope whenever at least two subthreshold levels exist:

$$
R_{\text{in,aggregate}} \;(\text{M}\Omega) =
\frac{\sum_{n \in \mathcal{S}} (\Delta I_{\text{nA},n} - \overline{\Delta I}_{\text{nA}})(\Delta V_n - \overline{\Delta V})}
     {\sum_{n \in \mathcal{S}} (\Delta I_{\text{nA},n} - \overline{\Delta I}_{\text{nA}})^2}
$$

reported alongside `iv_intercept` and `iv_r_squared`.

**Dynamic Rectification Index (`rectification_index`):** When at least two
hyperpolarising sweeps ($I_n < 0$ and $\Delta V_n \neq 0$) are present, let
$(I_{\min}, \Delta V_{\min})$ be the most hyperpolarised step and
$(I_{\max < 0}, \Delta V_{\max < 0})$ be the smallest negative step. Their chord
conductances ($G = |I| / |\Delta V|$) define:

$$
\text{Rectification Index} =
\frac{|I_{\min}| / |\Delta V_{\min}|}{|I_{\max < 0}| / |\Delta V_{\max < 0}|}
$$

Values $> 1$ indicate inward rectification (e.g. $I_h$ or Kir conductances);
$1.0$ indicates a linear Ohmic I-V relationship.

---

## 9. Burst Analysis

**Module:** `firing_dynamics.py` | **Registry name:** `burst_analysis`

*(Criterion adapted from Grace & Bunney, 1984; dynamic ISI fraction motivated by
Harris et al., 2001.)*

A burst begins when $\text{ISI}_k \le \texttt{max\_isi\_start}$ and continues
while $\text{ISI}_k \le \texttt{max\_isi\_end}$. Groups with fewer than
`min_spikes` spikes are discarded.

**Dynamic threshold mode (`dynamic_burst=True`):** Both start and end ISI
boundaries are set to $\texttt{burst\_isi\_fraction} \times \overline{\text{ISI}}$
(default `0.3`, i.e., 30% of the train's mean ISI).

$$
f_{\text{burst}} = \frac{N_{\text{bursts}}}{T_{\text{window}}}
$$

**Quiescent inter-burst potential (`inter_burst_voltage_mv`):** Between consecutive bursts $m$ and $m+1$, Synaptipy excludes a post-burst afterhyperpolarisation guard ($\max(15.0\,\text{ms},\; 5 \times \overline{\text{HW}})$ after the final spike of burst $m$) and a pre-burst onset guard ($2.0\,\text{ms}$ before the first spike of burst $m+1$), computing the sample-count-weighted mean membrane potential across all remaining quiescent samples.

---

## 10. Excitability (F-I Curve)

**Module:** `firing_dynamics.py` | **Registry name:** `excitability_analysis`

For each unique current step $n$ (grouping replicate steps within $\max(0.5\,\text{pA}, 1\%$ of the step span$)$ and clipping to `[analysis_start_s, analysis_end_s]` when specified) with injected current $I_n$ and active step duration $T_{\text{step},n}$, let $N_n$ be the detected spike count and $t_1, \ldots, t_{N_n}$ the spike peak timestamps. Synaptipy defines the canonical F-I firing rate uniformly across $N_n \in \{0, 1, \ge 2\}$ as the sustained stimulus-epoch rate:

$$
f_n = \frac{N_n}{T_{\text{step},n}}
$$

Using a single rate definition across zero-spike, single-spike, and multi-spike sweeps avoids the $2\times$ to $10\times$ discontinuity between $N_n = 1$ ($1 / T_{\text{step},n}$) and an early adapting doublet under $(N_n - 1)/(t_{N_n} - t_1)$. Mean instantaneous inter-spike-interval firing rates $(N_n - 1)/(t_{N_n} - t_1)$ for sweeps with $N_n \ge 2$ are reported separately in `instantaneous_isi_frequencies` alongside `window_frequencies`.

- **Rheobase (`rheobase_pa`):** Minimum current $I_n$ (after sorting sweeps by
  ascending $I_n$) eliciting $N_n \ge 1$ spike ($i_{\text{rheo}}$).
- **Depolarisation-block-aware F-I slope (`fi_slope`):** Ordinary least-squares
  regression $f = \alpha I + \beta$ (Hz/pA) fitted from $i_{\text{rheo}}$ **up
  to and including the sweep of maximum firing rate**
  $i_{\text{peak}} = \arg\max_{i \ge i_{\text{rheo}}} f_i$, excluding post-peak
  depolarisation-block sweeps where frequency collapses. Reports `fi_slope`,
  `fi_r_squared`, `fi_p_value`, and `fi_slope_se`.
- **Per-sweep Adaptation Ratio (`adaptation_ratios`):** For sweeps with
  $N_n \ge 3$ spikes and $\text{ISI}_{\text{first}} > 1\,\mu\text{s}$:
  $$
  \text{Adaptation Ratio}_n = \operatorname{clip}\!\left(\frac{\text{ISI}_{\text{last}}}{\text{ISI}_{\text{first}}},\; 0,\; 1000\right)
  $$
  *(Note: this last-to-first ISI ratio is distinct from the normalised
  consecutive ISI-difference `adaptation_index` computed by `train_dynamics` in
  Section 12.)*
- **Per-sweep Spike Broadening Index (`broadening_indices`):**
  $\text{HW}_{\text{last}} / \text{HW}_{\text{first}}$ for sweeps with $\ge 2$
  valid spike half-widths.

---

## 11. Phase Plane Analysis

**Module:** `single_spike.py` | **Registry name:** `phase_plane_analysis`

`calculate_dvdt` computes the discrete voltage derivative in V/s via
`numpy.gradient` and applies a 3rd-order **Savitzky-Golay filter**
(`scipy.signal.savgol_filter`) directly to the derivative array rather than
pre-smoothing voltage with a Gaussian (which would attenuate peak upstroke
velocity):

$$
\left(\frac{dV}{dt}\right)_{\text{raw}} = \frac{\nabla V}{1000 \, \Delta t},
\qquad
\frac{dV}{dt}(t) = \operatorname{SavGol}_3\!\left(\left(\frac{dV}{dt}\right)_{\text{raw}},\; w_{\sigma}\right)
$$

where $w_{\sigma} = \max(5, \lfloor \sigma_{\text{ms}} \cdot 10^{-3} f_s \rfloor)$
rounded up to the next odd integer (unsmoothed when $\sigma_{\text{ms}} = 0$).

**Inter-spike trough windowing and threshold kink detection (`detect_threshold_kink`):**
For each detected spike peak $i_{\text{peak},m}$, the lookback start index is
bounded both by `search_window_ms` (default `5.0 ms`) and, for $m > 0$, by the
inter-spike voltage minimum following the preceding spike peak
$i_{\text{peak},m-1}$:

$$
i_{\text{low},m} = \max\!\left(
  0,\;
  i_{\text{peak},m} - N_{\text{search}},\;
  i_{\text{peak},m-1} + \arg\min_{j \in [i_{\text{peak},m-1},\, i_{\text{peak},m})} V_j
\right)
$$

Within $[i_{\text{low},m}, i_{\text{peak},m})$, `_resolve_single_kink_index`
selects:
1. The sample immediately following the last sample with $dV/dt \le \theta_{dV/dt}$
   (default `20.0 V/s`), or the first sample $> \theta_{dV/dt}$;
2. **Phase-slope fallback:** if $dV/dt$ does not cross $\theta_{dV/dt}$ and
   `kink_slope` ($\kappa$, default `10.0`) $> 0$, the first sample where phase
   slope $\frac{\Delta(dV/dt)}{\Delta V} \ge \kappa$ (with $|\Delta V| > 10^{-6}\,\text{mV}$
   and $dV/dt > 0$).

---

## 12. Spike Train Dynamics

**Module:** `firing_dynamics.py` | **Registry name:** `train_dynamics`

Given $N$ spike timestamps $t_1 < t_2 < \cdots < t_N$ (within optional
`[analysis_start_s, analysis_end_s]`), let $\text{ISI}_i = t_{i+1} - t_i$ for
$i = 1, \ldots, M$ ($M = N - 1$):

- **First-spike delay (`first_spike_delay_ms`):** $(t_1 - t_{\text{analysis,start}}) \times 10^3$ (for $N \ge 1$).
- **First ISI (`first_isi_ms`):** $\text{ISI}_1 \times 10^3$ (for $N \ge 2$).
- **Coefficient of Variation (`cv`):**
  $$
  \text{CV} = \frac{\sigma_{\text{ISI}}}{\mu_{\text{ISI}}}
  $$
  ($\text{CV} = 0$: regular; $\text{CV} = 1$: Poisson).

For trains with $N \ge 3$ spikes ($M \ge 2$ positive ISIs):

- **Local $\text{CV}_2$ (`cv2`, Holt et al., 1996):**
  $$
  \text{CV}_2 = \frac{1}{M-1} \sum_{i=1}^{M-1}
   \frac{2 \,|\text{ISI}_{i+1} - \text{ISI}_i|}{\text{ISI}_{i+1} + \text{ISI}_i}
  $$
  Each pair is evaluated only when $\text{ISI}_{i+1} + \text{ISI}_i > \varepsilon_{\text{ISI}} = 10^{-9}\,\text{s}$,
  with guarded pairs set to `NaN` and excluded via `numpy.nanmean`.

- **Local Variation (`lv`, Shinomoto et al., 2003):**
  $$
  \text{LV} = \frac{3}{M-1} \sum_{i=1}^{M-1}
   \left( \frac{\text{ISI}_i - \text{ISI}_{i+1}}{\text{ISI}_i + \text{ISI}_{i+1}} \right)^{\!2}
  $$
  Evaluated when $(\text{ISI}_i + \text{ISI}_{i+1})^2 > \varepsilon_{\text{ISI}}^2 = 10^{-15}\,\text{s}^2$
  and aggregated via `numpy.nanmean` ($\text{LV} < 1$: regular; $\text{LV} \approx 1$: Poisson; $\text{LV} > 1$: bursty).

- **Spike Frequency Adaptation Index (`adaptation_index`):**
  $$
  \text{Adaptation Index} = \frac{1}{M-1} \sum_{i=1}^{M-1}
    \frac{\text{ISI}_{i+1} - \text{ISI}_i}{\text{ISI}_{i+1} + \text{ISI}_i}
  $$
  Guarded by $\text{ISI}_{i+1} + \text{ISI}_i > 10^{-9}\,\text{s}$ and aggregated
  via `numpy.nanmean`. A value of $0$ indicates stationary regular firing,
  $> 0$ indicates spike-frequency adaptation (slowing), and $< 0$ indicates
  acceleration.

- **Spike Broadening Index (`spike_broadening_index`):**
  $\text{HW}_{\text{last}} / \text{HW}_{\text{first}}$ when $\ge 3$ spikes yield
  finite half-widths.

---

## 13. Evoked Responses and Short-Term Plasticity

**Module:** `evoked_responses.py`

### 13.1 Evoked / Optogenetic Synchronisation (`optogenetic_sync`)

**TTL edge detection (`extract_ttl_epochs`):** Binarises the TTL trace at
`ttl_threshold` (with automatic midpoint fallback when range $> 0.3\,\text{V}$
and fixed threshold yields zero edges) and locates rising edges via `numpy.diff`.

Over stimuli $j = 1, \ldots, N_{\text{stim}}$ that elicit at least one detected
spike or synaptic event within
$\bigl[t_{\text{stim},j} + t_{\text{blank}},\; \min(t_{\text{stim},j} + T_{\text{resp}},\, t_{\text{stim},j+1})\bigr]$
($N_{\text{resp}}$ successful trials, first-event latency
$L_j = (t_{\text{event},j,1} - t_{\text{stim},j}) \times 10^3\,\text{ms}$;
Sabatini & Regehr, 1999; Boyden et al., 2005):

$$
\bar{L} = \frac{1}{N_{\text{resp}}} \sum_{j=1}^{N_{\text{resp}}} L_j,
\qquad
P_{\text{resp}} = \frac{N_{\text{resp}}}{N_{\text{stim}}},
\qquad
\text{Jitter}_{\text{pop}} = \sigma_{N}(L_j),
\qquad
\text{Jitter}_{\text{sample}} = s_{N-1}(L_j)
$$

Both population standard deviation (`spike_jitter_ms`) and Bessel-corrected
sample standard deviation (`spike_jitter_sample_sd_ms`, `ddof=1` for
$N_{\text{resp}} \ge 2$) are reported. Peak evoked amplitude
(`mean_response_amplitude`) is measured per stimulus over
`[t_stim + t_blank, t_stim + amplitude_window_ms]` relative to the preceding
`baseline_window_ms` mean. Pulses whose baseline-subtracted extremum falls below $3.5\,\hat{\sigma}_{\text{quiescent}}$ are classified as $0.0$ synaptic failures (`failure_rate`), separating overall `mean_response_amplitude` (which includes $0.0$ failures) from `mean_potency` and `potency_sd` (evaluated strictly across responsive pulses $R_k > 0$).

### 13.2 Two-Pulse and N-Pulse Paired-Pulse Ratio (`paired_pulse_ratio`)

Both two-pulse `calculate_paired_pulse_ratio` and general $N$-pulse
`calculate_n_pulse_ratio` (`run_ppr_wrapper`) correct for temporal summation by
searching for subsequent response peaks on the **residual-subtracted waveform**
and evaluating the fitted exponential decay tail of preceding response(s) **at
the subsequent response's actual peak timestamp $t_{\text{peak},i}$** rather
than at stimulus onset $t_{\text{stim},i}$ (Zucker & Regehr, 2002;
Wesseling & Lo, 2002; Thanawala & Regehr, 2013). Sub-noise pulses ($< 3.5\,\hat{\sigma}_{\text{quiescent}}$) are recorded as $0.0$ synaptic failures (`failure_count`, `failure_rate`, `mean_potency`). Across multi-trial recordings, Synaptipy computes the ratio-of-means ensemble estimator `ensemble_ppr_ratio_of_means` $= \overline{R}_2 / \overline{R}_1$ alongside per-sweep `mean_ppr_per_trial` and emits `ppr_spurious_facilitation_warning` whenever $\text{CV}_{R_1} > 0.25$ (Kim & Alger, 2001).

### 13.3 Stimulus Train Short-Term Plasticity (`stimulus_train_stp`)

For chronologically ordered stimulus onsets $t_{\text{stim},1}, \ldots, t_{\text{stim},N}$,
`calculate_stimulus_train_stp` computes for each pulse $k \in \{1, \ldots, N\}$
the pre-pulse baseline $\text{bl}_k = \bar{V}_{[t_{\text{stim},k} - T_{\text{bl}},\, t_{\text{stim},k})}$
and artifact-blanked peak amplitude over
$\mathcal{W}_k = [t_{\text{stim},k} + t_{\text{blank}},\; t_{\text{stim},k} + T_{\text{resp}}]$:

$$
R_k =
\begin{cases}
\text{bl}_k - \min_{t \in \mathcal{W}_k} V(t) & \text{(negative polarity)} \\
\max_{t \in \mathcal{W}_k} V(t) - \text{bl}_k & \text{(positive polarity)}
\end{cases},
\qquad
r_k = \frac{R_k}{R_1} \quad (|R_1| > 10^{-12})
$$

**Steady-state ratio (`steady_state_ratio`):** Arithmetic mean of post-$R_1$
normalised amplitudes over the terminal $m = \min(3, N - 1)$ pulses (for
$N \ge 2$, excluding $r_1 \equiv 1$, else `NaN`).

**Short-term plasticity classification (`stp_type`):** Uses a $2\%$ relative
deadband $\delta = 0.02\,|R_1|$ to classify stationary responses as `"none"`,
opposing early ($R_2 - R_1$) vs. terminal ($R_N - R_1$) directions ($N \ge 4$)
as `"biphasic"`, and monotonic $> \delta$ changes as `"facilitation"` or
`"depression"`.

---

## 14. Signal Preprocessing

**Modules:** `core/signal_processor.py`, `core/processing_pipeline.py`, `core/analysis/preprocessing.py`

### 14.1 Digital filters and zero-phase execution

`signal_processor.py` supports three selectable `filter_type` topologies for
lowpass and highpass filtering (`butterworth` and `bessel` for bandpass), plus
notch and harmonic comb line-noise filters:

| Filter / Topology | Design Formulation |
|-------------------|--------------------|
| **Butterworth** (`filter_type="butterworth"`, default) | Maximally flat passband magnitude IIR (`scipy.signal.butter(order, Wn, output="sos")`, order clamped to $[1, 10]$; Butterworth, 1930) |
| **Bessel** (`filter_type="bessel"`) | $-3\,\text{dB}$ magnitude-normalised linear-phase IIR (`scipy.signal.bessel(order, Wn, norm="mag", output="sos")`; Thomson, 1949; Colquhoun & Sigworth, 1995) preserving step and AP waveforms without ringing |
| **Gaussian** (`filter_type="gaussian"`, lowpass/highpass) | Symmetric time-domain Gaussian kernel (`scipy.ndimage.gaussian_filter1d`; Colquhoun & Sigworth, 1995) with $-3\,\text{dB}$ lowpass $\sigma_{\text{LP}} = \frac{f_s}{2\pi f_c}\sqrt{\ln 2}$ and exact $-3\,\text{dB}$ highpass complement $\sigma_{\text{HP}} = \frac{f_s}{\sqrt{2}\pi f_c}\sqrt{-\ln(1 - 1/\sqrt{2})}$ |
| **Notch** (`notch_filter`) | Narrowband IIR notch (`scipy.signal.iirnotch(f_0 / f_{\text{Nyq}}, Q)`) converted via `tf2zpk` -> `zpk2sos` |
| **Comb** (`comb_filter` / `multi_harmonic_notch`) | DC-preserving sparse harmonic notch comb (`scipy.signal.iircomb(f_0, Q, ftype="notch", fs=fs)` evaluated directly via `_filtfilt_comb_safe` without degree-$N$ companion-matrix root finding), with cascaded `notch_filter` when `max_harmonics` is specified |

**BLAS-safe zero-phase SOS filtering (`_sosfiltfilt_safe`):** All SOS IIR filters
execute forward-backward zero-phase filtering without calling
`scipy.signal.sosfilt_zi` / `numpy.linalg.solve` (preventing misaligned-buffer
BLAS `SIGBUS` faults on macOS ARM64). `_compute_sos_zi_safe` solves each
Direct-Form II Transposed biquad's steady-state state vector $\mathbf{z}_i$ in
closed form:

$$
y_{\text{ss}} = s \cdot \frac{b_0 + b_1 + b_2}{1 + a_1 + a_2},
\qquad
z_1 = b_2 s - a_2 y_{\text{ss}},
\qquad
z_0 = b_1 s - a_1 y_{\text{ss}} + z_1
$$

The signal is padded at both ends by odd reflection of length
$L_{\text{pad}} = \min\bigl(3(2 N_{\text{sections}} + 1),\; N - 1\bigr)$
($x_{\text{left}} = 2x_0 - x_{L_{\text{pad}}:0:-1}$,
$x_{\text{right}} = 2x_{N-1} - x_{N-2:N-L_{\text{pad}}-2:-1}$), filtered forward
and backward via `scipy.signal.sosfilt` seeded with $\mathbf{z}_{\text{ss}} x_{\text{pad}}[0]$,
and trimmed back to $N$ samples, eliminating boundary step transients on
non-zero resting potentials (e.g., $-70\,\text{mV}$).

**Registered batch/CLI preprocessors (`core/analysis/preprocessing.py`):** Seven
processors are registered via `@AnalysisRegistry.register_processor` so
`BatchAnalysisEngine` and `synaptipy-batch` execute identical preprocessing
pipelines: `baseline_subtraction`, `lowpass_filter`, `highpass_filter`,
`bandpass_filter`, `notch_filter`, `comb_filter`, and `detrend_filter`.

### 14.2 Baseline subtraction

| Method | Formula |
|--------|---------|
| `mode` | $V' = V - \operatorname{mode}(\operatorname{round}(V_{\mathcal{W}}, d))$ (full trace or optional window $\mathcal{W}$) |
| `mean` | $V' = V - \bar{V}$ (full trace or optional window $\mathcal{W}$) |
| `median` | $V' = V - \operatorname{median}(V_{\mathcal{W}})$ (full trace or optional window $\mathcal{W}$) |
| `linear` / `detrend` | $V' = V - (\beta_0 + \beta_1 t)$ via `scipy.signal.detrend(..., type="linear")` |
| `region` | $V' = V - \bar{V}_{\mathcal{W}}$ for user-specified $[t_{\text{start}}, t_{\text{end}}]$ |
| `constant` | $V' = V - c$ (`offset_value`, in `baseline_subtraction` batch processor) |

### 14.3 Artifact blanking (`blank_artifact`)

For stimulus artifact suppression over $[t_{\text{onset}}, t_{\text{onset}} + \text{duration\_ms}/1000)$,
three replacement modes are available:

| Method | Description |
|--------|-------------|
| `hold` | Replace artifact window with the last pre-artifact sample value $V[i_{\text{start}} - 1]$ |
| `zero` | Set all samples in the artifact window to `0.0` |
| `linear` | Linearly interpolate (`numpy.linspace`) between $V[i_{\text{start}} - 1]$ and $V[i_{\text{end}}]$ |

### 14.4 Trace quality assessment (`check_trace_quality`)

- **Baseline drift:** OLS regression slope over the full trace (`scipy.stats.linregress`), flagged when total drift exceeds `5.0 * rms_noise` (evaluated against the detrended RMS noise floor rather than raw `std(data)`).
- **RMS noise:** Root-mean-square of the linearly detrended trace.
- **Line noise (50/60 Hz):** Welch PSD (`scipy.signal.welch`, Hann window, `nperseg = min(N, max(4096, round(fs)))` for $\le 1\,\text{Hz}$ bin resolution; Welch, 1967) comparing mean power within $\pm 2\,\text{Hz}$ of 50 Hz and 60 Hz against flanking $[f_0 - 10, f_0 - 2) \cup (f_0 + 2, f_0 + 10]\,\text{Hz}$ reference bands (flagged when ratio $> 10$).
- **Low-frequency instability:** Forward 2nd-order `< 1 Hz` Butterworth SOS filter (`sosfilt`), flagged when low-frequency variance exceeds $2\times$ high-frequency variance.

---

## 15. Advanced Biophysics (Publication Audit)

### 15.1 Voltage-Clamp Series Resistance and Dual Membrane Capacitance

Classical area-under-the-curve (AUC) $C_m$ estimation can deviate under
uncompensated series resistance or slow leak currents, while rectifying
$|\Delta I(t)|$ before integration converts zero-mean thermal noise into
positive capacitance bias (Lindau & Neher, 1988; Marty & Neher, 1995;
Taylor, 2012). `calculate_capacitance_vc` extracts both exponential-fit and
signed charge-integral estimates from $\Delta I(t)$:

**Step 1 - Polarity-oriented unrectified decay fit and back-extrapolated $R_s$ (`capacitance_pf`, `series_resistance_mohm`):**

A mono-exponential $s \cdot \Delta I(t) = A \exp(-(t - t_{\text{peak}}) / \tau_{\text{trans}})$
($s = \operatorname{sign}(\Delta I(t_{\text{peak}}))$) is fitted from the
transient peak onward (`scipy.optimize.curve_fit`, `maxfev=2000`, using the last
20% of the transient window for steady-state subtraction $I_{\text{ss}}$). When
$0 < t_{\text{peak}} - t_0 \le 2\tau_{\text{trans}}$, initial current at step
onset is back-extrapolated via $I_0 = A \exp((t_{\text{peak}} - t_0)/\tau_{\text{trans}})$:

$$
R_s \;[\text{M}\Omega] = \frac{|\Delta V \;[\text{mV}]|}{I_0 \;[\text{pA}]} \times 10^{3},
\qquad
C_m \;[\text{pF}] = \frac{\tau_{\text{trans}} \;[\text{s}]}{R_s \;[\text{M}\Omega] \times 10^{6}} \times 10^{12}
$$

If the exponential fit fails or fewer than 4 decay samples are available,
`capacitance_pf` falls back automatically to the signed trapezoidal charge integral.

**Step 2 - Unconditional signed charge-integral capacitance (`capacitance_charge_pf`):**

$$
C_{m,\text{charge}} \;[\text{pF}] =
\frac{\left|\int_{t_0}^{t_1} \Delta I(t) \cdot 10^{-12}\,dt\right|}{|\Delta V| \cdot 10^{-3}} \times 10^{12}
$$

Both `capacitance_pf` and `capacitance_charge_pf` are always returned alongside
`series_resistance_mohm` so analysts can cross-check single-compartment fit
assumptions against total capacitive charge transfer.

### 15.2 AP Threshold: Backward $dV/dt$ Crossing on Bessel-Filtered Voltage

*(Default threshold $\theta_{dV/dt} = 20\,\text{V/s}$, Bean, 2007; configurable
window-edge artifact ceiling `dvdt_artifact_ceiling_vs`, default `1000 V/s`,
above physiological mammalian cortical upstrokes, Gouwens et al., 2019.)*

Synaptipy filters the trace with a 4th-order 9.9 kHz zero-phase Bessel low-pass
filter (when $9.9\,\text{kHz} < f_{\text{Nyquist}}$), computes
$dV/dt = \nabla V_{\text{filt}} / \Delta t$, locates the upstroke velocity
maximum $k_{\max} = \arg\max (dV/dt)$ within `onset_lookback`, and scans
**backward** from $k_{\max}$ to the last sample strictly below $\theta_{dV/dt}$,
selecting the next sample ($\ge \theta_{dV/dt}$) as the discrete onset index and
applying sub-sample linear interpolation between $k_{\text{thresh}} - 1$ and
$k_{\text{thresh}}$ at $\theta_{dV/dt}$:

$$
k_{\text{thresh}} = \min\!\Bigl(N_{\text{lookback}} - 1,\; 1 + \max\bigl\{ k \le k_{\max} : \tfrac{dV}{dt}[k] < \theta_{dV/dt} \bigr\}\Bigr)
$$

Scanning backward from $k_{\max}$ (rather than forward from the start of the
lookback window) prevents pre-spike noise or preceding repolarisation transients
from triggering premature threshold crossings. Second-derivative curvature
methods ($d^2V/dt^2$, Sekerli et al., 2004) are intentionally not used in
Synaptipy because double differentiation amplifies high-frequency discretisation
noise and shifts apparent threshold during $\text{Na}^+$ channel inactivation
(Henze & Buzsaki, 2001).

### 15.3 Separation of Fast AHP and Medium AHP

A single AHP measurement conflates fast ($\text{K}_V$, BK channels) and medium
($\text{K}_{\text{Ca}}$, SK channels) repolarisation dynamics. Two independent
window minima are evaluated on raw voltage:

| Metric | Window | Dominant channel |
|---|---|---|
| `fahp_depth` | 1-5 ms post-peak | $\text{K}_V3$ and BK $\text{Ca}^{2+}$-activated $\text{K}^+$ channels (Storm, 1987) |
| `mahp_depth` | 10-50 ms post-peak | SK / IK $\text{Ca}^{2+}$-activated $\text{K}^+$ channels (Sah & Faber, 2002) |

$$
\text{fAHP depth} = V_{\text{threshold}} - \min_{t \in [t_{\text{peak}}+1\text{ ms},\; t_{\text{peak}}+5\text{ ms})} V(t)
$$

$$
\text{mAHP depth} = V_{\text{threshold}} - \min_{t \in [t_{\text{peak}}+10\text{ ms},\; t_{\text{peak}}+50\text{ ms})} V(t)
$$

Positive depth indicates hyperpolarisation below AP threshold.

### 15.4 Multi-Kernel Dendritic Tolerance in Template Matching

Cable theory predicts that synaptic currents arriving at distal dendrites appear
2-3x slower at the soma due to passive RC cable filtering (Rall, 1967;
Major et al., 1994). `detect_events_template` generates a bank of kernels (either
`"bi-exponential"` or `"mono-exponential"` via `kernel_shape`) by scaling
$\tau_{\text{decay}}$ across user-configurable `kernel_multipliers`
$\{m_1, \ldots, m_K\}$ (default `[1.0, 2.0, 3.0]`):

$$
\tilde{k}_s(t) = \exp\!\bigl(-t / (s \cdot \tau_{\text{decay}})\bigr) - \exp\!\bigl(-t / \tau_{\text{rise}}\bigr),
\qquad
k_s(t) = \frac{\tilde{k}_s(t)}{\max_t |\tilde{k}_s(t)|},
\quad s \in \{m_1, \ldots, m_K\}
$$

Each **unit-peak-normalised** kernel is cross-correlated (`fftconvolve` with
$k_s[::-1]$) against the baseline-corrected trace, z-scored independently via
`1.4826 * MAD`, peak-aligned to the primary ($m_1$) kernel offset, and combined
pointwise:

$$
z_{\text{combined}}(t) = \max_{s \in \{m_1, \ldots, m_K\}} z_{s,\text{aligned}}(t)
$$

Peak detection runs on $z_{\text{combined}}$ at `threshold_sd` (default `4.0`)
with minimum distance `min_event_distance_ms` (defaulting to $\tau_{\text{decay}}$
when `0.0`), capturing both fast somatic and slowed distal dendritic events in a
single pass.

### 15.5 N-Pulse PPR with Iterative Cumulative Decay Subtraction

*(Zucker & Regehr, 2002; Regehr, 2012; Thanawala & Regehr, 2013;
Wesseling & Lo, 2002.)*

`calculate_n_pulse_ratio` supports $N \ge 2$ stimulus pulses:

1. Measure $\text{bl}_1$ (mean resting baseline over `baseline_window_ms` before
   stimulus 1).
2. For pulse $i = 1, \ldots, N$:
   - Locate raw extremum $V_{i,\text{peak}}$ at timestamp $t_{\text{peak},i}$ in
     $[t_{\text{stim},i} + t_{\text{blank}},\; t_{\text{stim},i} + T_{\text{resp}}]$.
   - Evaluate the cumulative residual from all prior fitted decays **at
     $t_{\text{peak},i}$**:
     $$
     \rho_i(t_{\text{peak},i}) = \sum_{j=1}^{i-1} \bigl[f_j(t_{\text{peak},i}) - \text{bl}_1\bigr]
     $$
   - Compute the corrected amplitude:
     $$
     R_{i,\text{corrected}} =
     \begin{cases}
       (\text{bl}_1 - V_{i,\text{peak}}) + \rho_i(t_{\text{peak},i}) & \text{(negative polarity)} \\
       (V_{i,\text{peak}} - \text{bl}_1) - \rho_i(t_{\text{peak},i}) & \text{(positive polarity)}
     \end{cases}
     $$
   - Subtract $\rho_i(t)$ from the raw trace over the decay-fit window
     $[t_{\text{stim},i} + t_{\text{fit,from}},\; \min(t_{\text{stim},i+1},\, t_{\text{end}}))$
     and fit $f_i(t)$ (Section 15.6).
3. Normalise all corrected amplitudes to pulse 1:
   $$
   \text{ratio}_i = \frac{R_{i,\text{corrected}}}{R_{1,\text{corrected}}}
   $$

### 15.6 Decay Fitting - Bi-Exponential with Mono-Exponential Fallback

Each pulse's isolated decay tail ($\ge 8$ samples) is first fitted with a
5-parameter **bi-exponential** model (`curve_fit`, `maxfev=4000`):

$$
f(t) = A_f \exp(-t / \tau_f) + A_s \exp(-t / \tau_s) + c
$$

If convergence fails, covariance is non-finite, or fewer than 8 samples span the
window ($\ge 4$ samples), the implementation falls back to the mono-exponential
model $A \exp(-t/\tau) + c$ (`maxfev=3000`). For bi-exponential fits, the
reported dominant $\tau$ is the amplitude-weighted mean time constant:

$$
\tau_{\text{dominant}} = \frac{|A_f| \tau_f + |A_s| \tau_s}{|A_f| + |A_s|}
$$

### 15.7 Quiescent Baseline RMS Detrending (`find_quiescent_baseline_rms`)

`find_quiescent_baseline_rms` estimates the thermal/electronic background noise
floor for `detect_events_threshold` (`use_quiescent_noise_floor=True` default)
without requiring a manually selected event-free pre-window:

1. **20 ms 50%-overlapping sliding windows:** Advances a window of length
   $W = \max(2, \lfloor \texttt{window\_ms} \cdot 10^{-3} f_s \rfloor)$ samples
   (default `window_ms = 20.0 ms`, i.e., 200-1,000 samples at 10-50 kHz) in
   steps of $S = \max(1, \lfloor W / 2 \rfloor)$ across the **entire** trace:
   $\mathcal{W}_k = \{i : kS \le i < kS + W\}$.
2. **Per-window linear detrending:** Applies
   `scipy.signal.detrend(data[W_k], type="linear")` to each candidate window
   before evaluating variance, removing slow baseline drift (pipette drift,
   bath wash-in ramps) so low-frequency ramps do not inflate local variance.
3. **Global minimum-variance selection and RMS floor:** Selects the single
   quietest detrended window $k^* = \arg\min_k \operatorname{Var}(\tilde{x}_k)$
   across the recording and returns its root-mean-square, floored at
   `NOISE_FLOOR_MIN_RMS = 1e-6`:
   $$
   \hat{\sigma}_{\text{noise}} = \max\!\left(10^{-6},\; \sqrt{\frac{1}{W} \sum_{i \in \mathcal{W}_{k^*}} \tilde{x}_i^{\,2}}\right)
   $$

Because a 20 ms window fits cleanly inside inter-event intervals even during
moderate spontaneous miniature synaptic activity, selecting $\arg\min_k \operatorname{Var}(\tilde{x}_k)$
isolates quiescent baseline thermal noise without iterative peak-to-peak
rejection thresholds.

---

## 16. Immutable Trace Correction Pipeline

**Module:** `core/processing_pipeline.py` | **Function:** `apply_trace_corrections`

To prevent order-dependent preprocessing artifacts, `apply_trace_corrections()`
enforces a strict **five-step sequence (Steps A -> B -> C -> D -> E)**
unconditionally:

### Step A - Unit-Aware Liquid Junction Potential (LJP) Subtraction

Applied only to voltage channels (skipped with a warning if `units` indicates a
current channel such as `pA`, `nA`, or `A`), scaling `ljp_mv` to match the
channel's voltage unit:

$$
V_{\text{true}}(t) =
\begin{cases}
V_{\text{recorded}}(t) - \text{LJP}_{\text{mV}} & \text{if units in } \{\texttt{mV}\} \\
V_{\text{recorded}}(t) - 10^{-3}\,\text{LJP}_{\text{mV}} & \text{if units in } \{\texttt{V}\} \\
V_{\text{recorded}}(t) - 10^{3}\,\text{LJP}_{\text{mV}} & \text{if units in } \{\texttt{uV}\}
\end{cases}
$$

> **Biophysical limitations of post-hoc LJP subtraction:** Subtracting a scalar
> LJP corrects reported passive membrane potentials (RMP, $R_{\text{in}}$,
> $\tau$), but does **not** retroactively alter the transmembrane voltage that
> voltage-gated channels ($\text{Na}^+$, $\text{K}^+$, $\text{Ca}^{2+}$)
> experienced during acquisition. Large uncorrected LJPs ($> 10\,\text{mV}$) or
> conductance calculations $I = g(V - E_{\text{rev}})$ must account for LJP in
> experimental interpretation (Barry & Lynch, 1991; Neher, 1992).

### Step B - P/N Leak Subtraction

*(Armstrong & Bezanilla, 1977; Bezanilla & Armstrong, 1977.)*

$$
I_{\text{corrected}}(t) = I_{\text{signal}}(t)
 - p \cdot \frac{1}{K} \sum_{k=1}^{K} I_{\text{leak},k}(t)
$$

where $K$ is the number of sub-threshold P/N sweeps (`pn_traces`) and $p$ is
`pn_scale` (default `1.0`).

### Step C - Pre-Event Scalar Noise-Floor Zeroing

$$
V'(t) = V_{\text{corrected}}(t) - \operatorname{median}_{t \in \mathcal{W}_{\text{pre}}} V_{\text{corrected}}(t)
$$

Subtracts the scalar median over `pre_event_window_s = (t_start, t_end)` after
Steps A and B.

### Step D - Pre-Filter Artifact Blanking and `AnalysePPR` Wavelet + Bi-Exponential Template Subtraction

**Modules:** `core/processing_pipeline.py`, `core/artifact_subtraction.py`, `core/analysis/synaptic_events.py`

For each stimulus artifact descriptor in `artifact_interp_steps`, Step D supports
either linear/hold blanking (`signal_processor.blank_artifact`, linearly
interpolating $[t_0, t_0 + d/1000)$ prior to Step E digital filtering to prevent
Gibbs ringing) or full template subtraction via
`subtract_stimulus_artifacts_analyseppr` (`method="analyseppr"` or
`"analyseppr_pass2"`, also exposed interactively under **Reject Stimulus Artifacts**
across all Synaptic Events and Evoked Responses sub-tabs):

1. **Cubic spline upsampling (`interpolate_to_spline`):** Sweeps and time vectors
   are resampled by factor $U$ (default $U = 10$) using not-a-knot cubic splines
   (`scipy.interpolate.CubicSpline(..., bc_type="not-a-knot")`), and stimulus peak
   indices $p_k$ are aligned within $\pm 10 U$ samples on the ensemble median
   reference trace.
2. **Ensemble median fast core and cross-episode variance:** Stimulus-aligned
   episodes $\mathbf{X} \in \mathbb{R}^{L \times M}$ (spanning $5 U$ samples before
   each peak through the minimum inter-stimulus interval $L = \Delta p_{\min} + 1$)
   yield the polarity-oriented ensemble median $\mathbf{m}$ (with slow capacitive
   tail oriented $\le 0$). After masking the initial fast spike $[1 : i_{\text{init}}]$
   and refining the fast-core boundary $i_{\text{min}}$ from the top-3 prominence
   local minima (`prominence_local_minima`, advancing to $0.9\,m(i_{\text{min}})$),
   cross-episode sample standard deviation is baseline-zeroed at its 10th
   percentile:
   $$
   \sigma_{\text{ev}}(j) = \sqrt{\frac{1}{M_j - 1} \sum_{k} \bigl(X_{j,k} - \bar{X}_j\bigr)^2} - P_{10}\!\bigl(\sigma_{\text{ev}}\bigr)
   $$
3. **Orthogonal Symlet-4 (`sym4`) 5-level DWT onset (`find_onset_with_wavelet`):**
   $\sigma_{\text{ev}}$ is decomposed through a 5-level discrete wavelet transform
   using the 8-tap orthogonal Daubechies least-asymmetric `sym4` quadrature mirror
   filter bank with half-point symmetric boundary extension (`sym4_wavedec`),
   reconstructed to scale $s \in \{3, 4\}$ approximation coefficients
   (`sym4_appcoef`), smoothed with a shrinking-edge sliding median of width $3 U$
   (`matlab_movmedian`), and minimum-subtracted to $\tilde{\mathbf{c}}$. Postsynaptic
   event onset $i_{\text{onset}}$ is located at the first coefficient index $\ge \lfloor i_{\text{min}}/5 \rfloor + 1$
   exceeding $3\,\operatorname{std}(\tilde{\mathbf{c}}, \text{ddof}=1)$ (falling back
   to the $20\%$ baseline-to-peak rise crossing when low-SNR responses remain below
   $3\,\text{SD}$).
4. **Leverage-adjusted IRLS Tukey bisquare bounded bi-exponential solver (`fit_exp2_tukey_bisquare`):**
   Samples inside the fast core $[1 : i_{\text{min}}]$, biological response window
   $[i_{\text{onset}} : L - 50 U]$, and trailing boundary $[L - 100 : L]$ are
   excluded so only the pure pre-onset capacitive shoulder and late post-response
   tail are fitted to:
   $$
   f(t; a, b, c, d) = a e^{b t} + c e^{d t}, \qquad a \le 0,\; b \le 0,\; c \le 0,\; d \le 0
   $$
   At each Iteratively Reweighted Least Squares (IRLS) step, Trust-Region Reflective
   nonlinear least squares (`scipy.optimize.least_squares(..., method="trf")` with
   exact analytic $N \times 4$ Jacobian $\mathbf{J} = \mathbf{Q}\mathbf{R}$) updates
   parameters using leverage-adjusted residuals
   $r_{\text{adj}, i} = r_i / \sqrt{1 - h_i}$ ($h_i = \sum_q Q_{iq}^2$), MAD scale
   $\hat{s} = \operatorname{median}(|r_{\text{adj}}|_{(5):}) / 0.6745$, and Tukey
   bisquare weights ($c_{\text{bi}} = 4.685$):
   $$
   w_i = \begin{cases}
   \bigl(1 - u_i^2\bigr)^2 & |u_i| < 1 \\
   0 & |u_i| \ge 1
   \end{cases}, \qquad u_i = \frac{r_{\text{adj}, i}}{4.685\,\hat{s}}
   $$
5. **Fast-core stitching, least-squares access-resistance rescaling, and Pass-2 residual:**
   The template preserves $\mathbf{m}_{1:i_{\text{min}}-1}$ over the fast core and
   stitches $f(t)$ for $t \ge i_{\text{min}}$ (evaluating $f(t)$ out to $5 L$ on the
   final pulse of each sweep). Each episode's fast-core projection
   $$
   \alpha_k = \frac{\mathbf{m}_{1:i_{\text{min}}}^\top \mathbf{X}_{1:i_{\text{min}},\, k}}{\mathbf{m}_{1:i_{\text{min}}}^\top \mathbf{m}_{1:i_{\text{min}}}}
   $$
   is block-median smoothed across pulses within each sweep to track access-resistance
   drift. When Pass-2 correction is active, the median residual
   $\mathbf{r}_{\text{pass1}} = \operatorname{nanmedian}(\mathbf{X} - \alpha \hat{\mathbf{m}})$
   is zeroed for $j \ge i_{\text{onset}}$ (preserving the biological response) and
   subtracted before cubic-spline downsampling back to the native time grid.

### Step D.2 - Variance-Guided Spike and Synaptic Event Separation

When suprathreshold action potentials ride on postsynaptic potentials (`ignore_spikes=True`),
spikes and synaptic events retain separate identities (`extract_separated_spikes_summary`
and `characterize_detected_events`):

- **Takeoff, shoulder boundaries, and baseline calculation windows:** Full-trace `sym4` level-3 wavelet approximation
  envelopes (`compute_trace_variance_profiles`) and cross-spike ensemble standard
  deviation wavelet onsets (`_estimate_ensemble_spike_shoulder_n`) locate AP takeoff
  $s_i$ and the post-repolarization transition $e_i$ back onto the underlying PSP
  shoulder without letting spikes bias `Individual`, `Per-Trial (Recording Start)`, or `Extrapolated Decay` baselines.
  `estimate_trial_resting_baseline_with_window` anchors `Per-Trial (Recording Start)` strictly at the quietest unmasked
  recording-start window and falls back to that floor in `Extrapolated Decay` whenever a spontaneous spike precedes the
  first stimulus; the exact baseline calculation window(s) (`_baseline_calc_windows`) and sampled trace segment(s) are
  overlaid directly on the plot in green (`#2ca02c`).
- **Two-stage peak discovery, sequential curve peeling, and dual peak reporting:**
  To prevent events close to an action potential or close to a preceding synaptic event from being masked by raw
  saddle dips or rolling-median suppression, detection proceeds in two stages (`_discover_segment_candidates` and
  `_evaluate_peeled_candidate`). First, every unmasked segment is scanned for both low-prominence local maxima and
  non-reversing concave-downward inflection domes (prominent positive peaks in smoothed $dV/dt$ followed by steepening
  downward slopes, which cannot occur on passive multi-exponential decay by Bernstein's theorem). Second, candidates are
  traversed chronologically while maintaining a live subtracted envelope $B_k(t)$ combining each preceding spike's
  intrinsic bare-spike fall-off (`_estimate_intrinsic_spike_adp_cap` and 35th-percentile intrinsic spike decay $\tau$)
  and each preceding accepted event's fitted decay curve. During characterization (`_LiveExtrapSynchronizer`,
  `_relocalize_peeled_peak`), peaks and takeoff feet are localized on $R_k(t) = s_{\text{pol}}(V_{\text{raw}}(t) - B_k(t))$,
  and every event reports both its observed summated peak on the raw trace (`event_raw_summated_peaks`, GUI column
  `Summated Peak`) and its isolated amplitude projected onto $V_{\text{rest}}$ (`event_peeled_rest_peaks`, GUI column
  `Peeled Peak (Rest)`).
- **Rounded-crest decay fitting (`<= +0.1%` peak cap), purple spike fall-off AUCs, and sharp-cut override:**
  Subthreshold and reconstructed post-peak decays are fitted with the $C^1$-continuous rounded-crest kernel
  $A(\tau_d e^{-t/\tau_d} - \tau_c e^{-t/\tau_c})/(\tau_d - \tau_c)$ under a strict peak-amplitude ceiling
  $A \le 1.001\,\text{amp}$ (`_fit_rounded_crest_decay`, with upper-$\tau_d$ regularization on interrupted decay
  segments and zero-crossing truncation in `_fit_post_spike_decay_tau`), coupled to a sigmoidal-foot rising phase
  $(1 - (1 - s)^q)^p$. Every masked spike renders its smooth post-shoulder exponential fall-off curve and fitted purple
  AUC (`#9467bd`, `build_blanked_spike_overlays`, `separated_spike_aucs`), which is excluded underneath overlaid orange
  synaptic event curves in `Extrapolated Decay` and `Spike Tail Subtracted (Fit to Baseline)`. In `Sharp Vertical Cut`
  (`_build_sharp_vertical_cut_waveform` and `_truncate_prior_sharp_cut_at_foot`), everything to the left of the vertical
  cut is ignored (`0` event area), and to the right of the cut the synaptic event's rise-and-fall AUC overrides the full
  area down to the floor baseline without horizontal tail splitting. Both waveforms and separated spike records export
  via `<stem>_events.csv`, `<stem>_spikes.csv`, `<stem>_cleaned_trace.csv`, and NWB
  `{channel}_{analysis}_spikes` `DynamicTable` containers.
- **Boundary and acquisition edge-case guards:** Non-finite (`NaN`/`Inf`) samples from ragged NWB sweeps or amplifier
  dropouts are linearly interpolated and masked prior to filtering, baseline estimation, and event detection
  (`_sanitize_nonfinite_trace`). When manual stimulus timing (`stim_start_s` or `stim1_onset_s`) is entered relative to
  sweep onset (`0 <= s_0 < t_0`) on a recording whose time vector starts at $t_0 > 0$, onsets are automatically aligned
  by $+t_0$ (`_align_manual_onsets_to_time_origin`). For hyperpolarizing current-clamp IPSP detection
  (`polarity="negative"`) in the presence of positive-going action potentials, opposite-polarity depolarizing ADP
  repolarizations back toward $V_{\text{rest}}$ are clamped at the pre-spike floor so passive spike recovery is never
  misclassified as an IPSP.

### Step E - Signal Filtering and Reference / Blocker Trace Subtraction

Applies any filter steps in `filter_steps` and optional cross-recording
pharmacological subtraction (`reference_subtraction`) via
`SignalProcessingPipeline`. Running DSP filters after artifact blanking prevents
step transients from leak subtraction or stimulus artifacts from smearing into
biological waveforms. When a paired blocker or reference recording is active in
the global preprocessing pipeline (selected in the GUI dropdown or paired in
`BatchAnalysisEngine` via filename token replacement or a two-column
`control_file,reference_file` CSV manifest), each trial $k$ is subtracted in
one of two modes:

$$
\Delta I_k(t) =
\begin{cases}
I_{\text{ctrl},k}(t) - I_{\text{ref},k}(t) & \text{(}\texttt{mode="sweep\_by\_sweep"}\text{)} \\[6pt]
I_{\text{ctrl},k}(t) - \dfrac{1}{M}\displaystyle\sum_{j=1}^{M} I_{\text{ref},j}(t) & \text{(}\texttt{mode="reference\_mean"}\text{)}
\end{cases}
$$

after verifying matching sampling rate and sweep length. Standalone reference
partner files matched in batch runs are automatically excluded from duplicate
primary rows, and the active partner is recorded in
`recording.metadata["processing_history"]` for NWB `/processing/preprocessing`
provenance.

---

## 17. 6-Module Analyser Architecture

The Synaptipy Analyser UI is structured around **six primary tabs**, each
corresponding to a module-level aggregator entry in `AnalysisRegistry`:

| Tab | Registry name | Label | Sub-analyses (21 total) |
|-----|--------------|-------|-------------------------|
| 1 | `passive_properties` | Intrinsic Properties | Baseline (RMP), Input Resistance, Tau (Time Constant), Sag Ratio (Ih), I-V Curve, Capacitance |
| 2 | `single_spike` | Spike Analysis | Spike Detection, Phase Plane |
| 3 | `firing_dynamics` | Excitability | Excitability, Burst Analysis, Spike Train Dynamics |
| 4 | `synaptic_events` | Synaptic Events | Event (Amplitude), Event (Template) |
| 5 | `evoked_responses` | Evoked Responses | Evoked, Paired-Pulse Ratio, Stimulus Train (STP) |
| 6 | `ion_channels` | Ion Channels | Activation (I-V & G-V), Inactivation (h_inf & Window), Dynamic Kinetics, Voltage Ramp (Continuous I-V & G-V), Unitary & Pharmacology |

Leaf registrations (e.g. `spike_detection`, `phase_plane_analysis`,
`ion_activation`) are covered by their parent module tab via
`MetadataDrivenAnalysisTab.get_covered_analysis_names()` and do not appear as
independent top-level tabs. Custom user plugins are appended after the six core
modules in alphabetical order.

---

## 18. Voltage-Clamp Ion Channel Biophysics and Unitary Analysis

**Package:** `core/analysis/ion_channels/` | **Parent registry name:** `ion_channels`

### 18.1 Command Potential Resolution, Leak Subtraction, and Clamp Corrections

Across multi-sweep voltage-clamp protocols, command potentials $V_{\text{cmd},k}$
are resolved in three-tier priority (`v_cmd_source="auto"`): (1) a recorded
secondary membrane-potential channel (`mV` or `V`), (2) embedded DAC command
waveforms or reconstructed ABF `EpochSections` step/ramp epochs, and (3) manual
step or ramp parameters (`start_v_mv`, `step_v_mv`, or
`ramp_v_start_mv`/`ramp_v_end_mv`).

1. **Subthreshold ohmic or P/N leak subtraction (`conditioning.py`):** When
   online leak subtraction was not active during acquisition, setting
   `leak_mode="linear_subthreshold"` fits ordinary least squares
   $I_{\text{leak}}(V) = V / R_{\text{leak}} + I_0$ over passive sweeps inside
   `[leak_v_min_mv, leak_v_max_mv]`, subtracts $I_{\text{leak}}(V_k)$ from all
   sweeps, and reports seal/leak resistance $R_{\text{leak}}$ in $\text{G}\Omega$.
   Setting `leak_mode="pn_subpulse"` zeroes each sub-pulse against its own pre-step baseline window before scaling and subtracting designated sub-pulse sweeps (Armstrong & Bezanilla, 1974), and `ljp_applied_mv` records the effective liquid-junction-potential offset applied once per run.
2. **Liquid junction potential and residual $R_s$ drop (`apply_clamp_corrections`):**
   Unshifted DAC or manual command voltages are corrected by session LJP
   ($V_m = V_{\text{cmd}} - V_{\text{LJP}}$; skipped when $V_{\text{cmd}}$ comes
   from a recorded voltage channel already LJP-corrected upstream). When
   `apply_rs_correction=True`, point-by-point uncompensated series-resistance
   voltage error is subtracted using $R_{s,\text{uncomp}} = R_s(1 - f_{\text{comp}})$:
   $$
   V_{\text{corr},k} = V_{m,k} - 10^{-3}\,I_k \, R_{s,\text{uncomp}}
   \qquad (I_k \text{ in pA},\; R_s \text{ in M}\Omega)
   $$
   Whenever $\max_k |10^{-3}\,I_k R_{s,\text{uncomp}}| > 5.0\,\text{mV}$, the
   result emits a non-blocking voltage-escape quality warning (Armstrong &
   Gilly, 1992). Enabling `normalize_cm=True` divides currents (`pA`) and
   conductances (`nS`) by cell capacitance $C_m$ (`pF`) to report current and
   conductance densities (`pA/pF`, `nS/pF`).

### 18.2 Step Activation (`ion_activation`) and Voltage Ramp (`ion_voltage_ramp`)

*(Hodgkin & Huxley, 1952; Goldman, 1943; Hodgkin & Katz, 1949; Hille, 2001.)*

After subtracting pre-step holding baseline and blanking capacitive transients
for `artifact_blanking_ms` after step onset, step responses $I_k$ (`inward_peak`,
`outward_peak`, `steady_state_mean`, or `abs_peak`) yield reversal potential
$E_{\text{rev}}$ via ohmic-branch linear zero-crossing interpolation
(`e_rev_mode="auto_zero_crossing"`) or a user-specified Nernst value
(`fixed_e_rev_mv`). Points within $|V_k - E_{\text{rev}}| < \Delta V_{\text{deadband}}$
(default `2.0 mV`) are masked before evaluating chord conductance:

$$
G(V_k) = \frac{I_k}{V_k - E_{\text{rev}}}
$$

Over `[fit_v_min_mv, fit_v_max_mv]`, `fit_model` fits one of three biophysical
models via bounded nonlinear least squares (`scipy.optimize.curve_fit`):

1. **Single Boltzmann (`single_boltzmann`):**
   $$
   G(V) = \frac{G_{\max}}{1 + \exp\!\bigl((V_{0.5} - V)/k\bigr)}
   $$
2. **Double Boltzmann (`double_boltzmann`):** Sum of two Boltzmann components
   $(G_{\max,1}, V_{0.5,1}, k_1)$ and $(G_{\max,2}, V_{0.5,2}, k_2)$ ordered by
   $V_{0.5,1} \le V_{0.5,2}$ for mixed low- and high-threshold conductances.
3. **Boltzmann-GHK current equation (`boltzmann_ghk`):** Direct fit to $I(V)$
   for strongly rectifying conductances (such as $\text{Ca}_V$ channels with
   asymmetric intra/extracellular concentrations $[S]_i, [S]_o$ and valence $z$):
   $$
   I(V) = \frac{P_{\max}}{1 + \exp\!\bigl((V_{0.5} - V)/k\bigr)} \cdot
   \frac{z^2 F^2 V}{R T} \,
   \frac{[S]_i - [S]_o \exp(-z F V / R T)}{1 - \exp(-z F V / R T)}
   $$
   evaluating the L'Hopital limit $P_{\max} z F ([S]_i - [S]_o)$ as $|V| \to 0$.

When `fit_step_kinetics=True`, active sweeps are fitted post-peak with mono- or
bi-exponential inactivation decay or a full Hodgkin-Huxley $m^p h$ envelope
$A(1 - e^{-t/\tau_m})^p (c + (1 - c)e^{-t/\tau_h})$, reporting persistent
fraction $I_{\text{ss}}/I_{\text{peak}}$ and $\tau(V)$. `ion_voltage_ramp`
applies the same leak, $E_{\text{rev}}$ deadband, and optional Boltzmann $G\text{-}V$
fitting continuously across `[ramp_start_s, ramp_end_s]`.

### 18.3 Steady-State Inactivation and Window Current (`ion_inactivation`)

Conditioning prepulse potentials $V_{\text{pre},k}$ in `[prepulse_start_s, prepulse_end_s]`
and raw test-pulse peak currents $I_{\text{test},k}$ in
`[test_start_s, test_end_s]` are fitted to an unnormalised Boltzmann upper asymptote $A_{\text{top}}$ and normalized as $h_k = I_{\text{test},k} / A_{\text{top}}$ (preventing sparse prepulse grids from pinning the largest sampled point to `1.0`), with an optional non-inactivating
pedestal $c \in [0, 1]$ (`non_inactivating_pct = 100 * c`):

$$
h_{\infty}(V) = c + \frac{1 - c}{1 + \exp\!\bigl((V - V_{0.5,\text{inact}})/k_{\text{inact}}\bigr)}
$$

(or a two-component sum when `fit_model="double_boltzmann"`). When
`show_window_current=True`, activation Boltzmann parameters
$(V_{0.5,\text{act}}, k_{\text{act}})$ (cached from `ion_activation` in the GUI,
entered manually, or paired by cell prefix in `BatchAnalysisEngine`) define the
persistent window open-probability envelope:

$$
P_{\text{window}}(V) = m_{\infty}(V) \cdot h_{\infty}(V),
\qquad
m_{\infty}(V) = \frac{1}{1 + \exp\!\bigl((V_{0.5,\text{act}} - V)/k_{\text{act}}\bigr)}
$$

reporting peak window voltage $V_{\text{win,peak}}$, maximum overlap probability
$P_{\text{win,max}}$, and integrated window area $\int P_{\text{window}}(V)\,dV$
(in $\text{mV}$).

### 18.4 Dynamic Kinetics (`ion_dynamic_kinetics`)

Controlled by `protocol_mode`:

1. **Tail currents (`tail_currents`):** Mono-exponential relaxation in
   `[tail_start_s + t_blank, tail_end_s]` is back-extrapolated to exact step
   offset `tail_start_s` to recover instantaneous tail current $I_{\text{tail}}(0)$
   and deactivation time constant $\tau_{\text{deact}}$. In `constant_tail_gv`
   mode, normalized $I_{\text{tail}}(0)$ vs. prepulse $V_{\text{step}}$ is fitted
   with a Boltzmann curve (driving-force-independent activation $G\text{-}V$);
   in `variable_tail_deact` mode, $\tau_{\text{deact}}(V_{\text{tail}})$ and tail
   zero-crossing $E_{\text{rev,tail}}$ are extracted, gating `mean_tau_deact_ms` on active tails whose peak amplitude reaches at least $3\,\text{RMS}_{\text{noise}}$ and $10\%$ of the maximum tail current.
2. **Recovery from inactivation (`recovery_inactivation`):** Per-sweep Pulse-1
   and variable-$\Delta t$ Pulse-2 windows are detected automatically from
   command-epoch transitions (falling back to `initial_delta_t_ms + k * step_delta_t_ms`),
   fitting fractional recovery $I_2 / I_1(\Delta t)$ to mono-exponential
   $P_{\text{max}} - A e^{-\Delta t / \tau_{\text{rec}}}$ or bi-exponential
   $P_{\text{max}} - A_f e^{-\Delta t / \tau_{\text{fast}}} - A_s e^{-\Delta t / \tau_{\text{slow}}}$.
3. **Use-dependence (`use_dependence`):** Across intra-sweep or one-pulse-per-sweep
   repetitive trains ($n = 1, \ldots, N$), pulse peaks normalized to pulse 1
   ($I_n / I_1$) quantify cumulative frequency-dependent attenuation (`in_i1_final`,
   `attenuation_pct`) and exponential train decay constant $\tau_{\text{train}}$
   (in pulses).

### 18.5 Unitary Channels and Pharmacology (`ion_unitary_pharmacology`)

Controlled by `sub_mode`:

1. **Wash-in diary and Hill $\text{IC}_{50}$ (`wash_in_diary_hill`):** Plots
   response amplitude and holding baseline stability against per-sweep hardware
   timestamps `channel.t_starts` (or `k * sweep_interval_s`). When concentration
   epochs are supplied in `dose_epochs` (e.g. `0:1-5, 0.3:6-10, 1:11-15, 10:16-20`),
   mean epoch amplitudes are fitted to the 4-parameter Hill-Langmuir equation:
   $$
   I(C) = I_{\min} + \frac{I_{\max} - I_{\min}}{1 + (C / \text{IC}_{50})^{n_H}}
   $$
2. **Non-stationary noise analysis (`nonstationary_noise`, Heinemann & Conti, 1992):**
   Across $M \ge 5$ repeated sweeps, pairwise-difference ensemble variance
   eliminates linear run-down drift:
   $$
   \sigma^2(t) = \frac{1}{2(M - 1)} \sum_{k=1}^{M-1} \bigl[I_{k+1}(t) - I_k(t)\bigr]^2
   $$
   Pair-count-weighted binning of $\sigma^2(t)$ against $|\langle I(t) \rangle|$ over the monotonic
   post-peak decay phase (emitting a rundown warning when first-to-last sweep peak current drifts by $> 15\%$) fits the binomial variance-mean parabola:
   $$
   \sigma^2(\langle I \rangle) = i\,\langle I \rangle - \frac{\langle I \rangle^2}{N} + \sigma_0^2
   $$
   yielding unitary current $i$ (`pA`), chord conductance
   $\gamma = 1000\,|i| / |V - E_{\text{rev}}|$ (`pS`), functional channel count
   $N$, and maximum open probability $P_{o,\max} = |\langle I \rangle|_{\max} / (|i| N)$.
3. **Single-channel patch analysis (`single_channel_patch`, Sigworth & Sine, 1987; Colquhoun & Sigworth, 1995):**
   - **All-points Gaussian mixture EM:** Fits a $K$-component ($K \in \{2, 3, 4\}$)
     1-D Gaussian mixture by expectation-maximization on 200-bin amplitude
     histograms to estimate closed baseline $\mu_0$, open level(s) $\mu_1, \ldots$,
     unitary amplitude $i = \mu_1 - \mu_0$, and closed-state noise $\sigma_0$.
   - **50% threshold idealization with filter dead-time resolution:** Assigns
     discrete states across half-amplitude midpoints $\frac{1}{2}(\mu_m + \mu_{m+1})$
     and merges brief sub-resolution flickers shorter than the Colquhoun-Sigworth
     $-3\,\text{dB}$ filter dead time $t_d = \max(\texttt{dead\_time\_us}\cdot 10^{-6},\; 0.179 / f_c)$,
     computing $NP_o = \frac{1}{L}\sum_{n=1}^{L} s_n$, opening frequency, and
     mean open/closed durations.
   - **Sigworth-Sine log-dwell histogram and dead-time MLE:** Excludes sweep-boundary right-censored first and last intervals prior to dwell estimation, reports the dead-time-corrected exponential maximum-likelihood mean dwell time $\hat{\tau} = \overline{\Delta t} - t_d$ (`tau_open_ms`, `tau_closed_ms`), and bins $\log_{10}(\Delta t_{\text{ms}})$
     with square-root ordinate $\sqrt{\text{count}}$ so exponential dwell-time
     components peak at $\Delta t = \tau_{\text{open}}$ and $\tau_{\text{closed}}$
     with uniform ordinate variance.

---

## 19. Unified Execution Kernel and Biophysical Aggregation Policies

**Modules:** `core/analysis/execution_kernel.py`, `core/analysis/protocol_averaging.py`, `core/averaging.py`

Interactive GUI tabs (`MetadataDrivenAnalysisTab`, `AnalysisPlotManager`), `BatchAnalysisEngine`, and headless/MCP execution (`execute_recording_analysis`) route parameter resolution, per-sweep preprocessing (`Trial QC -> Per-Sweep Preprocessing -> Time-Aligned Average`), and multi-trial aggregation through one Qt-free execution kernel. Every registered analysis declares an explicit `aggregation_policy`:

1. **`per_trial_features`** (`spike_detection`, `phase_plane_analysis`, `train_dynamics`, `burst_analysis`, `event_detection_threshold`, `event_detection_deconvolution`, `optogenetic_sync`): Because action potentials and spontaneous synaptic currents vary in latency across sweeps, `"average"` extracts features per eligible sweep first and pools them analytically. Event-level means and population standard deviations combine per-sweep triples $(n_k, \mu_k, \sigma_k)$ via the exact Huygens-Steiner parallel-axis variance decomposition:
   $$
   \mu_{\text{pool}} = \frac{\sum_k n_k \mu_k}{\sum_k n_k},
   \qquad
   \sigma_{\text{pool}}^2 = \frac{\sum_k n_k \bigl[\sigma_k^2 + (\mu_k - \mu_{\text{pool}})^2\bigr]}{\sum_k n_k}
   $$
   Inter-spike and inter-event intervals pool strictly within-sweep intervals (`cv`, `cv2`, `lv`, `median_iei_ms`), and `spike_detection` constructs a peak-aligned action-potential ensemble waveform ($\pm 2\,\text{ms}$ to $+5\,\text{ms}$ around each spike peak). An explicit opt-in `Waveform Average (Phase-Locked Only)` mode (`scope="waveform_average"` or `force_waveform_average=True`) forces time-domain waveform averaging with an attenuation warning.
2. **`phase_locked_waveform`** (`rmp_analysis`, `rin_analysis`, `tau_analysis`, `sag_ratio_analysis`, `capacitance_analysis`, `paired_pulse_ratio`, `stimulus_train_stp`): Averages conditioned sweeps aligned on a common relative physical time grid after verifying uniform command levels within $\max(0.5\,\text{pA}\text{ or }0.5\,\text{mV},\; 1\%$ of the protocol step span$)$ (`enforce_uniform_command_for_waveform_average`; the same guard blocks `reference_mean` subtraction across stepped command families). For `rmp_analysis` and `paired_pulse_ratio`, cross-sweep drift (`rmp_drift_rate_mv_per_sweep`) and ratio-of-means `ensemble_ppr_ratio_of_means` are attached from the underlying per-sweep ensemble.
3. **`multi_sweep_curve`** (`iv_curve_analysis`, `excitability_analysis`, `ion_activation`, `ion_inactivation`, `ion_dynamic_kinetics`, `ion_voltage_ramp`, `ion_unitary_pharmacology`): Collapses technical repeats per command step within each recording first so every cell receives equal weight before aligning matching command steps across files (`align_and_average_multi_sweep_protocols`; `excitability_analysis` extracts per-cell F-I curves prior to cross-cell step averaging).

**Ragged-duration overlap and digital TTL event-domain aggregation:** When sweeps differ in duration, `compute_time_aligned_average` truncates by default to the full-contributor overlap interval ($N(t) = N_{\text{included}}$) so mid-trace sweep dropouts cannot inject step discontinuities; setting `extend_ragged_tail=True` enables C0 baseline-matched tail extension across contributor boundaries. Digital TTL secondary channels (`is_likely_digital_ttl_channel`) never pass through analog `numpy.mean`; `aggregate_ttl_traces` extracts rising and falling edges per sweep and synthesizes clean binary pulses from median onset and offset timestamps while warning whenever onset jitter exceeds $2.0\,\text{ms}$.

---

## References

### Spike detection and AP threshold

- **Bean, B. P. (2007).** The action potential in mammalian central neurons.
  *Nature Reviews Neuroscience*, 8(6), 451-465.
  [doi:10.1038/nrn2148](https://doi.org/10.1038/nrn2148)
  - **Used in:** Default $dV/dt$ threshold (`20.0 V/s`) for spike detection and
    onset determination (Section 6.1, Section 6.2, Section 15.2).

- **Hodgkin, A. L., & Huxley, A. F. (1952).** A quantitative description of
  membrane current and its application to conduction and excitation in nerve.
  *Journal of Physiology*, 117(4), 500-544.
  [doi:10.1113/jphysiol.1952.sp004764](https://doi.org/10.1113/jphysiol.1952.sp004764)
  - **Used in:** Foundational biophysical basis for AP threshold detection,
    $dV/dt$ kinetics, and $\text{Na}^+$/$\text{K}^+$ conductance dynamics
    (Section 6, Section 15.2).

- **Naundorf, B., Wolf, F., & Volgushev, M. (2006).** Unique features of action
  potential initiation in cortical neurons. *Nature*, 440(7087), 1060-1063.
  [doi:10.1038/nature04610](https://doi.org/10.1038/nature04610)
  - **Used in:** Rapid cortical action potential onset dynamics and window-edge
    artifact ceiling rationale (`DVDT_ARTIFACT_CEILING_VS = 1000.0 V/s`,
    Section 6.2).

- **Sekerli, M., Del Negro, C. A., Lee, R. H., & Butera, R. J. (2004).**
  Estimating action potential thresholds from neuronal time-series: new metrics
  and evaluation of methodologies. *IEEE Transactions on Biomedical Engineering*,
  51(9), 1665-1672.
  [doi:10.1109/TBME.2004.827827](https://doi.org/10.1109/TBME.2004.827827)
  - **Referenced in:** Section 15.2 - methodological contrast for the
    $d^2V/dt^2$ maximum-curvature method that Synaptipy intentionally avoids in
    favour of backward $dV/dt$ crossing.

- **Henze, D. A., & Buzsaki, G. (2001).** Action potential threshold of
  hippocampal pyramidal cells in vivo is increased by recent spiking activity.
  *Neuroscience*, 105(1), 121-130.
  [doi:10.1016/S0306-4522(01)00167-1](https://doi.org/10.1016/S0306-4522(01)00167-1)
  - **Used in:** Motivation for per-spike dynamic threshold determination
    (Section 15.2).

### AHP, passive properties, and electrode corrections

- **Storm, J. F. (1987).** Action potential repolarization and a fast
  after-hyperpolarization in rat hippocampal pyramidal cells. *Journal of
  Physiology*, 385, 733-759.
  [doi:10.1113/jphysiol.1987.sp016517](https://doi.org/10.1113/jphysiol.1987.sp016517)
  - **Used in:** Fast AHP window (`1-5 ms`), BK/Kv3 channel kinetics
    (Section 6.7, Section 15.3).

- **Sah, P., & Faber, E. S. L. (2002).** Channels underlying neuronal
  calcium-activated potassium currents. *Progress in Neurobiology*, 66(5),
  345-353.
  [doi:10.1016/S0301-0082(02)00004-7](https://doi.org/10.1016/S0301-0082(02)00004-7)
  - **Used in:** Medium AHP window (`10-50 ms`), SK channel kinetics
    (Section 6.7, Section 15.3).

- **Hamill, O. P., Marty, A., Neher, E., Sakmann, B., & Sigworth, F. J. (1981).**
  Improved patch-clamp techniques for high-resolution current recording from
  cells and cell-free membrane patches. *Pflugers Archiv*, 391(2), 85-100.
  [doi:10.1007/BF00656997](https://doi.org/10.1007/BF00656997)
  - **Used in:** Series-resistance measurement and whole-cell capacitance
    estimation (Section 5.2, Section 15.1).

- **Neher, E., & Sakmann, B. (1976).** Single-channel currents recorded from
  membrane of denervated frog muscle fibres. *Nature*, 260(5554), 799-802.
  [doi:10.1038/260799a0](https://doi.org/10.1038/260799a0)
  - **Used in:** Foundation for whole-cell patch-clamp passive-property analysis.

- **Robinson, R. B., & Siegelbaum, S. A. (2003).** Hyperpolarization-activated
  cation currents: From molecules to physiological function. *Annual Review of
  Physiology*, 65, 453-480.
  [doi:10.1146/annurev.physiol.65.092101.142734](https://doi.org/10.1146/annurev.physiol.65.092101.142734)
  - **Used in:** Peak vs. steady-state $R_{\text{in}}$ separation (Section 2.2)
    and HCN/$I_h$ sag ratio analysis (Section 4).

- **Barry, P. H., & Lynch, J. W. (1991).** Liquid junction potentials and small
  cell effects in patch-clamp analysis. *Journal of Membrane Biology*, 121(2),
  101-117.
  [doi:10.1007/BF01870526](https://doi.org/10.1007/BF01870526)
  - **Used in:** Section 16 Step A - unit-aware liquid junction potential
    subtraction and biophysical interpretation.

- **Neher, E. (1992).** Correction for liquid junction potentials in patch clamp
  experiments. *Methods in Enzymology*, 207, 123-131.
  [doi:10.1016/0076-6879(92)07008-C](https://doi.org/10.1016/0076-6879(92)07008-C)
  - **Used in:** Section 16 Step A - standard reference for whole-cell LJP
    offset correction.

- **Armstrong, C. M., & Bezanilla, F. (1977).** Inactivation of the sodium
  channel. II. Gating current experiments. *Journal of General Physiology*,
  70(5), 567-590.
  [doi:10.1085/jgp.70.5.567](https://doi.org/10.1085/jgp.70.5.567)
  - **Used in:** Section 16 Step B - P/N leak subtraction protocol.

- **Bezanilla, F., & Armstrong, C. M. (1977).** Inactivation of the sodium
  channel. I. Sodium current experiments. *Journal of General Physiology*,
  70(5), 549-566.
  [doi:10.1085/jgp.70.5.549](https://doi.org/10.1085/jgp.70.5.549)
  - **Used in:** Section 16 Step B - companion P/N leak subtraction study.

### Voltage-clamp ion channel gating and unitary fluctuations

- **Goldman, D. E. (1943).** Potential, impedance, and rectification in
  membranes. *Journal of General Physiology*, 27(1), 37-60.
  [doi:10.1085/jgp.27.1.37](https://doi.org/10.1085/jgp.27.1.37)
  - **Used in:** Constant-field electrodiffusion flux equation in
    `boltzmann_ghk` current fitting (Section 18.2).

- **Hodgkin, A. L., & Katz, B. (1949).** The effect of sodium ions on the
  electrical activity of the giant axon of the squid. *Journal of Physiology*,
  108(1), 37-77.
  [doi:10.1113/jphysiol.1949.sp004310](https://doi.org/10.1113/jphysiol.1949.sp004310)
  - **Used in:** Goldman-Hodgkin-Katz ionic current rectification formulation
    (Section 18.2).

- **Armstrong, C. M., & Bezanilla, F. (1974).** Charge movement associated with
  the opening and closing of the activation gates of the Na channels.
  *Journal of General Physiology*, 63(5), 533-552.
  [doi:10.1085/jgp.63.5.533](https://doi.org/10.1085/jgp.63.5.533)
  - **Used in:** Pulse-subtraction leak isolation and sodium channel gating
    protocols (Section 18.1, Section 18.3, Section 18.4).

- **Armstrong, C. M., & Gilly, W. F. (1992).** Access resistance and space clamp
  problems associated with whole-cell patch clamping. *Methods in Enzymology*,
  207, 100-122.
  [doi:10.1016/0076-6879(92)07007-B](https://doi.org/10.1016/0076-6879(92)07007-B)
  - **Used in:** Residual series-resistance voltage-drop correction and the
    $> 5.0\,\text{mV}$ clamp-error quality warning (Section 18.1).

- **Sigworth, F. J., & Sine, S. M. (1987).** Data transformations for improved
  display and fitting of single-channel dwell time histograms. *Biophysical
  Journal*, 52(6), 1047-1054.
  [doi:10.1016/S0006-3495(87)83298-8](https://doi.org/10.1016/S0006-3495(87)83298-8)
  - **Used in:** Logarithmic dwell-time binning with square-root ordinate
    transformation in `single_channel_patch` (Section 18.5).

- **Heinemann, S. H., & Conti, F. (1992).** Nonstationary noise analysis and
  application to patch clamp recordings. *Methods in Enzymology*, 207, 131-148.
  [doi:10.1016/0076-6879(92)07009-D](https://doi.org/10.1016/0076-6879(92)07009-D)
  - **Used in:** Pairwise-difference ensemble variance and binomial parabola
    fitting in `nonstationary_noise` (Section 18.5).

- **Colquhoun, D., & Sigworth, F. J. (1995).** Fitting and statistical analysis
  of single-channel records. In B. Sakmann & E. Neher (Eds.), *Single-Channel
  Recording* (2nd ed., Ch. 19, pp. 483-587). Springer.
  [doi:10.1007/978-1-4419-1229-9_19](https://doi.org/10.1007/978-1-4419-1229-9_19)
  - **Used in:** 50% threshold crossing idealization and filter dead-time
    resolution $t_d = 0.179 / f_c$ (Section 18.5) as well as $-3\,\text{dB}$
    Gaussian/Bessel filter definitions (Section 14.1).

- **Hille, B. (2001).** *Ion Channels of Excitable Membranes* (3rd ed.).
  Sinauer Associates.
  - **Used in:** Conductance-voltage Boltzmann formulations, window-current
    overlap $m_{\infty}(V)h_{\infty}(V)$, tail-current protocols, and Hill
    concentration-response definitions (Section 18).

### Signal processing and noise estimation

- **Savitzky, A., & Golay, M. J. E. (1964).** Smoothing and differentiation of
  data by simplified least squares procedures. *Analytical Chemistry*, 36(8),
  1627-1639.
  [doi:10.1021/ac60214a047](https://doi.org/10.1021/ac60214a047)
  - **Used in:** Sag/rebound smoothing (Section 4), AHP fallback smoothing
    (Section 6.7), and phase-plane $dV/dt$ smoothing (Section 11).

- **Butterworth, S. (1930).** On the Theory of Filter Amplifiers.
  *Wireless Engineer*, 7, 536-541.
  - **Used in:** Default Butterworth SOS filters in `signal_processor.py`
    (Section 14.1) and the 5 kHz spike detection pre-filter (Section 6.1).

- **Thomson, W. E. (1949).** Delay networks having maximally flat frequency
  characteristics. *Proceedings of the IEE - Part III*, 96(44), 487-490.
  [doi:10.1049/pi-3.1949.0101](https://doi.org/10.1049/pi-3.1949.0101)
  - **Used in:** Phase-matched Bessel IIR filters (Section 14.1) and the 9.9 kHz
    AP onset derivative pre-filter (Section 6.2).

- **Welch, P. D. (1967).** The use of fast Fourier transform for the estimation
  of power spectra: A method based on time averaging over short, modified
  periodograms. *IEEE Transactions on Audio and Electroacoustics*, 15(2), 70-73.
  [doi:10.1109/TAU.1967.1161901](https://doi.org/10.1109/TAU.1967.1161901)
  - **Used in:** Section 14.4 trace quality line-noise assessment and
    `compute_psd()`.

- **Hampel, F. R. (1974).** The influence curve and its role in robust
  estimation. *Journal of the American Statistical Association*, 69(346),
  383-393.
  [doi:10.1080/01621459.1974.10482962](https://doi.org/10.1080/01621459.1974.10482962)
  - **Used in:** Gaussian-consistent MAD scale estimator ($1.4826 \times \text{MAD}$)
    for matched-filter z-scoring (Section 7.2) and optional threshold event
    detection when `use_quiescent_noise_floor=False` (Section 7.1).

- **Rousseeuw, P. J., & Croux, C. (1993).** Alternatives to the median absolute
  deviation. *Journal of the American Statistical Association*, 88(424),
  1273-1283.
  [doi:10.1080/01621459.1993.10476408](https://doi.org/10.1080/01621459.1993.10476408)
  - **Used in:** Breakdown-point justification for MAD scale estimation in
    event-contaminated traces (Section 7.1, Section 7.2).

### Synaptic plasticity, bursts, and spike-train statistics

- **Rall, W. (1967).** Distinguishing theoretical synaptic potentials computed
  for different soma-dendritic distributions of synaptic input. *Journal of
  Neurophysiology*, 30(5), 1138-1168.
  [doi:10.1152/jn.1967.30.5.1138](https://doi.org/10.1152/jn.1967.30.5.1138)
  - **Used in:** Multi-scale template bank (default 1x, 2x, 3x decay slowing,
    Section 7.2, Section 15.4).

- **Major, G., Larkman, A. U., Jonas, P., Sakmann, B., & Jack, J. J. B.
  (1994).** Detailed passive cable models of whole-cell recorded CA3 pyramidal
  neurons in rat hippocampal slices. *Journal of Neuroscience*, 14(8),
  4613-4638.
  [doi:10.1523/JNEUROSCI.14-08-04613.1994](https://doi.org/10.1523/JNEUROSCI.14-08-04613.1994)
  - **Used in:** Quantitative validation of dendritic cable filtering in
    template matching (Section 15.4).

- **Zucker, R. S., & Regehr, W. G. (2002).** Short-term synaptic plasticity.
  *Annual Review of Physiology*, 64, 355-405.
  [doi:10.1146/annurev.physiol.64.092501.114547](https://doi.org/10.1146/annurev.physiol.64.092501.114547)
  - **Used in:** Pre-stimulus baseline referencing and decay-tail subtraction in
    PPR (Section 13.2, Section 15.5).

- **Regehr, W. G. (2012).** Short-term presynaptic plasticity. *Cold Spring
  Harbor Perspectives in Biology*, 4(7), a005702.
  [doi:10.1101/cshperspect.a005702](https://doi.org/10.1101/cshperspect.a005702)
  - **Used in:** Facilitation, depression, and biphasic STP classification
    (Section 13.3, Section 15.5).

- **Thanawala, M. S., & Regehr, W. G. (2013).** Presynaptic calcium influx
  controls neurotransmitter release in part by regulating the effective size of
  the readily releasable pool. *Journal of Neuroscience*, 33(11), 4625-4633.
  [doi:10.1523/JNEUROSCI.4031-12.2013](https://doi.org/10.1523/JNEUROSCI.4031-12.2013)
  - **Used in:** Iterative cumulative decay subtraction across $N$-pulse trains
    (Section 15.5).

- **Wesseling, J. F., & Lo, D. C. (2002).** Limit on the role of activity in
  controlling the release-ready supply of synaptic vesicles. *Journal of
  Neuroscience*, 22(22), 9708-9720.
  [doi:10.1523/JNEUROSCI.22-22-09708.2002](https://doi.org/10.1523/JNEUROSCI.22-22-09708.2002)
  - **Used in:** Cumulative amplitude analysis with residual decay correction
    (Section 15.5).

- **Grace, A. A., & Bunney, B. S. (1984).** The control of firing pattern in
  nigral dopamine neurons: burst firing. *Journal of Neuroscience*, 4(11),
  2877-2890.
  [doi:10.1523/JNEUROSCI.04-11-02877.1984](https://doi.org/10.1523/JNEUROSCI.04-11-02877.1984)
  - **Used in:** ISI-criterion burst detection (Section 9).

- **Harris, K. D., Hirase, H., Leinekugel, X., Henze, D. A., & Buzsaki, G.
  (2001).** Temporal interaction between single spikes and complex spike bursts
  in hippocampal pyramidal cells. *Neuron*, 32(1), 141-149.
  [doi:10.1016/S0896-6273(01)00447-0](https://doi.org/10.1016/S0896-6273(01)00447-0)
  - **Used in:** Dynamic ISI fraction (`0.3` of mean ISI) for burst detection
    (Section 9).

- **Holt, G. R., Softky, W. R., Koch, C., & Douglas, R. J. (1996).** Comparison
  of discharge variability in vitro and in vivo in cat visual cortex neurons.
  *Journal of Neurophysiology*, 75(5), 1806-1814.
  [doi:10.1152/jn.1996.75.5.1806](https://doi.org/10.1152/jn.1996.75.5.1806)
  - **Used in:** CV and $\text{CV}_2$ computation (Section 12).

- **Shinomoto, S., Shima, K., & Tanji, J. (2003).** Differences in spiking
  patterns among cortical neurons. *Neural Computation*, 15(12), 2823-2842.
  [doi:10.1162/089976603322518759](https://doi.org/10.1162/089976603322518759)
  - **Used in:** Local Variation (LV) metric (Section 12).

### Data standards, ecosystem, and visualization

- **Rubel, O., Tritt, A., Ly, R., et al. (2022).** The Neurodata Without Borders
  ecosystem for neurophysiological data science. *eLife*, 11:e78362.
  [doi:10.7554/eLife.78362](https://doi.org/10.7554/eLife.78362)
  - **Used in:** NWB 2.x export and FAIR provenance compliance.

- **Garcia, S., Guarino, D., Jaillet, F., et al. (2014).** Neo: an object model
  for handling electrophysiology data in multiple formats. *Frontiers in
  Neuroinformatics*, 8, 10.
  [doi:10.3389/fninf.2014.00010](https://doi.org/10.3389/fninf.2014.00010)
  - **Used in:** Multi-format electrophysiology file I/O layer.

- **Virtanen, P., Gommers, R., Oliphant, T. E., et al. (2020).** SciPy 1.0:
  Fundamental algorithms for scientific computing in Python. *Nature Methods*,
  17, 261-272.
  [doi:10.1038/s41592-019-0686-2](https://doi.org/10.1038/s41592-019-0686-2)
  - **Used in:** Non-linear curve fitting, digital filters, Savitzky-Golay and
    Gaussian smoothing, Welch PSD, peak detection, linear regression, and MAD.

- **Harris, C. R., Millman, K. J., van der Walt, S. J., et al. (2020).** Array
  programming with NumPy. *Nature*, 585, 357-362.
  [doi:10.1038/s41586-020-2649-2](https://doi.org/10.1038/s41586-020-2649-2)
  - **Used in:** Vectorised array computation across all analysis modules.

- **McKinney, W. (2010).** Data structures for statistical computing in Python.
  *Proceedings of the 9th Python in Science Conference* (SciPy 2010), 56-61.
  [doi:10.25080/Majora-92bf1922-00a](https://doi.org/10.25080/Majora-92bf1922-00a)
  - **Used in:** `pandas.DataFrame` batch engine tabulation and CSV export.

- **Wong, B. (2011).** Points of view: Color blindness. *Nature Methods*, 8(6),
  441.
  [doi:10.1038/nmeth.1618](https://doi.org/10.1038/nmeth.1618)
  - **Used in:** Colorblind-safe plot palette.
