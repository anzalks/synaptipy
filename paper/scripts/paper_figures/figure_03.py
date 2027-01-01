"""Generate Figure 3: Batch scaling and interactive rendering latency (eNeuro two-column format)."""

import csv
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Add parent scripts directory to path to import plot_utils
sys.path.append(str(Path(__file__).resolve().parent.parent))
from plot_utils import (  # noqa: E402
    ALPHA_MUTED,
    ALPHA_SOLID,
    BAR_WIDTH,
    COLORS,
    ENEURO_TWO_COL_IN,
    add_legend,
    add_panel_label,
    add_threshold_line,
    create_paper_figure,
    set_paper_styles,
    style_bar_axis,
    style_line_axis,
)


def load_csv(path_prefix, data_dir, os_tag):
    """Load OS-specific or fallback CSV and return list of row dicts."""
    p_os = data_dir / f"{path_prefix}_{os_tag}.csv"
    p_fallback = data_dir / f"{path_prefix}.csv"
    p_cpu = data_dir / f"cpu_{path_prefix}_{os_tag}.csv"

    target = None
    for p in (p_cpu, p_os, p_fallback):
        if p.exists():
            target = p
            break

    res = []
    if target:
        with open(target, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                res.append(row)
    return res


def _extract_measured_raw(rend_res, mode_name):
    """Return measured (n_trials, mean_ms, sem_ms) directly without interpolation."""
    rows = sorted(
        [r for r in rend_res if r["renderer_mode"] == mode_name],
        key=lambda x: int(x["n_trials"]),
    )
    ns = [int(r["n_trials"]) for r in rows]
    means = [float(r["mean_ms"]) for r in rows]
    sems = [float(r["sem_ms"]) for r in rows]
    return ns, means, sems


def _extract_measured_e2e(e2e_res, renderer, benchmark_modes):
    """Return measured E2E (n_trials, mean_ms, sem_ms) for one or more compatible benchmark_mode aliases."""
    valid_modes = {benchmark_modes} if isinstance(benchmark_modes, str) else set(benchmark_modes)
    rows = sorted(
        [r for r in e2e_res if r["renderer"] == renderer and r["benchmark_mode"] in valid_modes],
        key=lambda x: int(x["n_trials"]),
    )
    ns = [int(r["n_trials"]) for r in rows]
    means = [float(r["mean_ms"]) for r in rows]
    sems = [float(r["sem_ms"]) for r in rows]
    return ns, means, sems


def main():
    set_paper_styles()
    plt.rcParams["svg.fonttype"] = "none"

    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    data_dir = repo_root / "paper" / "analysis_results"
    fig_dir = repo_root / "paper" / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    os_tag = "macos" if sys.platform == "darwin" else "linux"

    bench_res = load_csv("benchmark_results", data_dir, os_tag)
    rend_res = load_csv("rendering_results", data_dir, os_tag)
    e2e_res = load_csv("e2e_rendering_results", data_dir, os_tag)

    fig, axes = create_paper_figure(2, 2, figsize=(ENEURO_TWO_COL_IN, 6.1))

    datasets = list(dict.fromkeys(r["dataset"] for r in bench_res))

    # =======================================================================
    # PANELS A & B: Multi-Worker Batch Scaling (no subplot titles or file IDs)
    # =======================================================================
    for col_idx, label in enumerate(datasets[:2]):
        rows = [r for r in bench_res if r["dataset"] == label]
        workers = [int(r.get("max_workers", r.get("workers", 1))) for r in rows]
        times = [float(r.get("mean_time_s", r.get("mean_wall_time_s", 0))) for r in rows]
        sem_times = [float(r.get("sem_time_s", r.get("sem_wall_time_s", 0))) for r in rows]
        compute_component = [float(r.get("mean_compute_s", 0)) for r in rows]
        overhead_component = [float(r.get("mean_io_s", 0)) for r in rows]

        ax_time = axes[0, col_idx]
        ax_time.bar(
            workers,
            compute_component,
            BAR_WIDTH,
            label="Active compute",
            color=COLORS["blue"],
            alpha=ALPHA_SOLID,
            edgecolor="none",
            zorder=2,
        )
        ax_time.bar(
            workers,
            overhead_component,
            BAR_WIDTH,
            bottom=compute_component,
            label="Process & I/O overhead",
            color=COLORS["very_light_grey"],
            alpha=ALPHA_MUTED,
            edgecolor=COLORS["light_grey"],
            linewidth=0.5,
            zorder=2,
        )
        ax_time.errorbar(
            workers,
            times,
            yerr=sem_times,
            fmt="-",
            linewidth=1.1,
            color=COLORS["black"],
            marker="^",
            label="Total wall time (mean ± SEM)",
            zorder=4,
        )

        ymax_ab = max(t + s for t, s in zip(times, sem_times)) if times else 1.0
        ax_time.set_ylim(0.0, ymax_ab * 1.32)

        add_panel_label(ax_time, "A" if col_idx == 0 else "B", x=-0.19, y=1.03)
        ylabel_ab = "Spike-Detection Batch Time (s)" if "spike_detection" in label else "Event-Detection Batch Time (s)"
        style_bar_axis(
            ax_time,
            xlabel="Parallel Worker Processes",
            ylabel=ylabel_ab,
            xticks=workers,
        )
        add_legend(ax_time, loc="upper left" if col_idx == 0 else "upper right")

    # =======================================================================
    # PANEL C: Software Rendering Latency (QPainter)
    # =======================================================================
    ax_rend = axes[1, 0]
    sw_rend_n, sw_rend_med, sw_rend_sem = _extract_measured_raw(rend_res, "software_transparent")
    sw_undec_n, sw_undec_med, sw_undec_sem = _extract_measured_e2e(
        e2e_res, "software", ("overlay_all_undecimated", "overlay_avg_undecimated")
    )
    sw_e2e_n, sw_e2e_med, sw_e2e_sem = _extract_measured_e2e(e2e_res, "software", ("overlay_all", "overlay_avg"))

    if sw_rend_med:
        ax_rend.errorbar(
            sw_rend_n,
            sw_rend_med,
            yerr=sw_rend_sem,
            fmt="o--",
            color=COLORS["black"],
            label="Raw PyQtGraph (undecimated)",
            zorder=3,
        )
    if sw_undec_med:
        ax_rend.errorbar(
            sw_undec_n,
            sw_undec_med,
            yerr=sw_undec_sem,
            fmt="^:",
            color=COLORS["red"],
            label="Full GUI (adaptive NaN-batched)",
            zorder=3.5,
        )
    if sw_e2e_med:
        ax_rend.errorbar(
            sw_e2e_n,
            sw_e2e_med,
            yerr=sw_e2e_sem,
            fmt="s-",
            color=COLORS["blue"],
            label="Full GUI (10x peak-decimated)",
            zorder=4,
        )

    xticks_c = sw_rend_n or sw_e2e_n or [10, 20, 30, 40, 50]
    ymax_c = max((sw_e2e_med or [20.0]) + (sw_undec_med or [20.0]) + (sw_rend_med or [20.0]))
    ax_rend.set_ylim(0.0, ymax_c * 1.38)
    add_threshold_line(ax_rend, 16.67, label="60 Hz budget (16.7 ms)")
    add_panel_label(ax_rend, "C", x=-0.19, y=1.03)
    style_line_axis(
        ax_rend,
        xlabel="Number of Overlaid Sweeps",
        ylabel="Software Frame Latency (ms)",
        xticks=xticks_c,
        xticklabels=[str(n) for n in xticks_c],
    )
    add_legend(ax_rend, loc="upper left")

    # =======================================================================
    # PANEL D: OpenGL Rendering Latency
    # =======================================================================
    ax_gl = axes[1, 1]
    gl_rend_n, gl_rend_med, gl_rend_sem = _extract_measured_raw(rend_res, "opengl_transparent")
    gl_undec_n, gl_undec_med, gl_undec_sem = _extract_measured_e2e(
        e2e_res, "opengl", ("overlay_all_undecimated", "overlay_avg_undecimated")
    )
    gl_e2e_n, gl_e2e_med, gl_e2e_sem = _extract_measured_e2e(e2e_res, "opengl", ("overlay_all", "overlay_avg"))

    if gl_rend_med:
        ax_gl.errorbar(
            gl_rend_n,
            gl_rend_med,
            yerr=gl_rend_sem,
            fmt="o--",
            color=COLORS["black"],
            label="Raw PyQtGraph (undecimated)",
            zorder=3,
        )
    if gl_undec_med:
        ax_gl.errorbar(
            gl_undec_n,
            gl_undec_med,
            yerr=gl_undec_sem,
            fmt="^:",
            color=COLORS["red"],
            label="Full GUI (adaptive NaN-batched)",
            zorder=3.5,
        )
    if gl_e2e_med:
        ax_gl.errorbar(
            gl_e2e_n,
            gl_e2e_med,
            yerr=gl_e2e_sem,
            fmt="s-",
            color=COLORS["blue"],
            label="Full GUI (10x peak-decimated)",
            zorder=4,
        )

    xticks_d = gl_rend_n or gl_e2e_n or [10, 20, 30, 40, 50]
    if gl_undec_med or gl_e2e_med:
        ymax_d = max(
            [m + s for m, s in zip(gl_undec_med, gl_undec_sem)]
            + [m + s for m, s in zip(gl_e2e_med, gl_e2e_sem)]
            + [30.0]
        )
        ax_gl.set_ylim(0.0, ymax_d * 1.38)
    add_threshold_line(ax_gl, 16.67, label="60 Hz budget (16.7 ms)")
    add_panel_label(ax_gl, "D", x=-0.19, y=1.03)
    style_line_axis(
        ax_gl,
        xlabel="Number of Overlaid Sweeps",
        ylabel="OpenGL Frame Latency (ms)",
        xticks=xticks_d,
        xticklabels=[str(n) for n in xticks_d],
    )
    add_legend(ax_gl, loc="upper left")

    final_png = fig_dir / "figure_03.png"
    final_svg = fig_dir / "figure_03.svg"
    fig.tight_layout(pad=0.9, w_pad=1.4, h_pad=1.4)
    fig.savefig(final_png, dpi=600, bbox_inches="tight", facecolor="white")
    fig.savefig(final_svg, dpi=600, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"Figure 3 saved to {final_png} and {final_svg}")


if __name__ == "__main__":
    main()
