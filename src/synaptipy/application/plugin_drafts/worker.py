"""Run a synthetic draft inside the validation container."""

import contextlib
import inspect
import io
import json
import math
import sys
import tempfile
from pathlib import Path

import numpy as np

from synaptipy import __version__
from synaptipy.application.plugin_manager import PluginManager
from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
from synaptipy.core.analysis.contracts import ANALYSIS_RESULT_SCHEMA_VERSION
from synaptipy.core.analysis.registry import ANALYSIS_PLUGIN_API_VERSION, AnalysisRegistry
from synaptipy.core.data_model import Channel, Recording
from synaptipy.core.protocols import ProtocolAssignment, ProtocolMap, requirement_for_analysis

from .store import check_name

PARAMETER_TYPES = ("float", "int", "bool", "choice", "combo", "string", "str", "path", "filepath", "dirpath")
PLOT_TYPES = (
    "markers",
    "brackets",
    "vlines",
    "hlines",
    "interactive_region",
    "event_markers",
    "threshold_line",
    "artifact_overlay",
    "result_hlines",
    "popup_xy",
    "popup_phase",
    "overlay_fit",
    "trace_overlay",
    "event_fit_overlay",
    "baseline_curve_overlay",
    "blanked_spike_overlay",
    "fill_between",
    "trace",
)


def _string_list(values) -> bool:
    return isinstance(values, (tuple, list)) and all(isinstance(item, str) and item.strip() for item in values)


def _check_controls(meta: dict) -> None:
    params = meta.get("ui_params", [])
    if not isinstance(params, (tuple, list)):
        raise ValueError("ui_params must be a list of parameter declarations.")
    names = set()
    for param in params:
        if not isinstance(param, dict):
            raise ValueError("Each ui_params entry must be a mapping.")
        name = param.get("name")
        kind = param.get("type", "float")
        if not isinstance(name, str) or not name.isidentifier() or name in names or kind not in PARAMETER_TYPES:
            raise ValueError(f"Invalid parameter name, duplicate, or control type in {param!r}.")
        names.add(name)
        if kind in ("int", "float"):
            minimum, maximum = param.get("min", -1e9), param.get("max", 1e9)
            default = param.get("default", 0)
            if not all(type(value) in (float, int) and math.isfinite(value) for value in (minimum, maximum, default)):
                raise ValueError(f"Parameter {name} requires finite numeric bounds and default.")
            if not minimum <= default <= maximum:
                raise ValueError(f"Parameter {name} has a default outside its range.")
        if kind in ("choice", "combo") and not _string_list(param.get("choices", param.get("options", []))):
            raise ValueError(f"Parameter {name} requires string choices.")
    _check_plots(meta.get("plots", []), names)


def _check_plots(plots, names: set[str]) -> None:
    if not isinstance(plots, (tuple, list)) or any(
        not isinstance(plot, dict) or plot.get("type") not in PLOT_TYPES for plot in plots
    ):
        raise ValueError("plots must contain supported plot declarations.")
    for plot in plots:
        if plot["type"] == "interactive_region":
            pair = plot.get("data")
            if not _string_list(pair) or len(pair) != 2 or not names.issuperset(pair):
                raise ValueError("An interactive_region must reference two declared GUI parameters.")


def _check_metadata(meta: dict) -> None:
    if meta["type"] != "analysis" or not _string_list([meta.get("label")]):
        raise ValueError("Register an analysis with a display label.")
    if (meta["api_version"], meta["result_schema_version"]) != (
        ANALYSIS_PLUGIN_API_VERSION,
        ANALYSIS_RESULT_SCHEMA_VERSION,
    ):
        raise ValueError("The plugin declares unsupported API or result schema versions.")
    if not _string_list(meta.get("supported_channel_units", [])):
        raise ValueError("supported_channel_units must be a list or tuple of unit strings.")
    if type(meta.get("expects_list", False)) is not bool:
        raise ValueError("expects_list must be a boolean.")
    batch = meta.get("batch_config") or {}
    if (meta.get("requires_multi_trial") or batch.get("expects_list")) and not meta.get("expects_list"):
        raise ValueError("Set expects_list=True in the registration for sweep comparisons.")
    protocol = meta.get("protocol_requirements", {})
    flags = ("requires_command", "requires_stimulus_timing", "requires_multi_trial")
    if (
        not isinstance(protocol, dict)
        or not _string_list(protocol.get("families", ["signal_only"]))
        or any(type(protocol.get(flag, False)) is not bool for flag in flags)
        or protocol.keys() - {*flags, "families", "description"}
    ):
        raise ValueError("Invalid protocol_requirements declaration.")
    if "requires_secondary_channel" in meta:
        secondary = meta["requires_secondary_channel"]
        if not isinstance(secondary, dict) or not _string_list([secondary.get("param_name"), secondary.get("label")]):
            raise ValueError("requires_secondary_channel must declare param_name and label.")
    _check_controls(meta)


def _load_draft(name: str, source: str) -> dict:
    check_name(name)
    PluginManager._ensure_core_registry_snapshot()
    existing = AnalysisRegistry._registry.copy()
    if name in existing:
        raise ValueError(f"{name} is already registered by Synaptipy.")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{name}.py"
        path.write_bytes(source.encode("utf-8"))
        failure = PluginManager._load_single_plugin(path)
    if failure:
        raise ValueError(failure.reason)
    added = set(AnalysisRegistry.list_registered()) - existing.keys()
    if added != {name} or any(AnalysisRegistry._registry.get(key) is not value for key, value in existing.items()):
        raise ValueError(f"The draft must register exactly one new analysis named {name}. Registered: {sorted(added)}.")
    func = AnalysisRegistry.get_function(name)
    if func.__module__ != f"synaptipy_plugin_{name}":
        raise ValueError("Define the registered wrapper in the draft.")
    meta = AnalysisRegistry.get_metadata(name)
    _check_metadata(meta)
    return meta


def _sweep(spec, size: int, fs: float) -> np.ndarray:
    if isinstance(spec, list):
        values = np.asarray(spec, dtype=float)
    else:
        values = np.full(size, spec["initial"], dtype=float)
        times = np.arange(size) / fs
        for step in spec.get("steps", []):
            start, end = step["start_s"], step["end_s"]
            if not 0 <= start < end <= size / fs:
                raise ValueError("Synthetic steps must be within the sweep duration.")
            values[(times >= start) & (times < end)] = step["value"]
    if values.shape != (size,) or not np.isfinite(values).all():
        raise ValueError("Each sweep must contain sample_count finite values.")
    return values


def _make_recording(case: dict) -> Recording:
    units, fs, size = case["units"], case["sampling_rate"], case["sample_count"]
    if not _string_list([units]) or not 0 < fs <= 1e7 or type(size) is not int or not 2 <= size <= 100_000:
        raise ValueError("Supply channel units, a positive sampling rate, and 2-100,000 samples per sweep.")
    sweeps = case["sweeps"]
    if not isinstance(sweeps, list) or not 1 <= len(sweeps) <= 32:
        raise ValueError("Supply 1-32 synthetic sweeps.")
    rec = Recording(Path("synthetic"))
    rec.channels["signal"] = Channel("signal", "signal", units, fs, [_sweep(sweep, size, fs) for sweep in sweeps])
    if "secondary" in case:
        secondary = case["secondary"]
        if len(secondary["sweeps"]) != len(sweeps):
            raise ValueError("Supply one secondary sweep per primary sweep.")
        rec.channels["stimulus"] = Channel(
            "stimulus", "stimulus", secondary["units"], fs, [_sweep(sweep, size, fs) for sweep in secondary["sweeps"]]
        )
    if "protocol" in case:
        rec.protocol_map.add(
            ProtocolAssignment.from_dict({**case["protocol"], "trial_indices": list(range(len(sweeps)))})
        )
    return rec


def _plain(value):
    """Make metrics JSON-compatible for comparison and reporting."""
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (float, int, str, bool, type(None))):
        return value
    return repr(value)


def _matches(expected, actual, atol: float) -> bool:
    if type(expected) in (int, float):
        return type(actual) in (int, float) and math.isclose(actual, expected, rel_tol=0, abs_tol=atol)
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(expected) == len(actual)
            and all(_matches(ref, observed, atol) for ref, observed in zip(expected, actual))
        )
    return type(expected) is type(actual) and expected == actual


def _compare(expected: dict, metrics: dict, atol: float) -> dict:
    actual = {}
    failures = []
    error = _plain(metrics.get("error"))
    if error:
        failures.append(str(error))
    raw = metrics.get("_raw_arrays") if isinstance(metrics.get("_raw_arrays"), dict) else {}
    for key, reference in expected.items():
        # Batch export keeps event arrays separately from their display summaries.
        has_key = (key in raw) or (f"_{key}_raw" in metrics) or (key in metrics)
        value = raw.get(key, metrics.get(f"_{key}_raw", metrics.get(key)))
        actual[key] = _plain(value)
        if not has_key:
            failures.append(f"{key} missing from analysis result.")
        elif isinstance(reference, list) and actual[key] == f"[{len(reference)} items]":
            # BatchAnalysisEngine compacts >5-element non-numeric lists to "[N items]" when not in _raw_arrays.
            actual[key] = list(reference)
        elif not _matches(reference, actual[key], atol):
            failures.append(f"{key} differs from its expected value (absolute tolerance {atol:g}).")
    return {"actual": actual, "failures": failures}


def _run_registry(name: str, rec: Recording, meta: dict, params: dict, multi: bool) -> dict:
    channel = rec.channels["signal"]
    values = [channel.get_data(i) for i in range(channel.num_trials)]
    times = [channel.get_relative_time_vector(i) for i in range(channel.num_trials)]
    params = dict(params)
    signature = inspect.signature(AnalysisRegistry.get_function(name))
    if "channel_units" in signature.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()
    ):
        params.setdefault("channel_units", channel.units)
    if "stimulus" in rec.channels and "requires_secondary_channel" in meta:
        secondary = rec.channels["stimulus"]
        sweeps = [secondary.get_data(i) for i in range(secondary.num_trials)]
        params[meta["requires_secondary_channel"]["param_name"]] = sweeps if multi else sweeps[0]
    result = AnalysisRegistry.execute(
        name, values if multi else values[0], times if multi else times[0], channel.sampling_rate, **params
    )
    if result.analysis_name != name or result.schema_version != ANALYSIS_RESULT_SCHEMA_VERSION:
        raise ValueError("The result has the wrong analysis name or schema version.")
    return result.metrics


def _batch_rows(rec, task):
    return BatchAnalysisEngine(max_workers=1).run_batch([rec], [task], channel_filter=["signal"]).to_dict("records")


def _batch_checks(name: str, rec: Recording, task: dict, meta: dict) -> dict:
    checks = {}
    units = meta.get("supported_channel_units")
    if units:
        channel = rec.channels["signal"]
        wrong_unit = next(
            (unit for unit in ("ΔF/F", "mV", "pA", "%") if unit not in units), f"{units[0]} (unsupported)"
        )
        rec.channels["signal"] = Channel("signal", "signal", wrong_unit, channel.sampling_rate, [channel.get_data(0)])
        try:
            rows = _batch_rows(rec, task)
        finally:
            rec.channels["signal"] = channel
        errors = [row.get("error", "") for row in rows]
        checks["incompatible_units"] = {
            "expected": f"Reject {wrong_unit}",
            "actual": errors,
            "passed": bool(errors and all("requires channel units" in str(error) for error in errors)),
        }

    missing_timing = {"analysis": name, "scope": task["scope"], "params": {}}
    manual = meta.get("manual_stimulus_timing")
    if isinstance(manual, dict) and manual.get("param"):
        manual_value = manual.get("manual_value")
        missing_timing["params"][manual["param"]] = False if manual_value is None else None
    requirement = requirement_for_analysis(name)
    family_required = requirement.families != ("signal_only",)
    if family_required or requirement.requires_stimulus_timing or requirement.requires_command:
        protocol_map = rec.protocol_map
        family = "signal_only" if not family_required else f"{requirement.families[0]} (incompatible)"
        while family_required and family in requirement.families:
            family += " (incompatible)"
        rec.protocol_map = ProtocolMap()
        rec.protocol_map.add(ProtocolAssignment(family, tuple(range(rec.channels["signal"].num_trials))))
        # Preserve timing inputs when testing family or command compatibility.
        timing_only = not (family_required or requirement.requires_command)
        bad_task = missing_timing if timing_only else task
        try:
            rows = _batch_rows(rec, bad_task)
        finally:
            rec.protocol_map = protocol_map
        errors = [str(row.get("error", "")) for row in rows]
        passed = bool(rows and all(row.get("protocol_status") == "incompatible" for row in rows))
        # A required secondary channel is checked before Protocol Map resolution.
        if timing_only and meta.get("requires_secondary_channel"):
            passed = passed or bool(errors and all("requires a secondary channel" in error for error in errors))
        checks["incompatible_protocol"] = {
            "expected": "Reject missing or incompatible protocol context",
            "actual": errors,
            "passed": passed,
        }
    if meta.get("requires_secondary_channel") and not meta["requires_secondary_channel"].get("optional"):
        errors = [str(row.get("error", "")) for row in _batch_rows(rec, missing_timing)]
        checks["missing_secondary_channel"] = {
            "expected": "Reject missing secondary channel",
            "actual": errors,
            "passed": bool(errors and all("requires a secondary channel" in error for error in errors)),
        }
    return checks


def _run_case(name: str, meta: dict, case: dict) -> dict:
    expected, atol = case["expected"], case.get("atol", 1e-8)
    if not isinstance(expected, dict) or not expected or any(key.startswith("_") or key == "error" for key in expected):
        raise ValueError("Supply independently calculated expected values keyed by public result metric.")
    if type(atol) not in (int, float) or not math.isfinite(atol) or atol < 0:
        raise ValueError("atol must be finite and nonnegative.")
    rec = _make_recording(case)
    multi = meta.get("expects_list", False)
    if multi and rec.channels["signal"].num_trials < 2:
        raise ValueError("An expects_list analysis needs at least two synthetic sweeps.")
    params = {param["name"]: param["default"] for param in meta.get("ui_params", []) if "default" in param}
    params.update(case.get("params", {}))
    task = {"analysis": name, "scope": "channel_set" if multi else "first_trial", "params": params}
    if "stimulus" in rec.channels:
        task["secondary_channel"] = "stimulus"
    checks = {}
    try:
        # Use separate inputs so mutation by the plugin cannot change the batch test.
        checks["registry"] = _compare(expected, _run_registry(name, _make_recording(case), meta, params, multi), atol)
    except Exception as exc:  # Generated analysis code can raise arbitrary exceptions.
        checks["registry"] = {"actual": {}, "failures": [str(exc)]}
    try:
        rows = _batch_rows(rec, task)
        checks["batch"] = (
            _compare(expected, rows[0], atol)
            if len(rows) == 1
            else {"actual": {}, "failures": [f"Expected one batch result, got {len(rows)}."]}
        )
    except Exception as exc:
        checks["batch"] = {"actual": {}, "failures": [str(exc)]}
    for key, check in _batch_checks(name, rec, task, meta).items():
        check["failures"] = [] if check["passed"] else [f"{key} did not reject the incompatible recording."]
        checks[key] = check
    return {"expected": expected, "checks": checks}


def validate(name: str, source: str, test_cases: list[dict]) -> dict:
    """Compare registry and batch measurements with the proposed synthetic answers."""
    report = {"passed": False, "cases": [], "failures": [], "synaptipy_version": __version__}
    PluginManager._ensure_core_registry_snapshot()
    try:
        try:
            meta = _load_draft(name, source)
            if not 1 <= len(test_cases) <= 16:
                raise ValueError("Supply 1-16 synthetic test cases.")
        except Exception as exc:
            report["failures"].append(str(exc))
            return report
        for index, case in enumerate(test_cases, 1):
            try:
                result = _run_case(name, meta, case)
                for check, values in result["checks"].items():
                    report["failures"].extend(f"Case {index}, {check}: {message}" for message in values["failures"])
            except Exception as exc:
                result = {"expected": case.get("expected") if isinstance(case, dict) else None, "checks": {}}
                report["failures"].append(f"Case {index}: {exc}")
            report["cases"].append(
                {"name": case.get("name", f"Case {index}") if isinstance(case, dict) else str(index), **result}
            )
        report["passed"] = not report["failures"]
        return report
    finally:
        AnalysisRegistry.unregister_plugins()
        PluginManager._purge_plugin_modules()


if __name__ == "__main__":
    _raw_payload = json.load(sys.stdin)
    _sentinel = str(_raw_payload.pop("_report_sentinel", "") or "") if isinstance(_raw_payload, dict) else ""
    _orig_stdout = sys.stdout
    sys.stdin = io.StringIO("")
    with contextlib.redirect_stdout(sys.stderr):
        _report = validate(**_raw_payload)
    _encoded_report = json.dumps(_report, allow_nan=False, ensure_ascii=False)
    if _sentinel:
        _orig_stdout.write(f"{_sentinel}{_encoded_report}{_sentinel}\n")
    else:
        _orig_stdout.write(_encoded_report + "\n")
    _orig_stdout.flush()
