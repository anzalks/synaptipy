"""
Trial quality control, ProtocolMap management, and signal conditioning MCP tools.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from typing import Any, Callable, Optional


def assess_recording_qc_impl(ws: Any, recording_id: str, channel_id: Optional[str] = None) -> dict[str, Any]:
    """Evaluate trial eligibility and quality flags across sweeps of an open recording."""
    return dict(ws.assess_recording_qc(recording_id, channel_id=channel_id))


def set_excluded_trials_impl(ws: Any, recording_id: str, excluded_trials: list[int]) -> dict[str, Any]:
    """Set manual trial exclusion indices on an open recording."""
    return dict(ws.set_excluded_trials(recording_id, excluded_trials))


def get_protocol_map_impl(ws: Any, recording_id: str) -> dict[str, Any]:
    """Return the active ProtocolMap assignments for an open recording."""
    return dict(ws.get_protocol_map(recording_id))


def assign_protocol_impl(
    ws: Any,
    recording_id: str,
    protocol_family: str,
    trial_indices: list[int],
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    source: str = "manual",
    verified: bool = True,
    parameters: Optional[dict[str, Any]] = None,
    label: str = "",
    is_analysis_segment: bool = True,
) -> dict[str, Any]:
    """Assign a verified or manual protocol segment/annotation to one or more trials."""
    return dict(
        ws.assign_protocol(
            recording_id,
            protocol_family,
            trial_indices,
            start_time=start_time,
            end_time=end_time,
            source=source,
            verified=verified,
            parameters=parameters,
            label=label,
            is_analysis_segment=is_analysis_segment,
        )
    )


def clear_protocol_map_impl(
    ws: Any,
    recording_id: str,
    assignment_id: Optional[str] = None,
) -> dict[str, Any]:
    """Remove a single protocol assignment by ID or clear the entire ProtocolMap."""
    return dict(ws.clear_protocol_map(recording_id, assignment_id=assignment_id))


def list_preprocessors_impl(ws: Any) -> dict[str, Any]:
    """List built-in SignalProcessingPipeline slots and registered batch preprocessors."""
    return dict(ws.list_preprocessors())


def configure_preprocessing_impl(
    ws: Any,
    recording_id: str,
    settings: dict[str, Any] | list[dict[str, Any]],
) -> dict[str, Any]:
    """Configure non-destructive baseline, artifact, reference, or filter conditioning."""
    return dict(ws.configure_preprocessing(recording_id, settings))


def get_preprocessing_impl(ws: Any, recording_id: str) -> dict[str, Any]:
    """Inspect active signal conditioning steps on an open recording."""
    return dict(ws.get_preprocessing(recording_id))


def clear_preprocessing_impl(ws: Any, recording_id: str) -> dict[str, Any]:
    """Clear active signal conditioning steps on an open recording."""
    return dict(ws.clear_preprocessing(recording_id))


def _register_qc_and_protocol_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register trial QC and ProtocolMap MCP tools."""

    def assess_recording_qc(recording_id: str, channel_id: Optional[str] = None) -> dict[str, Any]:
        """Assess per-trial trace eligibility (NaN/flatline/non-monotonic axes and manual exclusions)."""
        return assess_recording_qc_impl(get_workspace(), recording_id, channel_id=channel_id)

    def set_excluded_trials(recording_id: str, excluded_trials: list[int]) -> dict[str, Any]:
        """Set zero-based trial indices manually excluded from averaging and multi-trial analyses."""
        return set_excluded_trials_impl(get_workspace(), recording_id, excluded_trials)

    def get_protocol_map(recording_id: str) -> dict[str, Any]:
        """Get the serialized ProtocolMap assignments for an open recording."""
        return get_protocol_map_impl(get_workspace(), recording_id)

    def assign_protocol(
        recording_id: str,
        protocol_family: str,
        trial_indices: list[int],
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
        source: str = "manual",
        verified: bool = True,
        parameters: Optional[dict[str, Any]] = None,
        label: str = "",
        is_analysis_segment: bool = True,
    ) -> dict[str, Any]:
        """Assign a protocol family (e.g. 'current_step', 'paired_pulse', 'optogenetic') to trials."""
        return assign_protocol_impl(
            get_workspace(),
            recording_id,
            protocol_family,
            trial_indices,
            start_time=start_time,
            end_time=end_time,
            source=source,
            verified=verified,
            parameters=parameters,
            label=label,
            is_analysis_segment=is_analysis_segment,
        )

    def clear_protocol_map(recording_id: str, assignment_id: Optional[str] = None) -> dict[str, Any]:
        """Remove one protocol assignment by assignment_id or reset the entire ProtocolMap."""
        return clear_protocol_map_impl(get_workspace(), recording_id, assignment_id=assignment_id)

    from ._sdk_compat import add_mcp_tool

    for tool in (
        assess_recording_qc,
        set_excluded_trials,
        get_protocol_map,
        assign_protocol,
        clear_protocol_map,
    ):
        add_mcp_tool(server, tool, structured_output=True)


def _register_signal_conditioning_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register signal preprocessing inspection and configuration MCP tools."""

    def list_preprocessors() -> dict[str, Any]:
        """List supported baseline, filter, artifact, and reference preprocessing methods."""
        return list_preprocessors_impl(get_workspace())

    def configure_preprocessing(
        recording_id: str,
        settings: dict[str, Any] | list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Configure non-destructive preprocessing slots or ordered pipeline step dicts on a recording."""
        return configure_preprocessing_impl(get_workspace(), recording_id, settings)

    def get_preprocessing(recording_id: str) -> dict[str, Any]:
        """Get active preprocessing pipeline steps configured on a recording."""
        return get_preprocessing_impl(get_workspace(), recording_id)

    def clear_preprocessing(recording_id: str) -> dict[str, Any]:
        """Clear all active preprocessing steps on a recording."""
        return clear_preprocessing_impl(get_workspace(), recording_id)

    from ._sdk_compat import add_mcp_tool

    for tool in (list_preprocessors, configure_preprocessing, get_preprocessing, clear_preprocessing):
        add_mcp_tool(server, tool, structured_output=True)


def register_conditioning_tools(server: Any, get_workspace: Callable[[], Any]) -> None:
    """Register Trial QC, ProtocolMap, and Signal Conditioning MCP tools."""
    _register_qc_and_protocol_tools(server, get_workspace)
    _register_signal_conditioning_tools(server, get_workspace)
