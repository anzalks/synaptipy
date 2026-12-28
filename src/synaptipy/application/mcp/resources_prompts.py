"""
MCP Resources and guided scientific MCP Prompts for Synaptipy.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import json
from typing import Any, Callable


def _dump_json(payload: dict[str, Any]) -> str:
    """Serialize a structured resource dictionary as formatted UTF-8 JSON."""
    return json.dumps(payload, indent=2, ensure_ascii=False)


def build_passive_excitability_prompt(
    file_path: str = "",
    voltage_channel: str = "",
    command_channel: str = "",
) -> str:
    """Build a step-by-step neurophysiology workflow prompt for passive and firing properties."""
    target = file_path or "<file_path>"
    v_chan = voltage_channel or "<voltage_channel_id>"
    cmd_note = (
        f" Use '{command_channel}' as command/secondary evidence where needed."
        if command_channel
        else " Inspect channels to identify any recorded current-command trace."
    )
    return (
        f"Characterize passive membrane properties and intrinsic excitability for '{target}' "
        f"on channel '{v_chan}'.{cmd_note}\n"
        "1. Call open_recording, inspect_recording, and assess_recording_qc; exclude unstable sweeps "
        "with set_excluded_trials.\n"
        "2. Inspect representative sweeps with get_trace_preview (default 600 min-max points).\n"
        "3. Assign or verify a 'current_step' protocol via assign_protocol (supplying current_steps or "
        "recorded command parameters) before running step-dependent analyses.\n"
        "4. Run rmp_analysis, rin_analysis, tau_analysis, sag_ratio_analysis, capacitance_analysis, "
        "iv_curve_analysis, spike_detection, phase_plane_analysis, and excitability_analysis via run_analysis.\n"
        "5. Render diagnostic trace overlays with render_plot, export summary tables via export_results_csv "
        "or export_nwb, and draft manuscript text with generate_methods_text."
    )


def build_synaptic_events_prompt(
    file_path: str = "",
    channel_id: str = "",
    polarity: str = "negative",
) -> str:
    """Build a guided workflow prompt for auditing spontaneous or miniature synaptic events."""
    target = file_path or "<file_path>"
    chan = channel_id or "<channel_id>"
    pol = polarity or "negative"
    return (
        f"Audit synaptic events ({pol}-going deflections) in '{target}' on channel '{chan}'.\n"
        "1. Open and inspect the recording with open_recording, inspect_recording, assess_recording_qc, "
        "and get_trace_preview.\n"
        "2. Check list_preprocessors and optionally apply gentle baseline/notch conditioning with "
        "configure_preprocessing (avoid aggressive low-pass cutoffs that attenuate fast event peaks).\n"
        "3. Query get_analysis_schema for 'event_detection_threshold' or 'event_detection_deconvolution' "
        "and execute detection with run_analysis.\n"
        "4. Page through detected events via get_detected_events(run_id, offset, limit) to inspect event "
        "times, amplitudes, kinetics, and noise floor without exceeding payload budgets.\n"
        "5. Visually confirm event markers with render_plot, then call export_results_csv and "
        "generate_methods_text."
    )


def build_batch_cohort_prompt(
    directory_or_files: str = "",
    analysis_name: str = "",
    output_csv_path: str = "",
) -> str:
    """Build a guided workflow prompt for reproducible multi-file cohort batch execution."""
    cohort = directory_or_files or "<recording_files>"
    analysis = analysis_name or "<analysis_name>"
    out_csv = output_csv_path or "<output_csv_path>"
    return (
        f"Run a reproducible batch cohort analysis ('{analysis}') across {cohort} and export to '{out_csv}'.\n"
        "1. Check host RAM and worker limits with get_system_status and review available parameter "
        "presets with list_parameter_templates / load_parameter_template.\n"
        "2. Open one representative file (open_recording, inspect_recording) and confirm parameter names "
        "and units via get_analysis_schema.\n"
        "3. Construct a BatchAnalysisEngine-compatible pipeline task list where any optional "
        "registered preprocessing steps (e.g. {'analysis': 'lowpass_filter', 'scope': 'all_trials', "
        "'params': {...}}) precede the measurement task dicts ({'analysis': ..., 'scope': ..., "
        "'params': ..., 'secondary_channel': ...}), and optionally persist parameter presets with "
        "save_parameter_template.\n"
        "4. Execute run_batch_pipeline with output_csv_path set so both the CSV and companion "
        "*_provenance.json sidecar are written within hardware RAM limits.\n"
        "5. Generate a reproducible publication Methods section with generate_methods_text."
    )


def build_author_plugin_prompt(measurement: str = "") -> str:
    """Build a guided workflow prompt for authoring and validating a custom analysis plugin draft."""
    topic = measurement or "custom electrophysiology measurement"
    return (
        f"Author and validate a custom Synaptipy analysis plugin draft for: '{topic}'.\n"
        "1. Call get_plugin_context first to inspect the @AnalysisRegistry.register contract, supported "
        "units, protocol requirements, and matching reference template.\n"
        "2. Confirm input channel units, sweep-relative time windows, and any stimulus/secondary channel "
        "requirements before finalizing parameter defaults.\n"
        "3. Write a pure NumPy/SciPy measurement function and registry wrapper (no Qt or GUI imports) "
        "plus independent synthetic test cases with analytical expected values.\n"
        "4. Call save_plugin_draft and validate_plugin_draft, inspect expected vs actual metrics "
        "(and list_plugin_drafts), and iterate with a new draft revision if any check fails.\n"
        "5. Direct the researcher to Help > Review Plugin Drafts in Synaptipy to approve installation, "
        "then call reload_approved_plugins."
    )


def _register_status_and_format_resources(
    server: Any,
    callbacks: dict[str, Callable[[], dict[str, Any]]],
) -> None:
    """Register synaptipy://status and synaptipy://formats resources."""

    @server.resource(
        "synaptipy://status",
        name="system_status",
        description="Current Synaptipy version, low-end hardware limits, RAM budget, and cache status.",
        mime_type="application/json",
    )
    def resource_status() -> str:
        """Return serialized JSON system status, hardware limits, and cache budgets."""
        return _dump_json(callbacks["status"]())

    @server.resource(
        "synaptipy://formats",
        name="supported_formats",
        description="Validated and experimental electrophysiology file formats supported by Synaptipy.",
        mime_type="application/json",
    )
    def resource_formats() -> str:
        """Return serialized JSON supported file extensions, validation tiers, and Neo readers."""
        return _dump_json(callbacks["formats"]())


def _register_registry_resources(
    server: Any,
    callbacks: dict[str, Callable[[], dict[str, Any]]],
) -> None:
    """Register synaptipy://registry/analyses and synaptipy://registry/preprocessors resources."""

    @server.resource(
        "synaptipy://registry/analyses",
        name="registered_analyses",
        description="All executable core and approved plugin analyses registered in AnalysisRegistry.",
        mime_type="application/json",
    )
    def resource_analyses() -> str:
        """Return serialized JSON list of registered core and approved plugin analyses."""
        return _dump_json(callbacks["analyses"]())

    @server.resource(
        "synaptipy://registry/preprocessors",
        name="registered_preprocessors",
        description="Available signal conditioning slots, baseline methods, and filter preprocessors.",
        mime_type="application/json",
    )
    def resource_preprocessors() -> str:
        """Return serialized JSON list of preprocessing pipeline slots and registered processors."""
        return _dump_json(callbacks["preprocessors"]())


def _register_state_resources(
    server: Any,
    callbacks: dict[str, Callable[[], dict[str, Any]]],
) -> None:
    """Register synaptipy://recordings and synaptipy://templates resources."""

    @server.resource(
        "synaptipy://recordings",
        name="open_recordings",
        description="Currently open recordings cached in the HeadlessWorkspace LRU session.",
        mime_type="application/json",
    )
    def resource_recordings() -> str:
        """Return serialized JSON list of recordings currently open in the workspace cache."""
        return _dump_json(callbacks["recordings"]())

    @server.resource(
        "synaptipy://templates",
        name="parameter_templates",
        description="Built-in and saved user analysis parameter templates.",
        mime_type="application/json",
    )
    def resource_templates() -> str:
        """Return serialized JSON list of built-in and saved user parameter templates."""
        return _dump_json(callbacks["templates"]())


def register_resources(
    server: Any,
    callbacks: dict[str, Callable[[], dict[str, Any]]],
) -> None:
    """Register all six Synaptipy MCP resources on *server*."""
    _register_status_and_format_resources(server, callbacks)
    _register_registry_resources(server, callbacks)
    _register_state_resources(server, callbacks)


def register_prompts(server: Any) -> None:
    """Register all four guided scientific MCP prompts on *server*."""

    @server.prompt(
        name="characterize_passive_and_excitability",
        description="Guided workflow for passive membrane properties, I-V curves, and action potential firing.",
    )
    def characterize_passive_and_excitability(
        file_path: str = "",
        voltage_channel: str = "",
        command_channel: str = "",
    ) -> str:
        """Return a guided workflow prompt for passive membrane and intrinsic firing analysis."""
        return build_passive_excitability_prompt(file_path, voltage_channel, command_channel)

    @server.prompt(
        name="audit_synaptic_events",
        description="Guided workflow for miniature/spontaneous synaptic event detection and paginated QC audit.",
    )
    def audit_synaptic_events(
        file_path: str = "",
        channel_id: str = "",
        polarity: str = "negative",
    ) -> str:
        """Return a guided workflow prompt for detecting and paginating synaptic events."""
        return build_synaptic_events_prompt(file_path, channel_id, polarity)

    @server.prompt(
        name="batch_cohort_analysis",
        description="Guided workflow for hardware-safe batch cohort pipelines with provenance sidecars.",
    )
    def batch_cohort_analysis(
        directory_or_files: str = "",
        analysis_name: str = "",
        output_csv_path: str = "",
    ) -> str:
        """Return a guided workflow prompt for reproducible multi-file cohort batch execution."""
        return build_batch_cohort_prompt(directory_or_files, analysis_name, output_csv_path)

    @server.prompt(
        name="author_custom_plugin",
        description="Guided workflow for writing, testing, and validating a custom Synaptipy analysis plugin draft.",
    )
    def author_custom_plugin(measurement: str = "") -> str:
        """Return a guided workflow prompt for authoring and validating a custom plugin draft."""
        return build_author_plugin_prompt(measurement)
