# -*- coding: utf-8 -*-
"""
Qt-free preprocessing slot normalization and SignalProcessingPipeline builders.

Mirrors the exact slot order used by BaseAnalysisTab (reference -> baseline ->
artifact -> sorted filters) so GUI, CLI, batch workers, and MCP executions
apply identical signal conditioning.

This file is part of Synaptipy, licensed under the GNU Affero General Public License v3.0.
See the LICENSE file in the root of the repository for full license details.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

from synaptipy.core.processing_pipeline import SignalProcessingPipeline

_METHOD_TYPE_MAP: Dict[str, str] = {
    "lowpass": "filter",
    "highpass": "filter",
    "bandpass": "filter",
    "notch": "filter",
    "comb": "filter",
    "mean": "baseline",
    "median": "baseline",
    "mode": "baseline",
    "linear": "baseline",
    "region": "baseline",
    "sweep_by_sweep": "reference",
    "reference_mean": "reference",
}
_SLOT_CONTAINER_KEYS = frozenset({"reference", "baseline", "filters", "artifact", "artifacts", "steps"})


def _clean_reference_slot(cleaned: Dict[str, Any]) -> None:
    """Validate or strip the 'reference' slot in-place."""
    if "reference" not in cleaned:
        return
    r_cfg = cleaned["reference"]
    has_source = isinstance(r_cfg, dict) and bool(
        r_cfg.get("reference_file")
        or r_cfg.get("pair_manifest_csv")
        or r_cfg.get("control_token")
        or r_cfg.get("_reference_trials")
        or r_cfg.get("reference_trials")
    )
    ref_method = str((r_cfg.get("method") or r_cfg.get("mode") or "") if isinstance(r_cfg, dict) else "").strip()
    if not has_source or ref_method.lower() in ("none", ""):
        cleaned.pop("reference", None)
    else:
        r_cfg["method"] = ref_method.lower()


def _clean_baseline_slot(cleaned: Dict[str, Any]) -> None:
    """Validate or strip the 'baseline' slot in-place."""
    if "baseline" not in cleaned:
        return
    b_cfg = cleaned["baseline"]
    if not isinstance(b_cfg, dict) or str(b_cfg.get("method", "")).strip().lower() in ("none", ""):
        cleaned.pop("baseline", None)


def _clean_filters_slot(cleaned: Dict[str, Any]) -> None:
    """Validate or strip the 'filters' mapping in-place."""
    if "filters" not in cleaned:
        return
    f_map = cleaned["filters"]
    if not isinstance(f_map, dict):
        cleaned.pop("filters", None)
        return
    valid_filters = {
        k: v
        for k, v in f_map.items()
        if isinstance(v, dict) and str(v.get("method", k)).strip().lower() not in ("none", "")
    }
    if valid_filters:
        cleaned["filters"] = valid_filters
    else:
        cleaned.pop("filters", None)


def normalize_preprocessing_slots(settings: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return a deep-copied slot-based preprocessing dict with 'none' entries stripped, or None if empty."""
    if not settings or not isinstance(settings, dict):
        return None
    cleaned = copy.deepcopy(settings)
    _clean_reference_slot(cleaned)
    _clean_baseline_slot(cleaned)
    _clean_filters_slot(cleaned)
    if not cleaned:
        return None
    return cleaned


def _infer_step_type(step: Dict[str, Any], method: str) -> str:
    """Infer pipeline step 'type' from *method* or artifact onset keys."""
    mapped = _METHOD_TYPE_MAP.get(method.lower(), "")
    if mapped:
        return mapped
    if "onset_time" in step or "stim_onsets_s" in step:
        return "artifact"
    return ""


def _normalize_single_step(raw_step: Dict[str, Any], default_type: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Normalize a single pipeline step dictionary, inferring missing 'type' when unambiguous."""
    step = copy.deepcopy(raw_step)
    method = str(step.get("method") or step.get("mode") or "").strip()
    if method.lower() == "none":
        return None
    op_type = str(step.get("type") or default_type or "").strip().lower() or _infer_step_type(step, method)
    if not op_type:
        return None
    step["type"] = op_type
    if method and "method" not in step:
        step["method"] = method
    return step


def _steps_from_step_list(step_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert an explicit sequence of step dicts into normalized pipeline steps."""
    steps: List[Dict[str, Any]] = []
    for item in step_list:
        if isinstance(item, dict):
            norm_step = _normalize_single_step(item)
            if norm_step is not None:
                steps.append(norm_step)
    return steps


def _append_artifact_slot_steps(norm: Dict[str, Any], steps: List[Dict[str, Any]]) -> None:
    """Append optional 'artifact' or 'artifacts' slot entries to *steps*."""
    for key in ("artifact", "artifacts"):
        raw = norm.get(key)
        entries = [raw] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        for entry in entries:
            if isinstance(entry, dict):
                st = _normalize_single_step(entry, default_type="artifact")
                if st is not None:
                    steps.append(st)


def _steps_from_normalized_slots(norm: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Emit ordered pipeline steps from a normalized slot dictionary."""
    steps: List[Dict[str, Any]] = []
    for slot_key in ("reference", "baseline"):
        if slot_key in norm:
            slot_step = _normalize_single_step(norm[slot_key], default_type=slot_key)
            if slot_step is not None:
                steps.append(slot_step)
    _append_artifact_slot_steps(norm, steps)
    f_map = norm.get("filters")
    if isinstance(f_map, dict):
        for method_key in sorted(f_map.keys()):
            f_cfg = copy.deepcopy(f_map[method_key])
            f_cfg.setdefault("method", method_key)
            f_step = _normalize_single_step(f_cfg, default_type="filter")
            if f_step is not None:
                steps.append(f_step)
    return steps


def steps_from_settings(settings: Optional[Dict[str, Any] | List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Convert either a slot dictionary or a list of step dictionaries into ordered pipeline step dicts."""
    if not settings:
        return []
    if isinstance(settings, list):
        return _steps_from_step_list(settings)
    if not isinstance(settings, dict):
        return []
    if isinstance(settings.get("steps"), list):
        return _steps_from_step_list(settings["steps"])
    if "type" in settings and not (_SLOT_CONTAINER_KEYS & set(settings.keys())):
        single = _normalize_single_step(settings)
        return [single] if single is not None else []
    norm = normalize_preprocessing_slots(settings)
    return _steps_from_normalized_slots(norm) if norm else []


def build_pipeline(settings: Optional[Dict[str, Any] | List[Dict[str, Any]]]) -> SignalProcessingPipeline:
    """Construct a configured SignalProcessingPipeline from slot or step-list settings."""
    pipeline = SignalProcessingPipeline()
    steps = steps_from_settings(settings)
    if steps:
        pipeline.set_steps(steps)
    return pipeline
