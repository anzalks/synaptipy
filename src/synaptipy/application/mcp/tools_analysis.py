"""
Single/multi-sweep analysis, paginated events, batch pipelines, and parameter template MCP tools.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import asyncio
import inspect
from typing import Any, Callable, Optional


def list_analyses_impl(ws: Any, include_plugins: bool = True, compact: bool = True) -> dict[str, Any]:
    """Return executable core and approved plugin analyses (compact by default)."""
    items = list(ws.list_analyses(include_plugins=include_plugins, compact=compact))
    return {
        "count": len(items),
        "include_plugins": bool(include_plugins),
        "compact": bool(compact),
        "analyses": items,
    }


def get_analysis_schema_impl(ws: Any, analysis_name: str) -> dict[str, Any]:
    """Return full parameter, unit, protocol, and plot metadata for *analysis_name*."""
    return dict(ws.get_analysis_schema(analysis_name))


def _resolve_optional_time_window(
    start_s: Optional[float],
    end_s: Optional[float],
) -> Optional[tuple[float, float]]:
    """Convert optional start_s/end_s bounds into an explicit (start_s, end_s) tuple."""
    if start_s is None and end_s is None:
        return None
    if start_s is None or end_s is None:
        raise ValueError("Provide both start_s and end_s when specifying an analysis time window.")
    t0 = float(start_s)
    t1 = float(end_s)
    if t1 <= t0:
        raise ValueError("end_s must be greater than start_s.")
    return (t0, t1)


def run_analysis_impl(
    ws: Any,
    recording_id: str,
    analysis_name: str,
    channel_id: str,
    scope: str = "first_trial",
    trial_index: int = 0,
    trial_indices: Optional[list[int]] = None,
    params: Optional[dict[str, Any]] = None,
    secondary_channel_id: Optional[str] = None,
    start_s: Optional[float] = None,
    end_s: Optional[float] = None,
    apply_preprocessing: bool = True,
) -> dict[str, Any]:
    """Execute a registered analysis on an open recording and cache the run for plots/events/export."""
    window = _resolve_optional_time_window(start_s, end_s)
    return dict(
        ws.run_analysis(
            recording_id,
            analysis_name,
            channel_id,
            scope=scope,
            trial_index=trial_index,
            trial_indices=trial_indices,
            params=params,
            secondary_channel_id=secondary_channel_id,
            time_window=window,
            apply_preprocessing=apply_preprocessing,
        )
    )


def get_detected_events_impl(
    ws: Any,
    run_id: str,
    offset: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """Return a bounded paginated slice of per-event kinetics from a cached analysis run."""
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(int(limit), 1000))
    return dict(ws.get_detected_events(run_id, offset=safe_offset, limit=safe_limit))


def _invoke_ctx_report_progress(reporter: Callable[..., Any], current: int, total: int, message: str) -> Any:
    """Invoke a sync or async Context.report_progress method with compatible arguments."""
    try:
        sig = inspect.signature(reporter)
        if "message" in sig.parameters:
            return reporter(float(current), float(total), message=message)
        return reporter(float(current), float(total))
    except (TypeError, ValueError, RuntimeError):
        return None


def _build_mcp_progress_callback(ctx: Any) -> Optional[Callable[[int, int, str], None]]:
    """Build a BatchAnalysisEngine progress callback bridged to FastMCP Context.report_progress."""
    if ctx is None or not hasattr(ctx, "report_progress"):
        return None
    reporter = ctx.report_progress

    def _on_progress(current: int, total: int, message: str) -> None:
        """Forward batch file/chunk completion progress to the active MCP Context."""
        outcome = _invoke_ctx_report_progress(reporter, current, total, message)
        if inspect.iscoroutine(outcome):
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(outcome)
            except RuntimeError:
                outcome.close()

    return _on_progress


def run_batch_pipeline_impl(
    ws: Any,
    files: list[str],
    pipeline: list[dict[str, Any]],
    output_csv_path: Optional[str] = None,
    channel_filter: Optional[list[str]] = None,
    max_workers: Optional[int] = None,
    max_ram_gb: Optional[float] = None,
    parallelize_sweeps: bool = False,
    cross_file_average: bool = False,
    random_seed: Optional[int] = None,
    max_preview_rows: int = 10,
    ctx: Any = None,
) -> dict[str, Any]:
    """Run BatchAnalysisEngine across a recording cohort with low-end hardware limits and MCP progress."""
    bounded_preview = max(0, min(int(max_preview_rows), 500))
    progress_cb = _build_mcp_progress_callback(ctx)
    return dict(
        ws.run_batch_pipeline(
            files,
            pipeline,
            channel_filter=channel_filter,
            output_csv_path=output_csv_path,
            max_workers=max_workers,
            max_ram_gb=max_ram_gb,
            parallelize_sweeps=parallelize_sweeps,
            cross_file_average=cross_file_average,
            random_seed=random_seed,
            max_preview_rows=bounded_preview,
            progress_callback=progress_cb,
        )
    )


def list_parameter_templates_impl(
    ws: Any,
    analysis_type: str = "",
    include_builtin: bool = True,
) -> dict[str, Any]:
    """List saved and built-in parameter templates."""
    items = list(ws.list_parameter_templates(analysis_type=analysis_type, include_builtin=include_builtin))
    return {
        "count": len(items),
        "analysis_type": analysis_type,
        "templates": items,
    }


def save_parameter_template_impl(
    ws: Any,
    name: str,
    parameters: dict[str, Any],
    description: str = "",
    analysis_type: str = "",
) -> dict[str, Any]:
    """Save an analysis parameter preset as a JSON template."""
    return dict(
        ws.save_parameter_template(
            name=name,
            parameters=parameters,
            description=description,
            analysis_type=analysis_type,
        )
    )


def load_parameter_template_impl(ws: Any, name: str) -> dict[str, Any]:
    """Load parameters from a saved or built-in template by name."""
    return dict(ws.load_parameter_template(name))


def _register_single_analysis_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register list_analyses, get_analysis_schema, run_analysis, and get_detected_events."""

    def list_analyses(include_plugins: bool = True, compact: bool = True) -> dict[str, Any]:
        """List executable core and approved plugin analyses (compact=True omits verbose prose)."""
        return list_analyses_impl(get_workspace(), include_plugins=include_plugins, compact=compact)

    def get_analysis_schema(analysis_name: str) -> dict[str, Any]:
        """Get full parameter definitions, accepted channel units, protocol rules, and plot specs."""
        return get_analysis_schema_impl(get_workspace(), analysis_name)

    def run_analysis(
        recording_id: str,
        analysis_name: str,
        channel_id: str,
        scope: str = "first_trial",
        trial_index: int = 0,
        trial_indices: Optional[list[int]] = None,
        params: Optional[dict[str, Any]] = None,
        secondary_channel_id: Optional[str] = None,
        start_s: Optional[float] = None,
        end_s: Optional[float] = None,
        apply_preprocessing: bool = True,
    ) -> dict[str, Any]:
        """Execute an analysis on an open recording and return compact metrics plus a cached run_id."""
        return run_analysis_impl(
            get_workspace(),
            recording_id,
            analysis_name,
            channel_id,
            scope=scope,
            trial_index=trial_index,
            trial_indices=trial_indices,
            params=params,
            secondary_channel_id=secondary_channel_id,
            start_s=start_s,
            end_s=end_s,
            apply_preprocessing=apply_preprocessing,
        )

    def get_detected_events(run_id: str, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        """Paginate per-event measurements (times, amplitudes, kinetics) for a cached analysis run_id."""
        return get_detected_events_impl(get_workspace(), run_id, offset=offset, limit=limit)

    for tool in (list_analyses, get_analysis_schema, run_analysis, get_detected_events):
        server.add_tool(tool, structured_output=True)


def _register_batch_and_template_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register run_batch_pipeline (with FastMCP Context progress) and parameter template tools."""
    from mcp.server import fastmcp as _fastmcp_mod

    ContextType: Any = getattr(_fastmcp_mod, "Context", Any)

    def run_batch_pipeline(
        files: list[str],
        pipeline: list[dict[str, Any]],
        output_csv_path: Optional[str] = None,
        channel_filter: Optional[list[str]] = None,
        max_workers: Optional[int] = None,
        max_ram_gb: Optional[float] = None,
        parallelize_sweeps: bool = False,
        cross_file_average: bool = False,
        random_seed: Optional[int] = None,
        max_preview_rows: int = 10,
        ctx: Optional[ContextType] = None,
    ) -> dict[str, Any]:
        """Run a multi-file BatchAnalysisEngine pipeline with column summaries and provenance sidecar."""
        return run_batch_pipeline_impl(
            get_workspace(),
            files,
            pipeline,
            output_csv_path=output_csv_path,
            channel_filter=channel_filter,
            max_workers=max_workers,
            max_ram_gb=max_ram_gb,
            parallelize_sweeps=parallelize_sweeps,
            cross_file_average=cross_file_average,
            random_seed=random_seed,
            max_preview_rows=max_preview_rows,
            ctx=ctx,
        )

    def list_parameter_templates(analysis_type: str = "", include_builtin: bool = True) -> dict[str, Any]:
        """List saved user parameter templates and built-in protocol presets."""
        return list_parameter_templates_impl(
            get_workspace(),
            analysis_type=analysis_type,
            include_builtin=include_builtin,
        )

    def save_parameter_template(
        name: str,
        parameters: dict[str, Any],
        description: str = "",
        analysis_type: str = "",
    ) -> dict[str, Any]:
        """Save a named analysis parameter preset for reproducible reuse across sessions."""
        return save_parameter_template_impl(
            get_workspace(),
            name=name,
            parameters=parameters,
            description=description,
            analysis_type=analysis_type,
        )

    def load_parameter_template(name: str) -> dict[str, Any]:
        """Load an analysis parameter preset by name from saved or built-in templates."""
        return load_parameter_template_impl(get_workspace(), name)

    for tool in (
        run_batch_pipeline,
        list_parameter_templates,
        save_parameter_template,
        load_parameter_template,
    ):
        server.add_tool(tool, structured_output=True)


def register_analysis_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register single/multi-sweep analysis, paginated events, batch, and template MCP tools."""
    _register_single_analysis_tools(server, get_workspace)
    _register_batch_and_template_tools(server, get_workspace)
