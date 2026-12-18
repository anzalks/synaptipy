"""Fixed-source integration coverage for the assistant draft workflow."""

import copy
import os
import sys

import pytest

from synaptipy.application import plugin_manager
from synaptipy.application.plugin_drafts import sandbox, server, store
from synaptipy.application.plugin_drafts.server import SYNTHETIC_TEST, create_mcp_server, get_plugin_context
from synaptipy.application.plugin_drafts.worker import validate
from synaptipy.core.analysis.registry import AnalysisRegistry

VOLTAGE_SOURCE = get_plugin_context("two-window voltage")["example"]["source"]


@pytest.fixture
def draft_environment(tmp_path, monkeypatch):
    for attr in ("_registry", "_metadata", "_original_metadata", "_core_analyses"):
        monkeypatch.setattr(AnalysisRegistry, attr, copy.deepcopy(getattr(AnalysisRegistry, attr)))
    monkeypatch.setattr(store, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.setattr(plugin_manager, "PLUGIN_DIR", tmp_path / "plugins")
    if os.environ.get("SYNAPTIPY_TEST_DOCKER") != "1":
        # The fixture source is trusted. The production integration uses Docker.
        def run_fixture(payload):
            with monkeypatch.context() as registry:
                for attr in ("_registry", "_metadata", "_original_metadata", "_core_analyses"):
                    registry.setattr(AnalysisRegistry, attr, copy.deepcopy(getattr(AnalysisRegistry, attr)))
                return validate(**payload)

        monkeypatch.setattr(sandbox, "run_worker", run_fixture)
    yield
    sys.modules.pop("synaptipy_plugin_two_window_voltage", None)
    sys.modules.pop("synaptipy_plugin_stimulus_sweep_difference", None)


def test_fixed_draft_validates_and_installs_exact_revision(draft_environment):
    overlap = copy.deepcopy(SYNTHETIC_TEST)
    overlap.update(name="Overlapping windows", expected={"Delta_mV": 0.0})
    overlap["params"].update(response_start=0.1, response_end=0.2)
    draft = store.save_draft(
        "two_window_voltage",
        "Subtract mean baseline voltage from mean response voltage in sweep-relative seconds.",
        VOLTAGE_SOURCE,
        [SYNTHETIC_TEST, overlap],
    )
    assert not plugin_manager.PLUGIN_DIR.exists()
    with pytest.raises(ValueError, match="passing validation"):
        store.install_review(store.read_review(draft["draft_id"]))
    with pytest.raises(ValueError, match="requested revision"):
        store.validate_draft(draft["draft_id"], "f" * 64)

    report = store.validate_draft(**draft)
    assert report["passed"], report["failures"]
    assert report["revision"] == draft["revision"]
    for case, delta in zip(report["cases"], (6.0, 0.0)):
        assert case["expected"] == {"Delta_mV": delta}
        assert case["checks"]["registry"]["actual"]["Delta_mV"] == pytest.approx(delta)
        assert case["checks"]["batch"]["actual"]["Delta_mV"] == pytest.approx(delta)
        assert "ΔF/F" in case["checks"]["incompatible_units"]["actual"][0]

    review = store.read_review(draft["draft_id"])
    path = store.install_review(review)
    assert path == plugin_manager.PLUGIN_DIR / "two_window_voltage.py"
    assert path.read_bytes() == VOLTAGE_SOURCE.encode()
    assert store.install_review(review) == path
    assert path in plugin_manager.PluginManager.get_plugin_files()


def test_failed_numerical_expectation_cannot_be_installed(draft_environment):
    case = {**SYNTHETIC_TEST, "expected": {"Delta_mV": -6.0}}
    draft = store.save_draft("two_window_voltage", "Response minus baseline", VOLTAGE_SOURCE, [case])
    report = store.validate_draft(**draft)
    assert not report["passed"]
    assert report["cases"][0]["checks"]["registry"]["actual"]["Delta_mV"] == pytest.approx(6)
    assert report["cases"][0]["checks"]["batch"]["actual"]["Delta_mV"] == pytest.approx(6)
    with pytest.raises(ValueError, match="passing validation"):
        store.install_review(store.read_review(draft["draft_id"]))


def test_review_rejects_changed_source_and_registry_name(draft_environment):
    mismatched = store.save_draft("different_name", "Voltage", VOLTAGE_SOURCE, [SYNTHETIC_TEST])
    assert "exactly one" in store.validate_draft(**mismatched)["failures"][0]

    draft = store.save_draft("two_window_voltage", "Voltage", VOLTAGE_SOURCE, [SYNTHETIC_TEST])
    assert store.validate_draft(**draft)["passed"]
    review = store.read_review(draft["draft_id"])
    path = store.DRAFT_DIR / draft["draft_id"] / "draft.json"
    path.write_bytes(path.read_bytes().replace(b"Voltage", b"Changed", 1))
    with pytest.raises(ValueError, match="passing validation"):
        store.install_review(review)


def test_sweep_comparison_exercises_protocol_and_secondary_channel(draft_environment):
    source = get_plugin_context("Compare sweeps during TTL")["example"]["source"]
    case = {
        "units": "mV",
        "sampling_rate": 1000,
        "sample_count": 4,
        "sweeps": [[-65, -62, -65, -65], [-65, -57, -65, -65]],
        "expected": {"Difference_mV": 5},
        "secondary": {"units": "mV", "sweeps": [[0, 5, 0, 0], [0, 5, 0, 0]]},
        "protocol": {"protocol_family": "optogenetic", "source": "recorded", "verified": True},
    }
    draft = store.save_draft("stimulus_sweep_difference", "Difference at the TTL sample", source, [case])
    report = store.validate_draft(**draft)
    assert report["passed"], report["failures"]
    wrong_family = {**case, "protocol": {"protocol_family": "current_step", "source": "recorded", "verified": True}}
    other = store.save_draft("stimulus_sweep_difference", "Difference at the TTL sample", source, [wrong_family])
    failed = store.validate_draft(**other)
    assert not failed["passed"]
    assert "protocol" in failed["cases"][0]["checks"]["batch"]["failures"][0]


def test_validator_accepts_manual_timing_and_checks_missing_stimulus(draft_environment):
    source = VOLTAGE_SOURCE.replace(
        'protocol_requirements={"families": ("signal_only",)},',
        'requires_secondary_channel={"param_name": "ttl_data", "label": "Stimulus"},\n'
        '    protocol_requirements={"requires_stimulus_timing": True},\n'
        '    manual_stimulus_timing={"param": "use_manual", "manual_value": True},',
    )
    case = {**SYNTHETIC_TEST, "params": {**SYNTHETIC_TEST["params"], "use_manual": True}}
    draft = store.save_draft("two_window_voltage", "Windows drawn at verified stimulus times", source, [case])
    report = store.validate_draft(**draft)
    assert report["passed"], report["failures"]
    assert report["cases"][0]["checks"]["missing_secondary_channel"]["passed"]


def test_stdio_mcp_exposes_context_and_draft_tools(draft_environment):
    pytest.importorskip("mcp")
    import anyio
    from mcp.shared.memory import create_connected_server_and_client_session

    mcp_server = create_mcp_server()
    low_level_server = getattr(mcp_server, "_mcp_server", mcp_server)
    drafts_server = create_mcp_server(mode="drafts")
    drafts_low_level = getattr(drafts_server, "_mcp_server", drafts_server)
    expected_draft_tools = {
        "get_plugin_context",
        "save_plugin_draft",
        "validate_plugin_draft",
    }

    async def check():
        with anyio.fail_after(15):
            async with create_connected_server_and_client_session(drafts_low_level) as drafts_session:
                drafts_tools = await drafts_session.list_tools()
                assert {tool.name for tool in drafts_tools.tools} == expected_draft_tools

            async with create_connected_server_and_client_session(low_level_server) as session:
                tools = await session.list_tools()
                assert expected_draft_tools.issubset({tool.name for tool in tools.tools})
                result = await session.call_tool("get_plugin_context", {"measurement": "spike events"})
                saved = await session.call_tool(
                    "save_plugin_draft",
                    {
                        "name": "two_window_voltage",
                        "definition": "Response minus baseline in mV",
                        "source": VOLTAGE_SOURCE,
                        "test_cases": [SYNTHETIC_TEST],
                    },
                )
                assert not saved.isError, saved
                draft = saved.structuredContent
                assert (store.DRAFT_DIR / draft["draft_id"] / "draft.json").is_file()
                validated = await session.call_tool("validate_plugin_draft", draft)
                assert not validated.isError, validated
                assert validated.structuredContent["passed"], validated.structuredContent
                assert validated.structuredContent["revision"] == draft["revision"]
        assert not result.isError
        context = result.structuredContent
        assert context["example"]["filename"] == "threshold_events.py"
        assert "event_times" in context["declarations"]["per_event"]["columns"]["Peak Time (s)"]

    anyio.run(check)


def test_mcp_cli_entrypoint_dispatches_stdio_and_prepare_validator(monkeypatch, tmp_path):
    transports = []

    class _DummyServer:
        def run(self, transport: str) -> None:
            transports.append(transport)

    monkeypatch.setattr(server, "create_mcp_server", lambda: _DummyServer())
    monkeypatch.setattr(sys, "argv", ["synaptipy-mcp"])
    server.main()
    assert transports == ["stdio"]

    captured_kwargs = {}

    def _capture_factory(**kwargs):
        captured_kwargs.update(kwargs)
        return _DummyServer()

    monkeypatch.setattr(server, "create_mcp_server", _capture_factory)
    server.main(
        [
            "--mode",
            "drafts",
            "--allowed-dir",
            str(tmp_path),
            "--max-cached-recordings",
            "2",
            "--max-ram-gb",
            "1.5",
        ]
    )
    assert captured_kwargs == {
        "mode": "drafts",
        "allowed_roots": [tmp_path],
        "max_cached_recordings": 2,
        "max_ram_gb": 1.5,
    }
    assert transports == ["stdio", "stdio"]

    def _raise_missing_mcp(**_kwargs):
        raise ModuleNotFoundError("No module named 'mcp'", name="mcp")

    monkeypatch.setattr(server, "create_mcp_server", _raise_missing_mcp)
    with pytest.raises(SystemExit) as exc_info:
        server.main([])
    assert exc_info.value.code == 1

    prepared = []
    monkeypatch.setattr(sandbox, "prepare_validator", lambda: prepared.append(True))
    monkeypatch.setattr(sys, "argv", ["synaptipy-mcp", "--prepare-validator"])
    server.main()
    assert prepared == [True]
