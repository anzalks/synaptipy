"""
Full-featured, Qt-free Synaptipy FastMCP server built on HeadlessWorkspace.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import atexit
import threading
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .hygiene import configure_stdio_hygiene
from .resources_prompts import register_prompts, register_resources
from .tools_plugins import register_draft_only_tools, register_full_plugin_tools

FULL_INSTRUCTIONS = """Synaptipy headless electrophysiology and optical trace analysis MCP server.
Workflow guidelines:
1. Inspect recordings before running measurements: call open_recording, inspect_recording,
   assess_recording_qc, and get_trace_preview (peak-preserving min-max envelope decimation).
2. Respect channel units and protocol compatibility: inspect get_analysis_schema first, assign or
   verify explicit ProtocolMap segments via assign_protocol when command or stimulus evidence is
   required, and exclude unstable sweeps with set_excluded_trials.
3. Keep tool payloads compact: use get_detected_events(run_id, offset, limit) to paginate per-event
   tables rather than requesting raw sample matrices, and use render_plot (with figure_type='auto',
   'trace', or 'summary') for trace and derived summary visual diagnostics.
4. For multi-file cohorts and exports, use run_batch_pipeline, export_results_csv (supporting 'wide',
   'tidy', 'prism', 'xlsx', and 'json' layouts), export_traces (CSV/TSV/MAT/NPZ waveforms), and
   export_nwb so companion provenance metadata is saved within host RAM limits, and generate
   manuscript text via generate_methods_text.
5. For custom measurements, call get_plugin_context, save_plugin_draft, and validate_plugin_draft;
   direct the researcher to Help > Review Plugin Drafts before calling reload_approved_plugins.
"""


class _LazyWorkspaceProvider:
    """Thread-safe lazy factory constructing HeadlessWorkspace only on first tool or resource call."""

    def __init__(
        self,
        *,
        allowed_roots: Optional[Sequence[Path]] = None,
        max_cached_recordings: Optional[int] = None,
        max_ram_gb: Optional[float] = None,
        workspace: Optional[Any] = None,
    ) -> None:
        """Store configuration parameters without constructing HeadlessWorkspace eagerly."""
        self._lock = threading.RLock()
        self._workspace: Optional[Any] = workspace
        self._allowed_roots: Optional[list[Path]] = (
            [Path(p) for p in allowed_roots] if allowed_roots is not None else None
        )
        self._max_cached_recordings = max_cached_recordings
        self._max_ram_gb = max_ram_gb

    @property
    def is_initialized(self) -> bool:
        """Return True once the underlying HeadlessWorkspace instance exists."""
        return self._workspace is not None

    def close(self) -> None:
        """Close the lazily instantiated HeadlessWorkspace if it was created."""
        with self._lock:
            ws = self._workspace
            self._workspace = None
        if ws is not None and hasattr(ws, "close_all"):
            try:
                ws.close_all()
            except Exception:
                pass

    def __call__(self) -> Any:
        """Return the active HeadlessWorkspace, instantiating it lazily on first use."""
        if self._workspace is not None:
            return self._workspace
        with self._lock:
            if self._workspace is None:
                from synaptipy.application.headless.workspace import HeadlessWorkspace

                self._workspace = HeadlessWorkspace(
                    allowed_roots=self._allowed_roots,
                    max_cached_recordings=self._max_cached_recordings,
                    max_ram_gb=self._max_ram_gb,
                    require_explicit_plugin_trust=True,
                )
                atexit.register(self.close)
            return self._workspace


def _build_resource_callbacks(get_workspace: Callable[[], Any]) -> dict[str, Callable[[], dict[str, Any]]]:
    """Bind lazy workspace callbacks for the six Synaptipy MCP resources."""
    from .tools_analysis import list_analyses_impl, list_parameter_templates_impl
    from .tools_conditioning import list_preprocessors_impl
    from .tools_recording import (
        get_system_status_impl,
        list_open_recordings_impl,
        list_supported_formats_impl,
    )

    return {
        "status": lambda: get_system_status_impl(get_workspace()),
        "formats": lambda: list_supported_formats_impl(get_workspace()),
        "analyses": lambda: list_analyses_impl(get_workspace()),
        "preprocessors": lambda: list_preprocessors_impl(get_workspace()),
        "recordings": lambda: list_open_recordings_impl(get_workspace()),
        "templates": lambda: list_parameter_templates_impl(get_workspace()),
    }


def create_mcp_server(
    mode: str = "full",
    *,
    allowed_roots: Optional[Sequence[Path]] = None,
    max_cached_recordings: Optional[int] = None,
    max_ram_gb: Optional[float] = None,
    workspace: Optional[Any] = None,
) -> Any:
    """Create and configure the Synaptipy FastMCP server in 'full' or 'drafts' mode."""
    normalized_mode = str(mode or "full").strip().lower()
    if normalized_mode not in ("full", "drafts"):
        raise ValueError(f"Invalid MCP mode '{mode}'. Expected 'full' or 'drafts'.")

    from ._sdk_compat import resolve_mcp_server_class

    ServerClass = resolve_mcp_server_class()

    if normalized_mode == "drafts":
        from synaptipy.application.plugin_drafts.server import INSTRUCTIONS

        draft_server = ServerClass("Synaptipy", instructions=INSTRUCTIONS)
        register_draft_only_tools(draft_server)
        return draft_server

    from .tools_analysis import register_analysis_tools
    from .tools_conditioning import register_conditioning_tools
    from .tools_export import register_export_tools
    from .tools_recording import register_recording_tools

    provider = _LazyWorkspaceProvider(
        allowed_roots=allowed_roots,
        max_cached_recordings=max_cached_recordings,
        max_ram_gb=max_ram_gb,
        workspace=workspace,
    )
    server = ServerClass("Synaptipy", instructions=FULL_INSTRUCTIONS)
    setattr(server, "_synaptipy_workspace_provider", provider)

    register_recording_tools(server, provider)
    register_conditioning_tools(server, provider)
    register_analysis_tools(server, provider)
    register_export_tools(server, provider)
    register_full_plugin_tools(server, provider)
    register_resources(server, _build_resource_callbacks(provider))
    register_prompts(server)
    return server


def main(argv: list[str] | None = None) -> None:
    """Run the Synaptipy MCP CLI entry point."""
    from synaptipy.application.plugin_drafts.server import main as _drafts_entry_main

    _drafts_entry_main(argv)


__all__ = [
    "FULL_INSTRUCTIONS",
    "configure_stdio_hygiene",
    "create_mcp_server",
    "main",
]


if __name__ == "__main__":
    main()
