"""Publication plotting utilities adhering to eNeuro two-column figure standards.

eNeuro figure specifications:
- Two-column width: 17.6 cm (6.93 inches)
- Sans-serif typeface: Arial / Helvetica / DejaVu Sans
- Panel labels (A, B, C, D): 11 pt bold uppercase, no subplot titles
- Axis labels: 8.5-9 pt; tick & legend labels: 7.5-8 pt at final print size
- Open L-axes (top & right spines hidden), outward ticks, no background gridlines
- Minimum 300-600 DPI export
"""

import matplotlib.pyplot as plt

# ---------------------------------------------------------------------------
# Core Color Palette (Colorblind-safe Okabe-Ito / high-contrast scientific)
# ---------------------------------------------------------------------------
COLORS = {
    "blue": "#1565C0",
    "light_blue": "#90CAF9",
    "red": "#B71C1C",
    "light_red": "#EF9A9A",
    "orange": "#D95F02",
    "green": "#2E7D32",
    "light_green": "#81C784",
    "dark_grey": "#37474F",
    "grey": "#78909C",
    "light_grey": "#B0BEC5",
    "very_light_grey": "#CFD8DC",
    "black": "#000000",
    "white": "#FFFFFF",
}

# ---------------------------------------------------------------------------
# eNeuro Two-Column Design Tokens (17.6 cm = 6.93 in final width)
# ---------------------------------------------------------------------------
ENEURO_TWO_COL_IN = 6.93
FONT_FAMILY = "sans-serif"
FONT_SANS_SERIF = ["Arial", "Helvetica", "DejaVu Sans"]

SUPTITLE_SIZE = 11
TITLE_SIZE = 9
PANEL_LABEL_SIZE = 11
AXES_LABEL_SIZE = 8.5
TICK_LABEL_SIZE = 7.5
LEGEND_SIZE = 7.2

LINE_WIDTH = 1.35
SPINE_WIDTH = 0.85
MARKER_SIZE = 4.5
ERRORBAR_CAPSIZE = 2.8

BAR_WIDTH = 0.58
SCATTER_AREA = 34
SCATTER_EDGE_WIDTH = 0.6
ALPHA_SOLID = 0.92
ALPHA_MUTED = 0.85
ALPHA_FAINT = 0.6


def set_paper_styles():
    """Apply strict eNeuro journal typography and open-axis rules globally."""
    plt.rcParams.update(
        {
            "font.family": FONT_FAMILY,
            "font.sans-serif": FONT_SANS_SERIF,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.linewidth": SPINE_WIDTH,
            "axes.labelsize": AXES_LABEL_SIZE,
            "axes.titlesize": TITLE_SIZE,
            "axes.grid": False,
            "xtick.labelsize": TICK_LABEL_SIZE,
            "ytick.labelsize": TICK_LABEL_SIZE,
            "xtick.direction": "out",
            "ytick.direction": "out",
            "xtick.major.width": SPINE_WIDTH,
            "ytick.major.width": SPINE_WIDTH,
            "xtick.major.size": 3.2,
            "ytick.major.size": 3.2,
            "legend.fontsize": LEGEND_SIZE,
            "legend.frameon": False,
            "lines.linewidth": LINE_WIDTH,
            "lines.markersize": MARKER_SIZE,
            "errorbar.capsize": ERRORBAR_CAPSIZE,
            "lines.markeredgewidth": 1.0,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )


def create_paper_figure(nrows=1, ncols=1, figsize=None):
    """Create a figure sized to eNeuro's 17.6 cm (6.93 in) two-column width."""
    if nrows == 0 and ncols == 0:
        return plt.figure(figsize=figsize if figsize else (ENEURO_TWO_COL_IN, 5.0))
    return plt.subplots(nrows, ncols, figsize=figsize if figsize else (ENEURO_TWO_COL_IN, 6.4))


def save_paper_figure(fig, filename, rect=None, dpi=600):
    """Apply tight layout and export high-resolution figure."""
    if rect is not None:
        fig.tight_layout(rect=rect)
    else:
        fig.tight_layout()
    fig.savefig(filename, dpi=dpi, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def add_figure_suptitle(fig, title, y=1.01):
    """Optional suptitle helper (not used in published eNeuro figures)."""
    fig.suptitle(title, fontsize=SUPTITLE_SIZE, fontweight="bold", y=y)


def add_panel_title(ax, title, pad=6):
    """Optional subplot title helper (avoid in published eNeuro figures)."""
    if title:
        ax.set_title(title, fontsize=TITLE_SIZE, pad=pad)


def add_panel_label(ax, label, x=-0.14, y=1.04):
    """Place bold uppercase panel letter (A, B, C, D) outside top-left of axes."""
    ax.text(
        x,
        y,
        label,
        transform=ax.transAxes,
        fontsize=PANEL_LABEL_SIZE,
        fontweight="bold",
        va="bottom",
        ha="left",
        color=COLORS["black"],
    )


def add_condition_tag(ax, text, x=0.03, y=0.96):
    """Place a subtle, non-title condition identifier inside the top-left of an axis."""
    ax.text(
        x,
        y,
        text,
        transform=ax.transAxes,
        fontsize=LEGEND_SIZE + 0.3,
        fontstyle="italic",
        color=COLORS["dark_grey"],
        va="top",
        ha="left",
    )


def add_legend(ax, loc="best", **kwargs):
    """Add borderless journal-standard legend."""
    kwargs.setdefault("handlelength", 1.8)
    kwargs.setdefault("labelspacing", 0.35)
    kwargs.setdefault("borderaxespad", 0.3)
    ax.legend(fontsize=LEGEND_SIZE, loc=loc, frameon=False, **kwargs)


def _apply_axis_labels(ax, xlabel, ylabel, xticks, xticklabels):
    if xlabel is not None:
        ax.set_xlabel(xlabel)
    if ylabel is not None:
        ax.set_ylabel(ylabel)
    if xticks is not None:
        ax.set_xticks(xticks)
    if xticklabels is not None:
        ax.set_xticklabels(xticklabels)


def style_line_axis(ax, xlabel=None, ylabel=None, xticks=None, xticklabels=None):
    """Open L-axis styling for line/errorbar plots (no internal gridlines)."""
    _apply_axis_labels(ax, xlabel, ylabel, xticks, xticklabels)
    ax.grid(False)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def style_bar_axis(ax, xlabel=None, ylabel=None, xticks=None, xticklabels=None):
    """Open L-axis styling for bar plots (no internal gridlines)."""
    _apply_axis_labels(ax, xlabel, ylabel, xticks, xticklabels)
    ax.grid(False)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def style_scatter_axis(ax, unity_line=False, lims=None, xlabel=None, ylabel=None, xticks=None, xticklabels=None):
    """Open L-axis styling for benchmark scatter plots (no internal gridlines)."""
    _apply_axis_labels(ax, xlabel, ylabel, xticks, xticklabels)
    ax.grid(False)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if unity_line and lims is not None:
        ax.plot(lims, lims, "--", color=COLORS["grey"], linewidth=1.0, alpha=0.65, zorder=0, label="Unity (y = x)")


def add_threshold_line(ax, y_val, label="Threshold"):
    """Subtle horizontal reference line."""
    ax.axhline(y_val, color=COLORS["grey"], linestyle=":", linewidth=1.0, alpha=0.8, label=label, zorder=1)


def style_trace_axis(ax, hide_x=False):
    """Clean electrophysiology trace styling (no spines)."""
    ax.grid(False)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(False)
    if hide_x:
        ax.spines["bottom"].set_visible(False)
        ax.set_xticks([])
    ax.set_yticks([])


def bland_altman_plot(ax, x, y, color, label, marker="o"):
    """Standardized Bland-Altman Limits of Agreement plot."""
    import numpy as np
    from scipy.stats import pearsonr

    mean_val = (x + y) / 2.0
    diff = y - x
    md = np.mean(diff)
    sd = np.std(diff, axis=0, ddof=1)
    loa_upper = md + 1.96 * sd
    loa_lower = md - 1.96 * sd

    r_val, p_val = pearsonr(x, y)
    p_str = "< 0.0001" if p_val < 0.0001 else f"= {p_val:.4f}"
    full_label = f"{label} (r = {r_val:.4f}, p {p_str}; bias {md:+.2f})"

    ax.scatter(
        mean_val,
        diff,
        color=color,
        s=SCATTER_AREA,
        edgecolors=COLORS["white"],
        linewidths=SCATTER_EDGE_WIDTH,
        marker=marker,
        label=full_label,
        alpha=0.8,
        zorder=3,
    )
    ax.axhline(md, color=color, linestyle="-", linewidth=1.1, zorder=2)
    ax.axhline(loa_upper, color=color, linestyle="--", linewidth=0.9, alpha=0.8, zorder=2)
    ax.axhline(loa_lower, color=color, linestyle="--", linewidth=0.9, alpha=0.8, zorder=2)
    return md, loa_upper, loa_lower


_PG_TO_MPL_SYMBOL = {
    "o": "o",
    "s": "s",
    "d": "D",
    "t": "^",
    "t1": "v",
    "+": "+",
    "x": "x",
    "star": "*",
}


def darken_hex_for_label(color_spec, factor: float = 0.84) -> str:
    """Slightly darken bright marker/line colors so small white-ground text labels share the exact hue cleanly."""
    import matplotlib.colors as mcolors

    r, g, b = mcolors.to_rgb(color_spec)
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    eff = factor if lum > 0.42 else 1.0
    return mcolors.to_hex((max(0.0, r * eff), max(0.0, g * eff), max(0.0, b * eff)))


def _norm_color_hex(spec, fallback: str) -> str:
    import matplotlib.colors as mcolors

    if spec is None:
        return fallback
    if isinstance(spec, (list, tuple)) and len(spec) in (3, 4):
        vals = [float(v) for v in spec[:3]]
        scale = 255.0 if any(v > 1.0 for v in vals) else 1.0
        return mcolors.to_hex(tuple(max(0.0, min(1.0, v / scale)) for v in vals))
    try:
        return mcolors.to_hex(str(spec).strip())
    except ValueError:
        return fallback


def _extract_spike_plot_styles(spike_plots: list, base: dict) -> dict:
    """Resolve spike_detection hline and Peak/Thr/AHP marker styles from @AnalysisRegistry plot metadata."""
    out = {
        "spike_hline_color": base["hv_line_color"],
        "spike_hline_ls": "--",
        "peak_color": base["scatter_color"],
        "peak_alpha": base["scatter_alpha"],
        "peak_symbol": base["scatter_symbol"],
        "thr_color": "#ff7f00",
        "thr_symbol": "s",
        "ahp_color": "#1f78b4",
        "ahp_symbol": "D",
    }
    for p_cfg in spike_plots:
        ptype = p_cfg.get("type")
        if ptype == "hlines" and "_plot_threshold" in (p_cfg.get("data") or []):
            out["spike_hline_color"] = _norm_color_hex(p_cfg.get("color"), base["hv_line_color"])
            out["spike_hline_ls"] = "--" if (p_cfg.get("styles") or ["dash"])[0] == "dash" else "-"
        elif ptype == "markers":
            xk = p_cfg.get("x")
            if xk == "spike_times":
                use_pri = p_cfg.get("color") is None or p_cfg.get("role") == "primary"
                out["peak_color"] = (
                    base["scatter_color"] if use_pri else _norm_color_hex(p_cfg.get("color"), base["scatter_color"])
                )
                out["peak_alpha"] = base["scatter_alpha"] if use_pri else 1.0
                out["peak_symbol"] = _PG_TO_MPL_SYMBOL.get(
                    str(p_cfg.get("symbol") or base["scatter_symbol"]), base["scatter_symbol"]
                )
            elif xk == "_threshold_times":
                out["thr_color"] = _norm_color_hex(p_cfg.get("color"), out["thr_color"])
                out["thr_symbol"] = _PG_TO_MPL_SYMBOL.get(str(p_cfg.get("symbol", "s")), "s")
            elif xk == "_ahp_times":
                out["ahp_color"] = _norm_color_hex(p_cfg.get("color"), out["ahp_color"])
                out["ahp_symbol"] = _PG_TO_MPL_SYMBOL.get(str(p_cfg.get("symbol", "d")), "D")
    return out


def _extract_ion_plot_styles(registry_cls, base: dict) -> dict:
    """Resolve Ion Channel Boltzmann activation and window-current styles from @AnalysisRegistry metadata."""
    import matplotlib.colors as mcolors

    ion_act_color = base["baseline_overlay_color"]
    ion_win_color = base["trace_overlay_color"]
    ion_win_fill_rgba = mcolors.to_rgba(base["auc_fill_color"], base["auc_fill_alpha"])
    for p_cfg in registry_cls.get_metadata("ion_inactivation").get("plots", []):
        if p_cfg.get("type") != "popup_xy" or not p_cfg.get("extra_series"):
            continue
        for es in p_cfg.get("extra_series") or []:
            if es.get("y") == "_win_m_inf":
                ion_act_color = _norm_color_hex(es.get("color"), ion_act_color)
            elif es.get("y") == "_win_prob":
                ion_win_color = _norm_color_hex(es.get("color"), ion_win_color)
        fb = p_cfg.get("fill_between")
        if isinstance(fb, dict) and isinstance(fb.get("color"), (list, tuple)) and len(fb["color"]) == 4:
            rc = fb["color"]
            ion_win_fill_rgba = (rc[0] / 255.0, rc[1] / 255.0, rc[2] / 255.0, rc[3] / 255.0)
    return {
        "ion_act_color": ion_act_color,
        "ion_win_color": ion_win_color,
        "ion_win_fill_rgba": ion_win_fill_rgba,
    }


def _extract_module_plot_styles(registry_cls, base: dict) -> dict:
    """Resolve event, PPR, Rin, and Ion Channel overlay styles from @AnalysisRegistry metadata."""
    ev_symbol = base["scatter_symbol"]
    for p_cfg in registry_cls.get_metadata("event_detection_threshold").get("plots", []):
        if p_cfg.get("type") == "markers" and p_cfg.get("x") == "_event_times":
            ev_symbol = _PG_TO_MPL_SYMBOL.get(str(p_cfg.get("symbol") or ev_symbol), ev_symbol)

    ppr_symbol = "D"
    for p_cfg in registry_cls.get_metadata("paired_pulse_ratio").get("plots", []):
        if p_cfg.get("type") == "markers" and p_cfg.get("x") == "_peak_times":
            ppr_symbol = _PG_TO_MPL_SYMBOL.get(str(p_cfg.get("symbol", "d")), "D")

    rin_base_color, rin_ss_color = "#0000ff", base["hv_line_color"]
    for p_cfg in registry_cls.get_metadata("rin_analysis").get("plots", []):
        if p_cfg.get("type") == "result_hlines":
            cmap = p_cfg.get("colors") or {}
            rin_base_color = _norm_color_hex(cmap.get("baseline_voltage_mv"), rin_base_color)
            rin_ss_color = _norm_color_hex(cmap.get("steady_state_voltage_mv"), rin_ss_color)

    out = {
        "event_marker_symbol": ev_symbol,
        "ppr_marker_symbol": ppr_symbol,
        "rin_base_color": rin_base_color,
        "rin_ss_color": rin_ss_color,
    }
    out.update(_extract_ion_plot_styles(registry_cls, base))
    return out


def resolve_live_software_plot_styles(pcm=None) -> dict:
    """Query live SynaptiPy PlotCustomizationManager and @AnalysisRegistry metadata (zero hardcoded UI colors)."""
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    src_dir = repo_root / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    import synaptipy.core.analysis  # noqa: F401
    from synaptipy.core.analysis.registry import AnalysisRegistry
    from synaptipy.shared.plot_customization import get_plot_customization_manager

    mgr = pcm if pcm is not None else get_plot_customization_manager()
    defs = mgr.get_all_preferences()

    sc_prefs = defs.get("scatter_points", {})
    tr_ov = defs.get("trace_overlay", {})
    ev_fit = defs.get("event_fit_overlay", {})
    auc_prefs = defs.get("auc_fill", {})
    bl_prefs = defs.get("baseline_overlay", {})
    hv_prefs = defs.get("hv_lines", {})
    sel_prefs = defs.get("selection_windows", {})

    base = {
        "single_trial_color": _norm_color_hex(defs.get("single_trial", {}).get("color"), "#377eb8"),
        "single_trial_alpha": max(0.05, min(1.0, float(defs.get("single_trial", {}).get("opacity", 39)) / 100.0)),
        "average_color": _norm_color_hex(defs.get("average", {}).get("color"), "#000000"),
        "scatter_color": _norm_color_hex(sc_prefs.get("color"), "#000000"),
        "scatter_alpha": max(0.1, min(1.0, float(sc_prefs.get("opacity", 65)) / 100.0)),
        "scatter_symbol": _PG_TO_MPL_SYMBOL.get(str(sc_prefs.get("symbol", "o")), "o"),
        "marker_edge": "#222222",
        "trace_overlay_color": _norm_color_hex(tr_ov.get("color"), "#ff7f0e"),
        "trace_overlay_alpha": max(0.1, min(1.0, float(tr_ov.get("opacity", 60)) / 100.0)),
        "event_fit_color": _norm_color_hex(ev_fit.get("color"), "#ff7f0e"),
        "event_fit_alpha": max(0.1, min(1.0, float(ev_fit.get("opacity", 95)) / 100.0)),
        "auc_fill_color": _norm_color_hex(auc_prefs.get("color"), "#ff7f0e"),
        "auc_fill_alpha": max(0.05, min(1.0, float(auc_prefs.get("opacity", 25)) / 100.0)),
        "baseline_overlay_color": _norm_color_hex(bl_prefs.get("color"), "#2ca02c"),
        "baseline_overlay_alpha": max(0.1, min(1.0, float(bl_prefs.get("opacity", 85)) / 100.0)),
        "hv_line_color": _norm_color_hex(hv_prefs.get("color"), "#ff0000"),
        "hv_line_alpha": max(0.1, min(1.0, float(hv_prefs.get("opacity", 80)) / 100.0)),
        "selection_window_color": _norm_color_hex(sel_prefs.get("color"), "#00aaff"),
        "selection_window_alpha": max(0.05, min(1.0, float(sel_prefs.get("opacity", 30)) / 100.0)),
        "blanked_spike_color": _norm_color_hex(defs.get("blanked_spike", {}).get("color"), "#9467bd"),
        "interactive_region_color": _norm_color_hex((50, 50, 200), "#3232c8"),
        "popup_scatter_color": "#1f77b4",
        "popup_fit_color": "#d62728",
        "popup_edge_color": "#1a1a1a",
        "phase_loop_color": "#1f77b4",
        "phase_thr_color": "#d62728",
        "phase_max_color": "#2ca02c",
    }
    spike_plots = AnalysisRegistry.get_metadata("spike_detection").get("plots", [])
    base.update(_extract_spike_plot_styles(spike_plots, base))
    base.update(_extract_module_plot_styles(AnalysisRegistry, base))
    return base
