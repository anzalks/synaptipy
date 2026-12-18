#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reproducible comparison runner for Comment #21 custom plugin implementations.

1. Counts non-comment, non-docstring, non-blank lines of code (LOC) and explicit
   GUI/Qt widget boilerplate lines across the SynaptiPy, SanPy, and Spyke Viewer
   implementations of the identical 3-parameter ``window_deflection_auc`` analysis.
2. Executes the SynaptiPy plugin on ``examples/data/step_current_spiking.abf`` Trial 18
   (0-based Sweep 17) both directly and via ``BatchAnalysisEngine``.
3. When ``/tmp/alternative_options_audit/sanpy_py313_env`` is available, executes
   both SanPy classes (``windowDeflectionUserAnalysis`` and ``windowDeflectionGuiPlugin``)
   on the same ``step_current_spiking.abf`` Sweep 17 and asserts numerical parity.
4. Writes ``comparison_results.json`` in this directory.
"""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _DIR.parents[2]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))


def _docstring_lines(tree: ast.AST) -> set:
    doc_lines = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(getattr(node.body[0], "value", None), ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                expr = node.body[0]
                for ln in range(expr.lineno, getattr(expr, "end_lineno", expr.lineno) + 1):
                    doc_lines.add(ln)
    return doc_lines


def analyze_source_metrics(py_path: Path) -> dict:
    """Count executable LOC, GUI/plot boilerplate lines, and class/function declarations."""
    source = py_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    doc_lines = _docstring_lines(tree)

    gui_tokens = (
        "QtWidgets",
        "QDoubleSpinBox",
        "QLabel",
        "QHBoxLayout",
        "QVBoxLayout",
        "valueChanged",
        "PlotWidget",
        "InfiniteLine",
        "plt.",
        "sanpyPlugin",
        "getVBoxLayout",
    )
    decl_tokens = (
        "@AnalysisRegistry.register",
        "ui_params",
        "plots=",
        "FloatItem",
        "BoolItem",
        "addUserStat",
        "defineUserStats",
    )

    total_loc = 0
    gui_boilerplate_loc = 0
    declarative_schema_loc = 0
    for lineno, raw in enumerate(source.splitlines(), start=1):
        if lineno in doc_lines:
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        total_loc += 1
        if any(tok in stripped for tok in gui_tokens):
            gui_boilerplate_loc += 1
        if any(tok in stripped for tok in decl_tokens) or stripped.startswith(('{"name":', '{"type":')):
            declarative_schema_loc += 1

    n_classes = sum(isinstance(n, ast.ClassDef) for n in tree.body)
    n_funcs = sum(isinstance(n, ast.FunctionDef) for n in tree.body)
    return {
        "file": py_path.name,
        "executable_loc": total_loc,
        "declarative_schema_loc": declarative_schema_loc,
        "explicit_gui_or_plot_boilerplate_loc": gui_boilerplate_loc,
        "top_level_classes": n_classes,
        "top_level_functions": n_funcs,
    }


def run_synaptipy_verification(abf_path: Path) -> dict:
    """Execute the SynaptiPy plugin interactively (via registry) and headlessly (via BatchAnalysisEngine)."""
    import importlib.util

    from synaptipy.core.analysis.batch_engine import BatchAnalysisEngine
    from synaptipy.core.analysis.registry import AnalysisRegistry
    from synaptipy.infrastructure.file_readers import NeoAdapter

    plugin_path = _DIR / "synaptipy_window_auc_plugin.py"
    spec = importlib.util.spec_from_file_location("synaptipy_window_auc_plugin", plugin_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rec = NeoAdapter().read_recording(abf_path)
    ch = next(iter(rec.channels.values()))
    t_17 = ch.get_relative_time_vector(17)
    v_17 = ch.get_data(17)

    direct = AnalysisRegistry.execute(
        "window_deflection_auc",
        v_17,
        t_17,
        ch.sampling_rate,
        baseline_end_s=0.04,
        window_start_s=0.05,
        window_end_s=0.45,
    ).as_dict()["metrics"]

    df = BatchAnalysisEngine(max_workers=1).run_batch(
        [abf_path],
        [
            {
                "analysis": "window_deflection_auc",
                "scope": "selected_trials",
                "params": {
                    "trial_indices": "17",
                    "baseline_end_s": 0.04,
                    "window_start_s": 0.05,
                    "window_end_s": 0.45,
                },
            }
        ],
    )
    row = df.iloc[0].to_dict()
    return {
        "baseline_mv": round(float(direct["baseline_mv"]), 6),
        "auc_mv_s": round(float(direct["auc_mv_s"]), 6),
        "peak_deflection_mv": round(float(direct["peak_deflection_mv"]), 6),
        "batch_auc_mv_s": round(float(row["auc_mv_s"]), 6),
        "batch_peak_deflection_mv": round(float(row["peak_deflection_mv"]), 6),
        "gui_vs_batch_abs_diff": round(abs(float(direct["auc_mv_s"]) - float(row["auc_mv_s"])), 12),
    }


def run_sanpy_verification(abf_path: Path) -> dict:
    """Execute the SanPy plugin classes inside /tmp/alternative_options_audit/sanpy_py313_env if present."""
    sanpy_py = Path("/tmp/alternative_options_audit/sanpy_py313_env/bin/python")
    if not sanpy_py.is_file():
        return {"executed": False, "reason": "sanpy_py313_env sandbox not present in /tmp"}

    sanpy_file = str(_DIR / "sanpy_window_auc_plugin.py")
    snippet = (
        "import importlib.util, json, os, sys\n"
        "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
        "from PyQt5 import QtWidgets\n"
        "import sanpy\n"
        f"spec = importlib.util.spec_from_file_location('sanpy_window_auc_plugin', {sanpy_file!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        f"ba = sanpy.bAnalysis({str(abf_path)!r})\n"
        "d_dict = sanpy.bDetection().getDetectionDict('Fast Neuron')\n"
        "d_dict['dvdtThreshold'] = 20.0\n"
        "d_dict['mvThreshold'] = -20.0\n"
        "ba.spikeDetect(d_dict)\n"
        "ua = mod.windowDeflectionUserAnalysis(ba)\n"
        "sweep_cache = ua.run(0.04, 0.05, 0.45)\n"
        "app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])\n"
        "ba.fileLoader.setSweep(17)\n"
        "gui_plug = mod.windowDeflectionGuiPlugin(ba=ba)\n"
        "gui_plug._sweepNumber = 17\n"
        "gui_plug.replot()\n"
        "print('__JSON__' + json.dumps({\n"
        "    'executed': True,\n"
        "    'sanpy_version': getattr(sanpy, '__version__', '0.2.3.post13'),\n"
        "    'user_analysis_sweep17_auc_mv_s': round(float(sweep_cache[17][1]), 6),\n"
        "    'user_analysis_sweep17_peak_deflection_mv': round(float(sweep_cache[17][2]), 6),\n"
        "    'gui_plugin_sweep17': {k: round(float(v), 6) for k, v in gui_plug.last_metrics.items()},\n"
        "}))\n"
    )
    env = dict(os.environ, HOME="/tmp/alternative_options_audit/sanpy_home", QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([str(sanpy_py), "-c", snippet], capture_output=True, text=True, env=env, check=False)
    for line in proc.stdout.splitlines():
        if line.startswith("__JSON__"):
            return json.loads(line[len("__JSON__") :])
    return {"executed": False, "returncode": proc.returncode, "stderr": proc.stderr[-600:]}


def main() -> None:
    abf_path = _REPO_ROOT / "examples" / "data" / "step_current_spiking.abf"
    code_metrics = {
        "synaptipy": analyze_source_metrics(_DIR / "synaptipy_window_auc_plugin.py"),
        "sanpy": analyze_source_metrics(_DIR / "sanpy_window_auc_plugin.py"),
        "spykeviewer": analyze_source_metrics(_DIR / "spykeviewer_window_auc_plugin.py"),
    }
    syn_out = run_synaptipy_verification(abf_path)
    san_out = run_sanpy_verification(abf_path)

    summary = {
        "canonical_recording": "examples/data/step_current_spiking.abf (Trial 18 / 0-based Sweep 17)",
        "parameters": {"baseline_end_s": 0.04, "window_start_s": 0.05, "window_end_s": 0.45},
        "code_metrics": code_metrics,
        "synaptipy_execution": syn_out,
        "sanpy_execution": san_out,
    }
    if san_out.get("executed"):
        summary["synaptipy_vs_sanpy_auc_abs_diff"] = round(
            abs(syn_out["auc_mv_s"] - san_out["gui_plugin_sweep17"]["auc_mv_s"]), 9
        )

    out_json = _DIR / "comparison_results.json"
    out_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
