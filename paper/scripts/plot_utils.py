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
