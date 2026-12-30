"""
Headless Matplotlib figure rendering, CSV/NWB export, and publication Methods MCP tools.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from typing import Any, Callable, Optional


def render_plot_bytes_impl(
    ws: Any,
    recording_id: str,
    channel_id: str,
    trial_index: int = 0,
    show_average: bool = False,
    apply_preprocessing: bool = True,
    run_id: Optional[str] = None,
    analysis_name: Optional[str] = None,
    params: Optional[dict[str, Any]] = None,
    start_s: Optional[float] = None,
    end_s: Optional[float] = None,
    output_path: Optional[str] = None,
    dpi: Optional[int] = None,
    max_plot_points: int = 4000,
    figure_type: str = "trace",
) -> bytes:
    """Render a headless Agg Matplotlib trace or summary figure (`figure_type='trace'|'summary'|'auto'`)."""
    bounded_points = max(64, min(int(max_plot_points), 20000))
    bounded_dpi = max(72, min(int(dpi), 600)) if dpi is not None else None
    return bytes(
        ws.render_plot(
            recording_id,
            channel_id,
            trial_index=trial_index,
            show_average=show_average,
            apply_preprocessing=apply_preprocessing,
            run_id=run_id,
            analysis_name=analysis_name,
            params=params,
            start_s=start_s,
            end_s=end_s,
            output_path=output_path,
            dpi=bounded_dpi,
            max_plot_points=bounded_points,
            figure_type=figure_type,
        )
    )


def export_results_csv_impl(
    ws: Any,
    output_path: str,
    run_ids: Optional[list[str]] = None,
    results: Optional[list[dict[str, Any]]] = None,
    analysis_config: Optional[dict[str, Any]] = None,
    layout: str = "wide",
    aggregate_by_file: bool = True,
    group_by_key: str = "Condition",
    metric: Optional[str] = None,
) -> dict[str, Any]:
    """Export cached runs or explicit result dicts across `wide`, `tidy`, `prism`, `xlsx`, and `json`."""
    return dict(
        ws.export_results_csv(
            output_path,
            run_ids=run_ids,
            results=results,
            analysis_config=analysis_config,
            layout=layout,
            aggregate_by_file=aggregate_by_file,
            group_by_key=group_by_key,
            metric=metric,
        )
    )


def export_traces_impl(
    ws: Any,
    recording_id: str,
    output_path: str,
    fmt: str = "auto",
    mode: str = "raw",
    trial_indices: Optional[list[int]] = None,
    channel_ids: Optional[list[str]] = None,
    split_by_sweep: bool = False,
    include_commands: bool = True,
) -> dict[str, Any]:
    """Export raw, preprocessed, or trial-averaged waveforms to CSV, TSV, MAT, or NPZ."""
    return dict(
        ws.export_traces(
            recording_id,
            output_path,
            fmt=fmt,
            mode=mode,
            trial_indices=trial_indices,
            channel_ids=channel_ids,
            split_by_sweep=split_by_sweep,
            include_commands=include_commands,
        )
    )


def _merge_nwb_session_metadata(
    session_metadata: Optional[dict[str, Any]],
    subject_id: Optional[str],
    session_description: Optional[str],
    species: Optional[str],
) -> dict[str, Any]:
    """Merge top-level NWB convenience fields into *session_metadata* without mutating caller input."""
    merged = dict(session_metadata or {})
    if subject_id is not None:
        merged["subject_id"] = subject_id
    if session_description is not None:
        merged["session_description"] = session_description
    if species is not None:
        merged["species"] = species
    return merged


def export_nwb_impl(
    ws: Any,
    recording_id: str,
    output_path: str,
    subject_id: Optional[str] = None,
    session_description: Optional[str] = None,
    species: Optional[str] = None,
    session_metadata: Optional[dict[str, Any]] = None,
    run_ids: Optional[list[str]] = None,
    strict_dandi: bool = False,
    channel_roles: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Export an open recording (and optional cached run results) to a DANDI/NWB 2.x file."""
    merged_meta = _merge_nwb_session_metadata(session_metadata, subject_id, session_description, species)
    return dict(
        ws.export_nwb(
            recording_id,
            output_path,
            session_metadata=merged_meta,
            run_ids=run_ids,
            strict_dandi=strict_dandi,
            channel_roles=channel_roles,
        )
    )


def generate_methods_text_impl(
    ws: Any,
    analyses_performed: Optional[list[dict[str, Any]]] = None,
    run_ids: Optional[list[str]] = None,
    file_format: str = "",
    n_cells: int = 0,
    n_recordings: int = 0,
) -> dict[str, Any]:
    """Generate publication-ready Methods text, software citation, and markdown summary."""
    return dict(
        ws.generate_methods_text(
            analyses_performed=analyses_performed,
            run_ids=run_ids,
            file_format=file_format,
            n_cells=n_cells,
            n_recordings=n_recordings,
        )
    )


def register_export_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register render_plot, export_results_csv, export_nwb, and generate_methods_text tools."""
    from ._sdk_compat import add_mcp_tool, resolve_mcp_image_class

    Image = resolve_mcp_image_class()

    def render_plot(
        recording_id: str,
        channel_id: str,
        trial_index: int = 0,
        show_average: bool = False,
        apply_preprocessing: bool = True,
        run_id: Optional[str] = None,
        analysis_name: Optional[str] = None,
        params: Optional[dict[str, Any]] = None,
        start_s: Optional[float] = None,
        end_s: Optional[float] = None,
        output_path: Optional[str] = None,
        dpi: Optional[int] = None,
        max_plot_points: int = 4000,
        figure_type: str = "trace",
    ) -> Image:
        """Render a trace or derived summary figure (`figure_type='trace'|'summary'|'auto'`)."""
        png_bytes = render_plot_bytes_impl(
            get_workspace(),
            recording_id,
            channel_id,
            trial_index=trial_index,
            show_average=show_average,
            apply_preprocessing=apply_preprocessing,
            run_id=run_id,
            analysis_name=analysis_name,
            params=params,
            start_s=start_s,
            end_s=end_s,
            output_path=output_path,
            dpi=dpi,
            max_plot_points=max_plot_points,
            figure_type=figure_type,
        )
        return Image(data=png_bytes, format="png")

    def export_results_csv(
        output_path: str,
        run_ids: Optional[list[str]] = None,
        results: Optional[list[dict[str, Any]]] = None,
        analysis_config: Optional[dict[str, Any]] = None,
        layout: str = "wide",
        aggregate_by_file: bool = True,
        group_by_key: str = "Condition",
        metric: Optional[str] = None,
    ) -> dict[str, Any]:
        """Export cached runs or result rows in `wide`, `tidy`, `prism`, `xlsx` (multi-sheet), or `json` layout."""
        return export_results_csv_impl(
            get_workspace(),
            output_path,
            run_ids=run_ids,
            results=results,
            analysis_config=analysis_config,
            layout=layout,
            aggregate_by_file=aggregate_by_file,
            group_by_key=group_by_key,
            metric=metric,
        )

    def export_traces(
        recording_id: str,
        output_path: str,
        fmt: str = "auto",
        mode: str = "raw",
        trial_indices: Optional[list[int]] = None,
        channel_ids: Optional[list[str]] = None,
        split_by_sweep: bool = False,
        include_commands: bool = True,
    ) -> dict[str, Any]:
        """Export raw, preprocessed, or trial-averaged waveforms to CSV, TSV, MAT, or NPZ."""
        return export_traces_impl(
            get_workspace(),
            recording_id,
            output_path,
            fmt=fmt,
            mode=mode,
            trial_indices=trial_indices,
            channel_ids=channel_ids,
            split_by_sweep=split_by_sweep,
            include_commands=include_commands,
        )

    def export_nwb(
        recording_id: str,
        output_path: str,
        subject_id: Optional[str] = None,
        session_description: Optional[str] = None,
        species: Optional[str] = None,
        session_metadata: Optional[dict[str, Any]] = None,
        run_ids: Optional[list[str]] = None,
        strict_dandi: bool = False,
        channel_roles: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """Export an open recording (and optional cached analysis run_ids) to an NWB 2.x file."""
        return export_nwb_impl(
            get_workspace(),
            recording_id,
            output_path,
            subject_id=subject_id,
            session_description=session_description,
            species=species,
            session_metadata=session_metadata,
            run_ids=run_ids,
            strict_dandi=strict_dandi,
            channel_roles=channel_roles,
        )

    def generate_methods_text(
        analyses_performed: Optional[list[dict[str, Any]]] = None,
        run_ids: Optional[list[str]] = None,
        file_format: str = "",
        n_cells: int = 0,
        n_recordings: int = 0,
    ) -> dict[str, Any]:
        """Generate publication-ready Methods text, software citation, and parameter table."""
        return generate_methods_text_impl(
            get_workspace(),
            analyses_performed=analyses_performed,
            run_ids=run_ids,
            file_format=file_format,
            n_cells=n_cells,
            n_recordings=n_recordings,
        )

    add_mcp_tool(server, render_plot, structured_output=False)
    for tool in (export_results_csv, export_traces, export_nwb, generate_methods_text):
        add_mcp_tool(server, tool, structured_output=True)
