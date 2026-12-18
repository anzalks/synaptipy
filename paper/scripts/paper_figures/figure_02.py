"""Generate Figure 2: Algorithmic parity against eFEL and IPFX (eNeuro two-column format)."""

import sys
from pathlib import Path

import matplotlib  # noqa: E402
import numpy as np
import pandas as pd
from scipy.stats import pearsonr

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Add parent scripts directory to path to import plot_utils
sys.path.append(str(Path(__file__).resolve().parent.parent))
from plot_utils import (  # noqa: E402
    COLORS,
    ENEURO_TWO_COL_IN,
    SCATTER_AREA,
    add_legend,
    add_panel_label,
    create_paper_figure,
    set_paper_styles,
    style_scatter_axis,
)


def _format_signed_bias(value: float, unit: str) -> str:
    """Format 2-decimal mean difference using a typographic minus sign and unsigned zero."""
    rounded = round(float(value), 2)
    if rounded < 0:
        return f"\u2212{abs(rounded):.2f} {unit}"
    if rounded > 0:
        return f"+{rounded:.2f} {unit}"
    return f"0.00 {unit}"


def main():
    set_paper_styles()
    plt.rcParams["svg.fonttype"] = "none"

    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    data_dir = repo_root / "paper" / "analysis_results"
    fig_dir = repo_root / "paper" / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    bench_df = pd.read_csv(data_dir / "benchmark_comparison.csv")

    fig_bio, axes_bio = create_paper_figure(2, 2, figsize=(ENEURO_TWO_COL_IN, 6.5))
    axes_bio = axes_bio.flatten()

    metrics = [
        ("AP Peak Voltage", "syn_peak_mV", "efel_peak_mV", "ipfx_peak_mV", "mV", "A"),
        ("AP Half-Width", "syn_hw_ms", "efel_hw_ms", "ipfx_hw_ms", "ms", "B"),
        ("AP Max dV/dt", "syn_maxdvdt", "efel_maxdvdt", "ipfx_maxdvdt", "V/s", "C"),
        ("AP Min dV/dt", "syn_mindvdt", "efel_mindvdt", "ipfx_mindvdt", "V/s", "D"),
    ]

    for i, (metric_name, c_syn, c_efel, c_ipfx, unit, panel_label) in enumerate(metrics):
        ax = axes_bio[i]
        df_valid = bench_df.dropna(subset=[c_syn, c_efel, c_ipfx])

        y_syn = df_valid[c_syn].values
        x_efel = df_valid[c_efel].values
        x_ipfx = df_valid[c_ipfx].values

        r_e, _ = pearsonr(x_efel, y_syn)
        mb_e = np.mean(y_syn - x_efel)

        r_i, _ = pearsonr(x_ipfx, y_syn)
        mb_i = np.mean(y_syn - x_ipfx)

        min_val = min(np.min(y_syn), np.min(x_efel), np.min(x_ipfx))
        max_val = max(np.max(y_syn), np.max(x_efel), np.max(x_ipfx))
        span = max_val - min_val
        lims = [min_val - span * 0.06, max_val + span * 0.20]

        # 1:1 unity line (noted in figure caption; omitted from legend per field standard)
        ax.plot(
            lims,
            lims,
            "--",
            color=COLORS["dark_grey"] if "dark_grey" in COLORS else "#4D4D4D",
            linewidth=1.15,
            alpha=0.75,
            zorder=1,
        )

        # Paired reference scatter series: semi-transparent fill with black marker outlines
        efel_face = matplotlib.colors.to_rgba(COLORS["blue"], 0.48)
        ipfx_face = matplotlib.colors.to_rgba(COLORS["red"], 0.50)
        black_edge = matplotlib.colors.to_rgba(COLORS["black"], 0.85)

        ax.scatter(
            x_efel,
            y_syn,
            facecolors=efel_face,
            s=SCATTER_AREA * 1.40,
            edgecolors=black_edge,
            linewidths=0.55,
            marker="o",
            label=f"eFEL (r = {r_e:.4f}, bias {_format_signed_bias(mb_e, unit)})",
            zorder=2,
        )

        ax.scatter(
            x_ipfx,
            y_syn,
            facecolors=ipfx_face,
            s=SCATTER_AREA * 0.85,
            edgecolors=black_edge,
            linewidths=0.55,
            marker="s",
            label=f"IPFX (r = {r_i:.4f}, bias {_format_signed_bias(mb_i, unit)})",
            zorder=3,
        )

        ax.set_xlim(lims)
        ax.set_ylim(lims)
        ax.set_aspect("equal", adjustable="box")

        # Self-explanatory scientific axis labels (no floating subplot titles)
        add_panel_label(ax, panel_label, x=-0.20, y=1.03)
        xlabel = f"Reference {metric_name} ({unit})"
        ylabel = f"SynaptiPy {metric_name} ({unit})"
        style_scatter_axis(ax, unity_line=False, lims=lims, xlabel=xlabel, ylabel=ylabel)
        add_legend(ax, loc="upper left")
        leg = ax.get_legend()
        if leg is not None:
            leg.set_frame_on(True)
            leg.get_frame().set_facecolor("white")
            leg.get_frame().set_alpha(0.86)
            leg.get_frame().set_edgecolor("none")
            leg.set_zorder(5)
            for handle in getattr(leg, "legend_handles", getattr(leg, "legendHandles", [])):
                if hasattr(handle, "set_sizes"):
                    handle.set_sizes([SCATTER_AREA * 0.85])

    final_png = fig_dir / "figure_02.png"
    final_svg = fig_dir / "figure_02.svg"
    fig_bio.tight_layout(pad=0.9, w_pad=1.4, h_pad=1.4)
    fig_bio.savefig(final_png, dpi=600, bbox_inches="tight", facecolor="white")
    fig_bio.savefig(final_svg, dpi=600, bbox_inches="tight", facecolor="white")
    plt.close(fig_bio)
    print(f"Figure 2 saved to {final_png} and {final_svg}")


if __name__ == "__main__":
    main()
