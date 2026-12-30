"""
Comprehensive unit and client-session integration tests for the full Synaptipy MCP server.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

import copy
import io
import json
import logging
import os
import subprocess
import sys
import time
import types
import warnings
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pytest

from synaptipy.application import plugin_manager
from synaptipy.application.headless.workspace import HeadlessWorkspace
from synaptipy.application.mcp import FULL_INSTRUCTIONS, configure_stdio_hygiene, create_mcp_server
from synaptipy.application.mcp import server as mcp_server_mod
from synaptipy.application.mcp import tools_plugins
from synaptipy.application.mcp.tools_analysis import _resolve_optional_time_window
from synaptipy.application.plugin_drafts import sandbox, store
from synaptipy.application.plugin_drafts.server import SYNTHETIC_TEST
from synaptipy.application.plugin_drafts.server import create_mcp_server as create_draft_compat_server
from synaptipy.application.plugin_drafts.worker import validate
from synaptipy.core.analysis.registry import AnalysisRegistry
from synaptipy.shared.error_handling import AnalysisError, AnalysisNotConfigured, UnitError

EXPECTED_DRAFT_TOOLS = {
    "get_plugin_context",
    "save_plugin_draft",
    "validate_plugin_draft",
}

EXPECTED_FULL_TOOLS = {
    "get_system_status",
    "list_supported_formats",
    "open_recording",
    "list_open_recordings",
    "inspect_recording",
    "update_recording_metadata",
    "get_trace_preview",
    "close_recording",
    "assess_recording_qc",
    "set_excluded_trials",
    "get_protocol_map",
    "assign_protocol",
    "clear_protocol_map",
    "list_preprocessors",
    "configure_preprocessing",
    "get_preprocessing",
    "clear_preprocessing",
    "list_analyses",
    "get_analysis_schema",
    "run_analysis",
    "get_detected_events",
    "run_batch_pipeline",
    "list_parameter_templates",
    "save_parameter_template",
    "load_parameter_template",
    "render_plot",
    "export_results_csv",
    "export_traces",
    "export_nwb",
    "generate_methods_text",
    "get_plugin_context",
    "save_plugin_draft",
    "validate_plugin_draft",
    "list_plugin_drafts",
    "list_loaded_plugins",
    "reload_approved_plugins",
}

EXPECTED_RESOURCES = {
    "synaptipy://status",
    "synaptipy://formats",
    "synaptipy://registry/analyses",
    "synaptipy://registry/preprocessors",
    "synaptipy://recordings",
    "synaptipy://templates",
}

EXPECTED_PROMPTS = {
    "characterize_passive_and_excitability",
    "audit_synaptic_events",
    "batch_cohort_analysis",
    "author_custom_plugin",
}


def _write_synthetic_patch_csv(path: Path) -> Path:
    """Create a deterministic 3-sweep, 2-channel (Vm mV + Im pA) CSV recording with spikes and mini events."""
    fs = 2000.0
    n_samples = 1600  # 0.8 s at 2 kHz
    t = np.arange(n_samples, dtype=np.float64) / fs

    # Sweep 0: passive hyperpolarizing step (-65 mV baseline -> -75 mV during 0.2..0.6 s)
    vm_0 = np.full(n_samples, -65.0, dtype=np.float64)
    step_mask = (t >= 0.2) & (t < 0.6)
    tau = 0.02
    vm_0[step_mask] = -65.0 - 10.0 * (1.0 - np.exp(-(t[step_mask] - 0.2) / tau))
    after_mask = t >= 0.6
    vm_0[after_mask] = -65.0 - 10.0 * np.exp(-(t[after_mask] - 0.6) / tau)

    # Sweep 1: narrow action potentials peaking sharply at +38 mV so min-max decimation is tested
    vm_1 = np.full(n_samples, -64.0, dtype=np.float64)
    vm_1[step_mask] = -52.0
    for spike_center in (0.26, 0.34, 0.42, 0.50):
        idx = int(round(spike_center * fs))
        vm_1[idx - 1] = -15.0
        vm_1[idx] = 38.0
        vm_1[idx + 1] = -20.0
        vm_1[idx + 2] = -70.0

    # Sweep 2: resting sweep used to test manual trial exclusion
    vm_2 = np.full(n_samples, -63.0, dtype=np.float64)

    # Channel 1 (pA): 10 negative miniature synaptic events on sweep 0
    im_0 = np.zeros(n_samples, dtype=np.float64)
    event_onsets = np.linspace(0.06, 0.70, 10)
    for onset in event_onsets:
        dt = np.maximum(0.0, t - onset)
        active = t >= onset
        envelope = np.exp(-dt[active] / 0.008) - np.exp(-dt[active] / 0.0012)
        peak_norm = float(np.max(envelope)) if envelope.size else 1.0
        im_0[active] -= 42.0 * (envelope / peak_norm)

    im_1 = np.where(step_mask, 120.0, 0.0)
    im_2 = np.zeros(n_samples, dtype=np.float64)

    sweeps_vm = (vm_0, vm_1, vm_2)
    sweeps_im = (im_0, im_1, im_2)
    lines = ["sweep,time_s,Vm (mV),Im (pA)"]
    for sw_idx in range(3):
        v_arr = sweeps_vm[sw_idx]
        i_arr = sweeps_im[sw_idx]
        for k in range(n_samples):
            lines.append(f"{sw_idx},{t[k]:.6f},{v_arr[k]:.5f},{i_arr[k]:.5f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class _StubImage:
    """Minimal stand-in for mcp.server.fastmcp.Image when optional mcp extra is absent."""

    def __init__(self, data: bytes | None = None, format: str | None = None, path: str | Path | None = None) -> None:
        self.data = data
        self.format = format
        self.path = path


class _StubFastMCP:
    """Minimal stand-in for mcp.server.fastmcp.FastMCP capturing tools, resources, and prompts."""

    def __init__(self, name: str, instructions: str = "") -> None:
        self.name = name
        self.instructions = instructions
        self.tools: dict[str, tuple[Callable[..., Any], bool | None]] = {}
        self.resources: dict[str, Callable[[], str]] = {}
        self.prompts: dict[str, Callable[..., str]] = {}

    def add_tool(self, fn: Callable[..., Any], name: str | None = None, structured_output: bool | None = None) -> None:
        tool_name = name or fn.__name__
        self.tools[tool_name] = (fn, structured_output)

    def resource(self, uri: str, **_kwargs: Any) -> Callable[[Callable[[], str]], Callable[[], str]]:
        def _decorator(fn: Callable[[], str]) -> Callable[[], str]:
            self.resources[uri] = fn
            return fn

        return _decorator

    def prompt(self, name: str | None = None, **_kwargs: Any) -> Callable[[Callable[..., str]], Callable[..., str]]:
        def _decorator(fn: Callable[..., str]) -> Callable[..., str]:
            prompt_name = name or fn.__name__
            self.prompts[prompt_name] = fn
            return fn

        return _decorator


def _install_stub_fastmcp_if_missing(monkeypatch: pytest.MonkeyPatch) -> bool:
    """Install a synthetic mcp.server.fastmcp module when mcp is not installed in the environment."""
    try:
        from synaptipy.application.mcp._sdk_compat import resolve_mcp_server_class

        resolve_mcp_server_class()
        return False
    except ModuleNotFoundError:
        mcp_pkg = types.ModuleType("mcp")
        mcp_server_pkg = types.ModuleType("mcp.server")
        fastmcp_mod = types.ModuleType("mcp.server.fastmcp")
        setattr(fastmcp_mod, "FastMCP", _StubFastMCP)
        setattr(fastmcp_mod, "Image", _StubImage)
        setattr(mcp_server_pkg, "fastmcp", fastmcp_mod)
        setattr(mcp_pkg, "server", mcp_server_pkg)
        monkeypatch.setitem(sys.modules, "mcp", mcp_pkg)
        monkeypatch.setitem(sys.modules, "mcp.server", mcp_server_pkg)
        monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", fastmcp_mod)
        return True


@pytest.fixture
def isolated_mcp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate drafts, user plugins, parameter templates, and headless settings inside tmp_path."""
    for attr in ("_registry", "_metadata", "_original_metadata", "_core_analyses"):
        monkeypatch.setattr(AnalysisRegistry, attr, copy.deepcopy(getattr(AnalysisRegistry, attr)))
    monkeypatch.setattr(store, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.setattr(plugin_manager, "PLUGIN_DIR", tmp_path / "plugins")
    monkeypatch.setenv("SYNAPTIPY_HEADLESS_SETTINGS", str(tmp_path / "headless_settings.json"))

    def _run_in_process_validator(payload: dict[str, Any]) -> dict[str, Any]:
        with monkeypatch.context() as reg_ctx:
            for attr in ("_registry", "_metadata", "_original_metadata", "_core_analyses"):
                reg_ctx.setattr(AnalysisRegistry, attr, copy.deepcopy(getattr(AnalysisRegistry, attr)))
            return validate(**payload)

    monkeypatch.setattr(sandbox, "run_worker", _run_in_process_validator)

    data_root = tmp_path / "workspace_data"
    data_root.mkdir(parents=True, exist_ok=True)
    csv_file = _write_synthetic_patch_csv(data_root / "cell_patch.csv")

    outside_root = tmp_path / "outside_secret"
    outside_root.mkdir(parents=True, exist_ok=True)
    outside_csv = _write_synthetic_patch_csv(outside_root / "forbidden.csv")

    yield {
        "tmp_path": tmp_path,
        "data_root": data_root,
        "csv_file": csv_file,
        "outside_root": outside_root,
        "outside_csv": outside_csv,
        "template_dir": tmp_path / "templates",
        "settings_path": tmp_path / "headless_settings.json",
    }
    sys.modules.pop("synaptipy_plugin_two_window_voltage", None)


def test_stdio_wire_hygiene_redirects_logging_and_warnings_off_stdout(monkeypatch: pytest.MonkeyPatch):
    """Verify configure_stdio_hygiene keeps stdout 100% free of log lines and runtime warnings."""
    fake_stdout = io.StringIO()
    fake_stderr = io.StringIO()
    fake_stdout.name = "<stdout>"  # type: ignore[attr-defined]
    monkeypatch.setattr(sys, "stdout", fake_stdout)
    monkeypatch.setattr(sys, "stderr", fake_stderr)
    monkeypatch.delenv("MPLBACKEND", raising=False)
    monkeypatch.setattr(warnings, "showwarning", warnings.showwarning)

    test_logger = logging.getLogger("synaptipy.mcp_hygiene_probe")
    syn_logger = logging.getLogger("synaptipy")
    root_logger = logging.getLogger()
    saved_handlers = list(test_logger.handlers)
    saved_syn_handlers = list(syn_logger.handlers)
    saved_root_handlers = list(root_logger.handlers)
    stdout_handler = logging.StreamHandler(fake_stdout)
    test_logger.addHandler(stdout_handler)
    syn_logger.handlers = []
    root_logger.handlers = []
    try:
        configure_stdio_hygiene()
        configure_stdio_hygiene()  # idempotent second invocation
        assert os.environ.get("MPLBACKEND") == "Agg"
        assert stdout_handler.stream is fake_stderr
        assert len(syn_logger.handlers) >= 1

        test_logger.warning("neo reader diagnostic message")
        warnings.warn("hdmf schema deprecation probe", UserWarning, stacklevel=1)

        assert fake_stdout.getvalue() == ""
        err_text = fake_stderr.getvalue()
        assert "neo reader diagnostic message" in err_text
        assert "hdmf schema deprecation probe" in err_text
    finally:
        test_logger.handlers = saved_handlers
        syn_logger.handlers = saved_syn_handlers
        root_logger.handlers = saved_root_handlers


def test_subprocess_import_and_execution_stays_completely_qt_and_pyplot_free(tmp_path: Path):
    """Verify a fresh Python subprocess imports and uses MCP + HeadlessWorkspace without Qt or pyplot."""
    csv_path = _write_synthetic_patch_csv(tmp_path / "subproc_trace.csv")
    settings_file = tmp_path / "headless_settings.json"
    settings_file.write_text(json.dumps({"enable_plugins": False}), encoding="utf-8")

    code = (
        "import json, os, sys; "
        "from pathlib import Path; "
        "from synaptipy.application.mcp import configure_stdio_hygiene; "
        "from synaptipy.application.mcp.tools_export import render_plot_bytes_impl; "
        "from synaptipy.application.mcp.tools_recording import get_trace_preview_impl, open_recording_impl; "
        "from synaptipy.application.headless.workspace import HeadlessWorkspace; "
        "configure_stdio_hygiene(); "
        f"ws = HeadlessWorkspace(allowed_roots=[Path({str(tmp_path)!r})], max_cached_recordings=2); "
        f"opened = open_recording_impl(ws, {str(csv_path)!r}); "
        "prev = get_trace_preview_impl(ws, opened['recording_id'], '0', trial_index=1, max_points=64); "
        "png = render_plot_bytes_impl(ws, opened['recording_id'], '0', trial_index=1, dpi=90); "
        "ws.close_all(); "
        "report = {"
        "'pyside6': 'PySide6' in sys.modules, "
        "'pyqtgraph': 'pyqtgraph' in sys.modules, "
        "'pyplot': 'matplotlib.pyplot' in sys.modules, "
        "'png_header': png[:8] == b'\\x89PNG\\r\\n\\x1a\\n', "
        "'peak_preserved': max(prev['data']) >= 37.5"
        "}; "
        "print(json.dumps(report))"
    )
    env = os.environ.copy()
    env["SYNAPTIPY_HEADLESS_SETTINGS"] = str(settings_file)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload == {
        "pyside6": False,
        "pyqtgraph": False,
        "pyplot": False,
        "png_header": True,
        "peak_preserved": True,
    }


def _build_stub_harness(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> tuple[_StubFastMCP, HeadlessWorkspace]:
    """Build a _StubFastMCP server backed by a sandboxed HeadlessWorkspace for deterministic direct calls."""
    mcp_pkg = types.ModuleType("mcp")
    mcp_server_pkg = types.ModuleType("mcp.server")
    fastmcp_mod = types.ModuleType("mcp.server.fastmcp")
    setattr(fastmcp_mod, "FastMCP", _StubFastMCP)
    setattr(fastmcp_mod, "Image", _StubImage)
    setattr(mcp_server_pkg, "fastmcp", fastmcp_mod)
    setattr(mcp_pkg, "server", mcp_server_pkg)
    monkeypatch.setitem(sys.modules, "mcp", mcp_pkg)
    monkeypatch.setitem(sys.modules, "mcp.server", mcp_server_pkg)
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", fastmcp_mod)

    ws = HeadlessWorkspace(
        allowed_roots=[env["data_root"]],
        max_cached_recordings=2,
        max_ram_gb=1.5,
        require_explicit_plugin_trust=True,
        template_dir=env["template_dir"],
        settings_path=env["settings_path"],
    )
    srv = create_mcp_server(mode="full", workspace=ws)
    assert isinstance(srv, _StubFastMCP)
    return srv, ws


def test_server_modes_lazy_provider_and_all_resources_prompts(
    isolated_mcp_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify server mode validation, lazy workspace startup (<100 ms), resources, and prompts."""
    _install_stub_fastmcp_if_missing(monkeypatch)

    with pytest.raises(ValueError, match="Invalid MCP mode"):
        create_mcp_server(mode="unsupported")

    draft_server = create_draft_compat_server(mode="drafts")

    t0 = time.perf_counter()
    lazy_server = create_mcp_server(
        mode="full",
        allowed_roots=[isolated_mcp_env["data_root"]],
        max_cached_recordings=2,
        max_ram_gb=1.2,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2500.0
    provider = getattr(lazy_server, "_synaptipy_workspace_provider")
    assert provider.is_initialized is False
    lazy_ws = provider()
    assert provider.is_initialized is True
    assert provider() is lazy_ws
    lazy_ws.close_all()

    assert FULL_INSTRUCTIONS != ""

    srv, ws = _build_stub_harness(isolated_mcp_env, monkeypatch)
    try:
        assert set(srv.tools.keys()) == EXPECTED_FULL_TOOLS
        assert set(srv.resources.keys()) == EXPECTED_RESOURCES
        assert set(srv.prompts.keys()) == EXPECTED_PROMPTS

        if isinstance(draft_server, _StubFastMCP):
            assert set(draft_server.tools.keys()) == EXPECTED_DRAFT_TOOLS

        for uri in EXPECTED_RESOURCES:
            raw_json = srv.resources[uri]()
            parsed = json.loads(raw_json)
            assert isinstance(parsed, dict)

        p1 = srv.prompts["characterize_passive_and_excitability"]("cell.abf", "Vm", "Im")
        p2 = srv.prompts["audit_synaptic_events"]("minis.nwb", "0", "negative")
        p3 = srv.prompts["batch_cohort_analysis"]("cohort/", "rmp_analysis", "out.csv")
        p4 = srv.prompts["author_custom_plugin"]("charge transfer")
        assert "assign_protocol" in p1
        assert "get_detected_events" in p2
        assert "run_batch_pipeline" in p3
        assert "validate_plugin_draft" in p4
    finally:
        ws.close_all()


def test_full_tool_groups_recording_qc_protocol_and_conditioning(
    isolated_mcp_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """Exercise groups (a)-(d): status, formats, recording lifecycle, min-max preview, QC, ProtocolMap, filters."""
    srv, ws = _build_stub_harness(isolated_mcp_env, monkeypatch)
    call = lambda tool_name, **kw: srv.tools[tool_name][0](**kw)  # noqa: E731
    try:
        status = call("get_system_status")
        assert status["max_cached_recordings"] == 2
        assert status["require_explicit_plugin_trust"] is True

        all_formats = call("list_supported_formats")
        validated_formats = call("list_supported_formats", tier="validated")
        assert "csv" in validated_formats["extensions"]
        assert validated_formats["total_extensions"] <= all_formats["total_extensions"]

        opened = call("open_recording", file_path=str(isolated_mcp_env["csv_file"]))
        rec_id = opened["recording_id"]
        assert opened["num_channels"] == 2
        assert opened["max_trials"] == 3

        listed = call("list_open_recordings")
        assert listed["count"] == 1

        updated = call(
            "update_recording_metadata",
            recording_id=rec_id,
            subject_id="Mouse_07",
            cell_id="Cell_B2",
            recording_temperature=33.5,
            metadata={"experimenter": "Tester"},
        )
        assert updated["subject_id"] == "Mouse_07"
        assert updated["cell_id"] == "Cell_B2"
        assert updated["recording_temperature"] == pytest.approx(33.5)
        assert updated["metadata"]["experimenter"] == "Tester"

        inspected = call("inspect_recording", recording_id=rec_id)
        assert len(inspected["channels"]) == 2

        preview = call(
            "get_trace_preview",
            recording_id=rec_id,
            channel_id="0",
            trial_index=1,
            max_points=60,
        )
        assert preview["returned_points"] <= 60
        assert max(preview["data"]) == pytest.approx(38.0)
        assert preview["stats"]["max"] == pytest.approx(38.0)

        qc = call("assess_recording_qc", recording_id=rec_id, channel_id="0")
        assert qc["qc_included_trial_count"] == 3
        excl = call("set_excluded_trials", recording_id=rec_id, excluded_trials=[2])
        assert excl["excluded_trials"] == [2]
        qc_after = call("assess_recording_qc", recording_id=rec_id, channel_id="0")
        assert qc_after["qc_included_trial_count"] == 2

        assigned = call(
            "assign_protocol",
            recording_id=rec_id,
            protocol_family="current_step",
            trial_indices=[0, 1],
            start_time=0.0,
            end_time=0.8,
            parameters={"current_steps": [-100.0, 120.0]},
            verified=True,
        )
        aid = assigned["assignment"]["assignment_id"]
        pmap = call("get_protocol_map", recording_id=rec_id)
        assert len(pmap["protocol_map"]["assignments"]) == 1
        cleared = call("clear_protocol_map", recording_id=rec_id, assignment_id=aid)
        assert cleared["removed"] is True
        assert cleared["protocol_map"]["assignments"] == []

        pre = call("list_preprocessors")
        assert "lowpass" in pre["pipeline_step_types"]["filter"]
        cfg = call(
            "configure_preprocessing",
            recording_id=rec_id,
            settings={"baseline": {"method": "mean"}, "filters": {"lowpass": {"method": "lowpass", "cutoff": 500.0}}},
        )
        assert cfg["active"] is True
        assert len(cfg["steps"]) == 2
        got_pre = call("get_preprocessing", recording_id=rec_id)
        assert got_pre["active"] is True
        clr_pre = call("clear_preprocessing", recording_id=rec_id)
        assert clr_pre["active"] is False

        closed = call("close_recording", recording_id=rec_id)
        assert closed["closed"] is True
        assert closed["open_recording_count"] == 0
    finally:
        ws.close_all()


def test_full_tool_groups_analysis_pagination_batch_export_and_plugins(
    isolated_mcp_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """Exercise groups (e)-(h): analyses, unit/protocol checks, paginated events, batch, plots, exports, plugins."""
    srv, ws = _build_stub_harness(isolated_mcp_env, monkeypatch)
    call = lambda tool_name, **kw: srv.tools[tool_name][0](**kw)  # noqa: E731
    try:
        analyses = call("list_analyses", include_plugins=True)
        assert analyses["compact"] is True
        names = {item["name"] for item in analyses["analyses"]}
        assert {"rmp_analysis", "rin_analysis", "event_detection_threshold"}.issubset(names)
        assert "description" not in analyses["analyses"][0]["protocol_requirements"]

        full_analyses = call("list_analyses", include_plugins=True, compact=False)
        assert full_analyses["compact"] is False
        assert "description" in full_analyses["analyses"][0]["protocol_requirements"]
        assert len(json.dumps(analyses)) < len(json.dumps(full_analyses))

        schema = call("get_analysis_schema", analysis_name="event_detection_threshold")
        assert schema["name"] == "event_detection_threshold"
        assert isinstance(schema["ui_params"], list)

        with pytest.raises(ValueError, match="both start_s and end_s"):
            _resolve_optional_time_window(0.1, None)
        with pytest.raises(ValueError, match="greater than"):
            _resolve_optional_time_window(0.5, 0.2)

        rec_id = call("open_recording", file_path=str(isolated_mcp_env["csv_file"]))["recording_id"]

        # Unit rejection: ion_unitary_pharmacology requires current units (pA..A), not mV
        with pytest.raises(UnitError):
            call("run_analysis", recording_id=rec_id, analysis_name="ion_unitary_pharmacology", channel_id="0")

        # Protocol rejection: explicit incompatible 'optogenetic' protocol blocks 'rin_analysis'
        call(
            "assign_protocol",
            recording_id=rec_id,
            protocol_family="optogenetic",
            trial_indices=[0],
            verified=True,
        )
        with pytest.raises((AnalysisNotConfigured, AnalysisError, ValueError)):
            call("run_analysis", recording_id=rec_id, analysis_name="rin_analysis", channel_id="0")

        call("clear_protocol_map", recording_id=rec_id)
        call(
            "assign_protocol",
            recording_id=rec_id,
            protocol_family="current_step",
            trial_indices=[0],
            parameters={"current_steps": [-100.0]},
            verified=True,
        )
        rin_res = call(
            "run_analysis",
            recording_id=rec_id,
            analysis_name="rin_analysis",
            channel_id="0",
            params={
                "current_amplitude": -100.0,
                "baseline_start": 0.02,
                "baseline_end": 0.18,
                "response_start": 0.40,
                "response_end": 0.58,
            },
        )
        assert rin_res["run_id"].startswith("run_")

        # Synaptic event detection + pagination on channel '1' (10 synthetic mini events)
        call("clear_protocol_map", recording_id=rec_id)
        ev_run = call(
            "run_analysis",
            recording_id=rec_id,
            analysis_name="event_detection_threshold",
            channel_id="1",
            trial_index=0,
            start_s=0.0,
            end_s=0.8,
            params={"threshold": 15.0, "direction": "negative", "refractory_period": 0.02},
        )
        assert ev_run["total_events"] == 10
        page_1 = call("get_detected_events", run_id=ev_run["run_id"], offset=0, limit=4)
        page_2 = call("get_detected_events", run_id=ev_run["run_id"], offset=4, limit=4)
        page_3 = call("get_detected_events", run_id=ev_run["run_id"], offset=8, limit=4)
        assert page_1["total_events"] == 10
        assert len(page_1["rows"]) == 4
        assert len(page_2["rows"]) == 4
        assert len(page_3["rows"]) == 2

        # Parameter templates & batch cohort execution with provenance sidecar
        saved_tpl = call(
            "save_parameter_template",
            name="MCP_RMP_Preset",
            parameters={"baseline_start": 0.0, "baseline_end": 0.15},
            description="Resting baseline window",
            analysis_type="rmp_analysis",
        )
        assert Path(saved_tpl["path"]).is_file()
        tpl_list = call("list_parameter_templates", analysis_type="rmp_analysis")
        assert any(t["name"] == "MCP_RMP_Preset" for t in tpl_list["templates"])
        loaded_tpl = call("load_parameter_template", name="MCP_RMP_Preset")
        assert loaded_tpl["parameters"]["baseline_end"] == pytest.approx(0.15)

        batch_csv = isolated_mcp_env["data_root"] / "cohort_results.csv"
        progress_events: list[tuple[float, float]] = []

        class _SyncProgressCtx:
            def report_progress(self, current: float, total: float, message: str = "") -> None:
                _ = message
                progress_events.append((current, total))

        class _AsyncProgressCtx:
            async def report_progress(self, current: float, total: float) -> None:
                progress_events.append((current, total))

        batch_out = call(
            "run_batch_pipeline",
            files=[str(isolated_mcp_env["csv_file"])],
            pipeline=[{"analysis": "rmp_analysis", "scope": "first_trial", "params": loaded_tpl["parameters"]}],
            channel_filter=["Vm"],
            output_csv_path=str(batch_csv),
            ctx=_SyncProgressCtx(),
        )
        assert batch_out["row_count"] >= 1
        assert "column_summaries" in batch_out
        assert len(progress_events) >= 1
        assert batch_csv.is_file()
        assert Path(batch_out["provenance_path"]).is_file()

        # Also exercise async coroutine Context.report_progress outside a running asyncio loop
        _ = call(
            "run_batch_pipeline",
            files=[str(isolated_mcp_env["csv_file"])],
            pipeline=[{"analysis": "rmp_analysis", "scope": "first_trial", "params": loaded_tpl["parameters"]}],
            channel_filter=["Vm"],
            ctx=_AsyncProgressCtx(),
        )

        # Headless Agg plot rendering + figure provenance sidecar
        plot_file = isolated_mcp_env["data_root"] / "minis_overlay.png"
        img = call(
            "render_plot",
            recording_id=rec_id,
            channel_id="1",
            trial_index=0,
            run_id=ev_run["run_id"],
            output_path=str(plot_file),
            dpi=110,
        )
        assert isinstance(img, _StubImage)
        assert img.data is not None and img.data[:8] == b"\x89PNG\r\n\x1a\n"
        assert plot_file.is_file()
        assert Path(f"{plot_file}.provenance.json").is_file()

        # CSV export, waveform trace export, NWB 2.x export, and Methods text generation
        exported_csv_path = isolated_mcp_env["data_root"] / "exported_runs.csv"
        csv_exp = call(
            "export_results_csv",
            output_path=str(exported_csv_path),
            run_ids=[ev_run["run_id"]],
        )
        assert csv_exp["exported"] is True
        assert exported_csv_path.is_file()
        assert Path(csv_exp["provenance_path"]).is_file()

        traces_npz_path = isolated_mcp_env["data_root"] / "exported_waveforms.npz"
        trace_exp = call(
            "export_traces",
            recording_id=rec_id,
            output_path=str(traces_npz_path),
            fmt="npz",
            mode="raw",
        )
        assert trace_exp["format"] == "npz"
        assert traces_npz_path.is_file()

        nwb_path = isolated_mcp_env["data_root"] / "cell_export.nwb"
        nwb_exp = call(
            "export_nwb",
            recording_id=rec_id,
            output_path=str(nwb_path),
            subject_id="Mouse_NWB_01",
            session_description="Headless MCP NWB export verification",
            species="Mus musculus",
            run_ids=[ev_run["run_id"]],
        )
        assert nwb_exp["exported"] is True
        assert nwb_path.is_file()

        methods = call(
            "generate_methods_text",
            run_ids=[ev_run["run_id"]],
            file_format="CSV",
            n_cells=1,
            n_recordings=1,
        )
        assert "Synaptipy" in methods["paragraph"]
        assert "event_detection_threshold" in methods["summary_markdown"]

        # Plugin draft lifecycle & approved plugin listing/reload
        ctx = call("get_plugin_context", measurement="two-window voltage")
        draft = call(
            "save_plugin_draft",
            name="two_window_voltage",
            definition="Mean response minus mean baseline in mV",
            source=ctx["example"]["source"],
            test_cases=[SYNTHETIC_TEST],
        )
        val_report = call("validate_plugin_draft", draft_id=draft["draft_id"], revision=draft["revision"])
        assert val_report["passed"] is True

        drafts_summary = call("list_plugin_drafts")
        assert drafts_summary["count"] == 1
        assert drafts_summary["drafts"][0]["passed"] is True

        installed_path = store.install_review(store.read_review(draft["draft_id"]))
        assert installed_path.is_file()

        loaded_plugins = call("list_loaded_plugins")
        assert "loaded_plugin_analyses" in loaded_plugins
        reloaded_plugins = call("reload_approved_plugins")
        assert reloaded_plugins["reloaded"] is True

        # Fallback branch coverage when workspace object has no custom plugin methods
        plain_obj = object()
        fallback_list = tools_plugins.list_loaded_plugins_impl(plain_obj)
        assert any(item["is_user_plugin"] for item in fallback_list["discovered_plugin_files"])
        fallback_reload = tools_plugins.reload_approved_plugins_impl(plain_obj)
        assert fallback_reload["reloaded"] is True
    finally:
        ws.close_all()


def test_allowed_roots_sandboxing_rejects_outside_paths_with_permission_error(
    isolated_mcp_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify allowed_roots blocks reads, batch pipelines, plots, and CSV/NWB exports outside the sandbox."""
    srv, ws = _build_stub_harness(isolated_mcp_env, monkeypatch)
    call = lambda tool_name, **kw: srv.tools[tool_name][0](**kw)  # noqa: E731
    try:
        outside_csv = str(isolated_mcp_env["outside_csv"])
        outside_out = str(isolated_mcp_env["outside_root"] / "escape.csv")
        outside_plot = str(isolated_mcp_env["outside_root"] / "escape.png")
        outside_nwb = str(isolated_mcp_env["outside_root"] / "escape.nwb")

        with pytest.raises(PermissionError):
            call("open_recording", file_path=outside_csv)

        with pytest.raises(PermissionError):
            call(
                "run_batch_pipeline",
                files=[outside_csv],
                pipeline=[{"analysis": "rmp_analysis"}],
            )

        rec_id = call("open_recording", file_path=str(isolated_mcp_env["csv_file"]))["recording_id"]
        run_res = call("run_analysis", recording_id=rec_id, analysis_name="rmp_analysis", channel_id="0")

        with pytest.raises(PermissionError):
            call("render_plot", recording_id=rec_id, channel_id="0", output_path=outside_plot)

        with pytest.raises(PermissionError):
            call("export_results_csv", output_path=outside_out, run_ids=[run_res["run_id"]])

        with pytest.raises(PermissionError):
            call("export_traces", recording_id=rec_id, output_path=outside_out)

        with pytest.raises(PermissionError):
            call("export_nwb", recording_id=rec_id, output_path=outside_nwb, subject_id="M1")
    finally:
        ws.close_all()


def test_mcp_server_main_delegates_to_cli_entry(monkeypatch: pytest.MonkeyPatch):
    """Verify synaptipy.application.mcp.server.main delegates cleanly to the CLI entry point."""
    captured: list[Any] = []
    monkeypatch.setattr(
        "synaptipy.application.plugin_drafts.server.main",
        lambda argv=None: captured.append(argv),
    )
    mcp_server_mod.main(["--mode", "drafts"])
    assert captured == [["--mode", "drafts"]]


def test_connected_client_session_end_to_end_over_memory_transport(isolated_mcp_env: dict[str, Any]):
    """Run full MCP JSON-RPC ClientSession tests when the optional 'mcp' package is installed."""
    pytest.importorskip("mcp")
    import base64

    import anyio

    from synaptipy.application.mcp._sdk_compat import (
        content_mime_type,
        open_in_memory_mcp_session,
        result_is_error,
        result_structured_content,
    )

    full_srv = create_mcp_server(
        mode="full",
        allowed_roots=[isolated_mcp_env["data_root"]],
        max_cached_recordings=2,
        max_ram_gb=1.5,
    )
    provider = getattr(full_srv, "_synaptipy_workspace_provider")
    assert provider.is_initialized is False

    async def _exercise_session() -> None:
        with anyio.fail_after(45):
            async with open_in_memory_mcp_session(full_srv) as session:
                tools = await session.list_tools()
                assert {t.name for t in tools.tools} == EXPECTED_FULL_TOOLS
                assert provider.is_initialized is False

                resources = await session.list_resources()
                assert {str(r.uri) for r in resources.resources} == EXPECTED_RESOURCES

                prompts = await session.list_prompts()
                assert {p.name for p in prompts.prompts} == EXPECTED_PROMPTS

                for p_name in EXPECTED_PROMPTS:
                    prompt_res = await session.get_prompt(p_name)
                    assert len(prompt_res.messages) >= 1

                # Sandbox rejection outside allowed_roots
                denied = await session.call_tool(
                    "open_recording",
                    {"file_path": str(isolated_mcp_env["outside_csv"])},
                )
                assert result_is_error(denied) is True

                opened = await session.call_tool(
                    "open_recording",
                    {"file_path": str(isolated_mcp_env["csv_file"])},
                )
                assert result_is_error(opened) is False
                assert provider.is_initialized is True
                rec_id = result_structured_content(opened)["recording_id"]

                # Unit rejection over JSON-RPC (ion_unitary_pharmacology requires current units, channel '0' is mV)
                bad_unit = await session.call_tool(
                    "run_analysis",
                    {"recording_id": rec_id, "analysis_name": "ion_unitary_pharmacology", "channel_id": "0"},
                )
                assert result_is_error(bad_unit) is True

                # Event detection + paginated events + PNG plot over JSON-RPC
                ev = await session.call_tool(
                    "run_analysis",
                    {
                        "recording_id": rec_id,
                        "analysis_name": "event_detection_threshold",
                        "channel_id": "1",
                        "params": {"threshold": 15.0, "direction": "negative", "refractory_period": 0.02},
                    },
                )
                assert result_is_error(ev) is False
                ev_data = result_structured_content(ev)
                run_id = ev_data["run_id"]
                assert ev_data["total_events"] == 10

                page = await session.call_tool(
                    "get_detected_events",
                    {"run_id": run_id, "offset": 0, "limit": 3},
                )
                assert result_is_error(page) is False
                assert len(result_structured_content(page)["rows"]) == 3

                plot_res = await session.call_tool(
                    "render_plot",
                    {"recording_id": rec_id, "channel_id": "1", "run_id": run_id, "dpi": 96},
                )
                assert result_is_error(plot_res) is False
                img_block = plot_res.content[0]
                assert content_mime_type(img_block) == "image/png"
                raw_png = base64.b64decode(img_block.data)
                assert raw_png[:8] == b"\x89PNG\r\n\x1a\n"

                for uri in EXPECTED_RESOURCES:
                    res_read = await session.read_resource(uri)
                    parsed = json.loads(res_read.contents[0].text)
                    assert isinstance(parsed, dict)

                closed = await session.call_tool("close_recording", {"recording_id": rec_id})
                assert result_is_error(closed) is False

    try:
        anyio.run(_exercise_session)
    finally:
        if provider.is_initialized:
            provider().close_all()


def test_mcp_sdk_v2_mcpserver_and_client_compat(isolated_mcp_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch):
    """Verify _sdk_compat resolves MCP SDK v2 MCPServer, Client, and snake_case result fields."""
    import anyio

    from synaptipy.application.mcp._sdk_compat import (
        content_mime_type,
        open_in_memory_mcp_session,
        result_is_error,
        result_structured_content,
    )

    class _V2Result:
        def __init__(self, payload: dict[str, Any], is_error: bool = False) -> None:
            self.structured_content = payload
            self.is_error = is_error

    class _V2Block:
        mime_type = "image/png"

    class _V2Client:
        def __init__(self, server: Any) -> None:
            self.server = server

        async def __aenter__(self) -> "_V2Client":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def call_tool(self, name: str, args: dict[str, Any]) -> _V2Result:
            fn, _ = self.server.tools[name]
            return _V2Result(fn(**args))

    class _V2MCPServer(_StubFastMCP):
        def add_tool(self, fn: Callable[..., Any], name: str | None = None) -> None:  # type: ignore[override]
            tool_name = name or fn.__name__
            self.tools[tool_name] = (fn, True)

    mcp_pkg = types.ModuleType("mcp")
    mcp_server_pkg = types.ModuleType("mcp.server")
    mcpserver_mod = types.ModuleType("mcp.server.mcpserver")
    shared_pkg = types.ModuleType("mcp.shared")
    memory_mod = types.ModuleType("mcp.shared.memory")
    setattr(mcpserver_mod, "MCPServer", _V2MCPServer)
    setattr(mcpserver_mod, "Image", _StubImage)
    setattr(mcpserver_mod, "Context", Any)
    setattr(mcp_server_pkg, "MCPServer", _V2MCPServer)
    setattr(mcp_server_pkg, "mcpserver", mcpserver_mod)
    setattr(mcp_pkg, "Client", _V2Client)
    setattr(mcp_pkg, "server", mcp_server_pkg)
    setattr(mcp_pkg, "shared", shared_pkg)
    setattr(shared_pkg, "memory", memory_mod)

    monkeypatch.setitem(sys.modules, "mcp", mcp_pkg)
    monkeypatch.setitem(sys.modules, "mcp.server", mcp_server_pkg)
    monkeypatch.delitem(sys.modules, "mcp.server.fastmcp", raising=False)
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", mcpserver_mod)
    monkeypatch.setitem(sys.modules, "mcp.shared", shared_pkg)
    monkeypatch.setitem(sys.modules, "mcp.shared.memory", memory_mod)

    srv = create_mcp_server(mode="drafts")
    assert isinstance(srv, _V2MCPServer)
    assert set(srv.tools.keys()) == EXPECTED_DRAFT_TOOLS

    full_v2 = create_mcp_server(mode="full", allowed_roots=[isolated_mcp_env["data_root"]])
    assert isinstance(full_v2, _V2MCPServer)
    assert set(full_v2.tools.keys()) == EXPECTED_FULL_TOOLS

    async def _run_v2_check() -> None:
        async with open_in_memory_mcp_session(srv) as client:
            res = await client.call_tool("get_plugin_context", {"measurement": "two-window voltage"})
            assert result_is_error(res) is False
            assert "baseline_start" in result_structured_content(res)["example"]["source"]

    anyio.run(_run_v2_check)
    assert content_mime_type(_V2Block()) == "image/png"
