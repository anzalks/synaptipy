"""
System status, format discovery, recording lifecycle, and trace preview MCP tools.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from typing import Any, Callable, Optional


def get_system_status_impl(ws: Any) -> dict[str, Any]:
    """Return hardware profile, low-RAM limits, cache state, and Qt-free runtime verification."""
    return dict(ws.get_system_status())


def list_supported_formats_impl(ws: Any, tier: Optional[str] = None) -> dict[str, Any]:
    """Return supported electrophysiology file extensions, Neo readers, and validation tiers."""
    from synaptipy.infrastructure.file_readers.format_support import format_support

    base = dict(ws.list_supported_formats())
    extensions = list(base.get("extensions", []))
    tier_filter = str(tier).strip().lower() if tier else ""
    tier_details: list[dict[str, str]] = []
    filtered_exts: list[str] = []
    for ext in extensions:
        support = format_support(ext).as_dict()
        if tier_filter and support.get("tier") != tier_filter:
            continue
        filtered_exts.append(ext)
        tier_details.append(support)

    return {
        "total_extensions": len(filtered_exts),
        "extensions": filtered_exts,
        "support_tiers": tier_details,
        "readers": base.get("readers", {}),
    }


def open_recording_impl(
    ws: Any,
    file_path: str,
    lazy_load: Optional[bool] = None,
    recording_id: Optional[str] = None,
) -> dict[str, Any]:
    """Open or reuse a cached recording within workspace allowed_roots."""
    return dict(ws.open_recording(file_path, lazy_load=lazy_load, recording_id=recording_id))


def list_open_recordings_impl(ws: Any) -> dict[str, Any]:
    """Return structured list of currently open recordings in the workspace LRU cache."""
    items = list(ws.list_open_recordings())
    return {
        "count": len(items),
        "max_cached_recordings": int(getattr(ws, "max_cached_recordings", len(items))),
        "recordings": items,
    }


def inspect_recording_impl(ws: Any, recording_id: str) -> dict[str, Any]:
    """Inspect channels, sweeps, sampling rates, metadata, and protocol assignments."""
    return dict(ws.inspect_recording(recording_id))


def update_recording_metadata_impl(
    ws: Any,
    recording_id: str,
    subject_id: Optional[str] = None,
    cell_id: Optional[str] = None,
    recording_temperature: Optional[float] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Update subject/cell hierarchy, temperature, and custom metadata on an open recording."""
    return dict(
        ws.update_recording_metadata(
            recording_id,
            subject_id=subject_id,
            cell_id=cell_id,
            recording_temperature=recording_temperature,
            metadata_updates=metadata,
        )
    )


def get_trace_preview_impl(
    ws: Any,
    recording_id: str,
    channel_id: str,
    trial_index: int = 0,
    max_points: int = 600,
    show_average: bool = False,
    apply_preprocessing: bool = True,
    start_s: Optional[float] = None,
    end_s: Optional[float] = None,
) -> dict[str, Any]:
    """Return a bounded min-max envelope decimated trace preview and full-resolution statistics."""
    bounded_points = max(4, min(int(max_points), 4000))
    return dict(
        ws.get_trace_preview(
            recording_id,
            channel_id,
            trial_index=trial_index,
            show_average=show_average,
            apply_preprocessing=apply_preprocessing,
            start_s=start_s,
            end_s=end_s,
            max_points=bounded_points,
        )
    )


def close_recording_impl(ws: Any, recording_id: str) -> dict[str, Any]:
    """Close an open recording, release underlying Neo file handles, and reclaim memory."""
    return dict(ws.close_recording(recording_id))


def _register_system_and_open_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register system status, format discovery, open_recording, and list_open_recordings tools."""

    def get_system_status() -> dict[str, Any]:
        """Get Synaptipy version, host RAM/CPU limits, cache budgets, and Qt-free runtime state."""
        return get_system_status_impl(get_workspace())

    def list_supported_formats(tier: Optional[str] = None) -> dict[str, Any]:
        """List supported electrophysiology file formats and Neo readers (optional tier='validated')."""
        return list_supported_formats_impl(get_workspace(), tier=tier)

    def open_recording(
        file_path: str,
        lazy_load: Optional[bool] = None,
        recording_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Open an electrophysiology or optical recording file into the LRU workspace cache."""
        return open_recording_impl(get_workspace(), file_path, lazy_load=lazy_load, recording_id=recording_id)

    def list_open_recordings() -> dict[str, Any]:
        """List all recordings currently open in the workspace LRU cache."""
        return list_open_recordings_impl(get_workspace())

    from ._sdk_compat import add_mcp_tool

    for tool in (get_system_status, list_supported_formats, open_recording, list_open_recordings):
        add_mcp_tool(server, tool, structured_output=True)


def _register_inspect_and_preview_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register inspect_recording, update_recording_metadata, get_trace_preview, and close_recording."""

    def inspect_recording(recording_id: str) -> dict[str, Any]:
        """Inspect detailed channel metadata, sweep counts, trial exclusions, and ProtocolMap state."""
        return inspect_recording_impl(get_workspace(), recording_id)

    def update_recording_metadata(
        recording_id: str,
        subject_id: Optional[str] = None,
        cell_id: Optional[str] = None,
        recording_temperature: Optional[float] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Update subject_id, cell_id, recording_temperature (Celsius), or custom metadata dict."""
        return update_recording_metadata_impl(
            get_workspace(),
            recording_id,
            subject_id=subject_id,
            cell_id=cell_id,
            recording_temperature=recording_temperature,
            metadata=metadata,
        )

    def get_trace_preview(
        recording_id: str,
        channel_id: str,
        trial_index: int = 0,
        max_points: int = 600,
        show_average: bool = False,
        apply_preprocessing: bool = True,
        start_s: Optional[float] = None,
        end_s: Optional[float] = None,
    ) -> dict[str, Any]:
        """Get a peak-preserving min-max decimated trace preview (default 600 points) and summary stats."""
        return get_trace_preview_impl(
            get_workspace(),
            recording_id,
            channel_id,
            trial_index=trial_index,
            max_points=max_points,
            show_average=show_average,
            apply_preprocessing=apply_preprocessing,
            start_s=start_s,
            end_s=end_s,
        )

    def close_recording(recording_id: str) -> dict[str, Any]:
        """Close an open recording, release file handles, and run garbage collection."""
        return close_recording_impl(get_workspace(), recording_id)

    from ._sdk_compat import add_mcp_tool

    for tool in (inspect_recording, update_recording_metadata, get_trace_preview, close_recording):
        add_mcp_tool(server, tool, structured_output=True)


def register_recording_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register system, format, recording lifecycle, and trace preview MCP tools."""
    _register_system_and_open_tools(server, get_workspace)
    _register_inspect_and_preview_tools(server, get_workspace)
