"""Local MCP entry point for Synaptipy analysis plugin drafts."""

import argparse
import re
import sys
from importlib.resources import files
from pathlib import Path
from typing import Any

from synaptipy import __version__

from .store import save_draft, validate_draft

INSTRUCTIONS = """Generate a pure measurement function and its @AnalysisRegistry.register wrapper.
Establish the input units, time reference, and any stimulus timing or secondary channel with the
researcher before choosing defaults. Synaptipy handles reading, configured preprocessing, GUI
construction, batch scheduling, and export. Call get_plugin_context before writing source.
Derive numerical expectations directly from the synthetic signal and measurement definition.
Save a draft, validate the returned revision, and show the expected and actual values to the
researcher. Direct the researcher to Help > Review Plugin Drafts to review and install that revision.
Save another draft if the source, definition, or tests change.
"""

SYNTHETIC_TEST = {
    "name": "Known signal",
    "units": "mV",
    "sampling_rate": 1000,
    "sample_count": 1000,
    "sweeps": [{"initial": -65.0, "steps": [{"start_s": 0.5, "end_s": 0.8, "value": -59.0}]}],
    "params": {"baseline_start": 0.1, "baseline_end": 0.2, "response_start": 0.6, "response_end": 0.7},
    "expected": {"Delta_mV": 6.0},
    "atol": 1e-8,
}


def _templates_root() -> Any:
    """Resolve ``synaptipy.templates`` across source, wheel, and frozen PyInstaller bundles."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        bundled = Path(sys._MEIPASS) / "synaptipy" / "templates"
        if bundled.is_dir():
            return bundled
    return files("synaptipy.templates")


def get_plugin_context(measurement: str) -> dict[str, Any]:
    """Get the local Synaptipy plugin contract and example source for a measurement."""
    from synaptipy.core.analysis.contracts import ANALYSIS_RESULT_SCHEMA_VERSION, PER_EVENT_COLUMN_SPECS
    from synaptipy.core.analysis.registry import ANALYSIS_PLUGIN_API_VERSION

    templates = _templates_root()
    examples = templates.joinpath("mcp")
    description = measurement.lower()
    if re.search(r"\b(event\w*|spik\w*|peaks?|crossings?|eps[cp]s?|ips[cp]s?)\b", description):
        example = "threshold_events.py"
    elif re.search(r"stimulus.locked|\b(ttl|jitter|opto\w*)\b|across sweeps|compare sweeps", description):
        example = "stimulus_sweep_difference.py"
    else:
        example = "two_window_voltage.py"
    return {
        "measurement": measurement,
        "synaptipy_version": __version__,
        "plugin_api_version": ANALYSIS_PLUGIN_API_VERSION,
        "result_schema_version": ANALYSIS_RESULT_SCHEMA_VERSION,
        "instructions": INSTRUCTIONS,
        "template": templates.joinpath("plugin_template.py").read_text(encoding="utf-8"),
        "example": {"filename": example, "source": examples.joinpath(example).read_text(encoding="utf-8")},
        "declarations": {
            "signature": "(data, time, sampling_rate, **kwargs). Time is in sweep-relative seconds and rate is in Hz.",
            "units": (
                'Use supported_channel_units=("mV",) for voltage-only measurements. The reader also supports '
                "current and low-rate optical traces in ΔF/F, %, and a.u. Declare the actual accepted channel units "
                "and include the output units in scalar result keys or labels."
            ),
            "sweeps": (
                "Leave expects_list=False for a single 1-D sweep or averaged trace. Set expects_list=True only "
                "for comparisons across sweeps, where data and time are parallel lists of arrays. Use batch "
                "scope channel_set for a sweep comparison."
            ),
            "protocol": (
                'Use protocol_requirements={"families": ("signal_only",)} for a trace-only metric. For a '
                "stimulus-locked analysis declare the applicable protocol families and requires_stimulus_timing=True. "
                'Use requires_secondary_channel={"param_name": "ttl_data", "label": "Stimulus channel"} when a '
                "secondary trace is needed. The batch task names it via secondary_channel. Verified protocol "
                "assignments establish eligibility and segment bounds. Obtain times for the calculation from "
                "the selected secondary trace or explicit GUI parameters."
            ),
            "parameters": (
                "Declare ui_params as a list of dicts with name, label, type, default and optional bounds, "
                "decimals, choices, or tooltip. Use baseline_start/baseline_end and response_start/response_end "
                "(float, seconds) to get two independently draggable regions. Match wrapper defaults to GUI defaults."
            ),
            "plots": (
                "Declare plots as a list of dicts. Use hlines with data=[metric keys], markers with x/y result keys, "
                "or interactive_region with a pair of GUI parameter names for a custom single window. "
                "The named baseline and response pairs already create regions."
            ),
            "results": (
                "Return a mapping of metrics or an AnalysisResult. Public metrics feed tables and export. "
                "Use private keys or plot_payload for overlay-only data. Return an error metric for an invalid input."
            ),
            "per_event": {
                "columns": dict(PER_EVENT_COLUMN_SPECS),
                "alignment": (
                    "Provide aligned 1-D metric arrays. A populated event_aucs or a finite time array sets "
                    "the event count. event_types can supply aligned event labels. event_indices with "
                    "plots=[{'type': 'event_markers'}] enables interactive curation."
                ),
            },
        },
        "test_case_example": SYNTHETIC_TEST,
        "test_case_format": (
            "Supply 1-16 cases. Each sweep is an explicit array of sample_count values or an initial level with "
            "constant steps on half-open [start_s, end_s) intervals. Add secondary={units, sweeps} when needed. "
            "Add protocol={protocol_family, source, verified, parameters} for a synthetic Protocol Map assignment. "
            "Expected values are public metric keys with scalars or aligned lists. atol is an absolute numeric "
            "tolerance. The worker compares registry and batch results and probes declared compatibility checks."
        ),
    }


def save_plugin_draft(name: str, definition: str | dict, source: str, test_cases: list[dict]) -> dict[str, Any]:
    """Save a measurement definition, Python source, and independent synthetic test cases as a reviewable draft."""
    return save_draft(name, definition, source, test_cases)


def validate_plugin_draft(draft_id: str, revision: str) -> dict[str, Any]:
    """Test this saved revision in the isolated validator and return expected and observed results."""
    return validate_draft(draft_id, revision)


def create_mcp_server(mode: str = "full", **kwargs: Any) -> Any:
    """Create and configure the local Synaptipy FastMCP server."""
    from synaptipy.application.mcp.server import create_mcp_server as _create_mcp_server

    return _create_mcp_server(mode=mode, **kwargs)


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for ``synaptipy-mcp``."""
    parser = argparse.ArgumentParser(description="Synaptipy local electrophysiology and plugin-draft MCP server")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--prepare-validator", action="store_true", help="Build the local Docker validation image")
    parser.add_argument(
        "--mode",
        choices=("full", "drafts"),
        default="full",
        help="MCP tool surface mode: 'full' (default) or 'drafts'",
    )
    parser.add_argument(
        "--allowed-dir",
        dest="allowed_dirs",
        action="append",
        type=Path,
        default=None,
        help="Restrict file reading and export to this root directory (repeatable)",
    )
    parser.add_argument(
        "--max-cached-recordings",
        type=int,
        default=None,
        help="Maximum open recordings retained in the LRU RAM cache",
    )
    parser.add_argument(
        "--max-ram-gb",
        type=float,
        default=None,
        help="Maximum RAM budget in GiB for batch execution and trace caching",
    )
    return parser


def _server_kwargs_from_args(args: argparse.Namespace) -> dict[str, Any]:
    """Extract non-default server keyword arguments so default CLI calls invoke create_mcp_server()."""
    kwargs: dict[str, Any] = {}
    if args.mode != "full":
        kwargs["mode"] = args.mode
    if args.allowed_dirs:
        kwargs["allowed_roots"] = list(args.allowed_dirs)
    if args.max_cached_recordings is not None:
        kwargs["max_cached_recordings"] = args.max_cached_recordings
    if args.max_ram_gb is not None:
        kwargs["max_ram_gb"] = args.max_ram_gb
    return kwargs


def main(argv: list[str] | None = None) -> None:
    """Prepare the validator image or serve Synaptipy MCP tools over stdio."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.prepare_validator:
        from .sandbox import prepare_validator

        prepare_validator()
        return

    from synaptipy.application.mcp.hygiene import configure_stdio_hygiene

    configure_stdio_hygiene()
    server_kwargs = _server_kwargs_from_args(args)
    try:
        mcp_server = create_mcp_server(**server_kwargs) if server_kwargs else create_mcp_server()
    except ModuleNotFoundError as exc:
        if not (exc.name or "").startswith("mcp"):
            raise
        parser.exit(1, 'Install the Synaptipy MCP extra with: python -m pip install "synaptipy[mcp]"\n')

    mcp_server.run(transport="stdio")


if __name__ == "__main__":
    main()
