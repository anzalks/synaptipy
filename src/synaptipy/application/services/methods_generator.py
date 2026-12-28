"""
Methods Text Generator
======================

Generates publication-ready methods paragraphs describing the analysis
pipeline, parameters, and software version used. Designed for direct
copy-paste into a paper's Methods section.
"""

import platform
import re
from datetime import datetime
from typing import Any, Dict, List

import synaptipy

# Canonical primary literature citations mapped by normalized analysis keyword.
_ANALYSIS_CITATIONS: List[tuple] = [
    (("rmp", "resting membrane"), "Hamill et al., 1981"),
    (("rin", "input resistance", "iv_curve", "i-v"), "Hamill et al., 1981; Robinson & Siegelbaum, 2003"),
    (("tau", "time constant"), "Rall, 1969; Spruston & Johnston, 1992"),
    (("sag",), "Robinson & Siegelbaum, 2003"),
    (("capacitance",), "Lindau & Neher, 1988; Golowasch et al., 2009; Taylor, 2012"),
    (("phase_plane", "phase plane"), "Jenerick, 1963; Bean, 2007"),
    (("spike_detection", "spike detection", "single_spike"), "Hodgkin & Huxley, 1952; Storm, 1987; Bean, 2007"),
    (("excitability", "f-i", "fi_curve"), "Connors & Gutnick, 1990; Gouwens et al., 2019"),
    (("burst",), "Grace & Bunney, 1984; Harris et al., 2001"),
    (("train_dynamics", "train dynamics"), "Holt et al., 1996; Shinomoto et al., 2003"),
    (("template", "deconvolution"), "Clements & Bekkers, 1997; Rall, 1967; Hampel, 1974"),
    (("event", "synaptic"), "Clements & Bekkers, 1997; Jonas et al., 1993; Hampel, 1974"),
    (("opto", "evoked sync", "evoked"), "Sabatini & Regehr, 1999; Boyden et al., 2005"),
    (("paired_pulse", "paired-pulse", "ppr"), "Kim & Alger, 2001; Zucker & Regehr, 2002; Thanawala & Regehr, 2013"),
    (("stimulus_train", "stimulus train", "stp"), "Zucker & Regehr, 2002; Wesseling & Lo, 2002; Regehr, 2012"),
    (
        ("ion_activation", "activation (i-v", "boltzmann_ghk"),
        "Hodgkin & Huxley, 1952; Goldman, 1943; Hodgkin & Katz, 1949; Hille, 2001",
    ),
    (
        ("ion_inactivation", "inactivation (h_inf", "window current"),
        "Hodgkin & Huxley, 1952; Armstrong & Bezanilla, 1974; Hille, 2001",
    ),
    (
        ("ion_dynamic_kinetics", "dynamic kinetics", "tail_currents", "recovery_inactivation", "use_dependence"),
        "Hodgkin & Huxley, 1952; Armstrong & Bezanilla, 1974; Hille, 2001",
    ),
    (
        ("ion_voltage_ramp", "voltage ramp"),
        "Hodgkin & Huxley, 1952; Hille, 2001",
    ),
    (
        ("ion_unitary_pharmacology", "unitary", "nonstationary_noise", "single_channel", "wash_in"),
        "Sigworth & Sine, 1987; Heinemann & Conti, 1992; Colquhoun & Sigworth, 1995; Hille, 2001",
    ),
    (
        ("ion_channels", "ion channel"),
        "Hodgkin & Huxley, 1952; Sigworth & Sine, 1987; Heinemann & Conti, 1992; Hille, 2001",
    ),
    (
        ("reference_subtraction", "blocker subtraction"),
        "Armstrong & Bezanilla, 1974; Hille, 2001",
    ),
    (
        ("filter", "lowpass", "highpass", "bandpass"),
        "Colquhoun & Sigworth, 1995; Gustafsson, 1996; Widmann et al., 2015",
    ),
]


def _keyword_matches(norm_name: str, key: str) -> bool:
    """Match short keywords on token boundaries so e.g. 'rin' never matches inside 'firing' or 'filtering'."""
    if len(key) <= 4 and key.isalpha():
        return bool(re.search(rf"(?:^|[^a-z0-9]){re.escape(key)}(?:$|[^a-z0-9])", norm_name))
    return key in norm_name


def _resolve_analysis_citation(name: str) -> str:
    """Return canonical in-text citation string for an analysis name, or empty string."""
    norm = name.strip().lower()
    for keys, citation in _ANALYSIS_CITATIONS:
        if any(_keyword_matches(norm, k) for k in keys):
            return citation
    return ""


class MethodsGenerator:
    """Generates methods text for publication."""

    def generate_methods_paragraph(
        self,
        analyses_performed: List[Dict[str, Any]],
        file_format: str = "",
        n_cells: int = 0,
        n_recordings: int = 0,
    ) -> str:
        """
        Generate a complete methods paragraph.

        Parameters
        ----------
        analyses_performed : list of dict
            Each dict has keys: 'name', 'parameters' (dict of param:value)
        file_format : str
            Recording file format (e.g., "Axon Binary Format (ABF)")
        n_cells : int
            Number of cells analyzed
        n_recordings : int
            Number of recordings
        """
        version = getattr(synaptipy, "__version__", "unknown")

        parts = []
        parts.append(
            f"Electrophysiology data were analyzed using Synaptipy v{version} "
            f"(Shahul, 2026; https://github.com/anzalks/synaptipy) "
            f"running on Python {platform.python_version()} "
            f"with Neo I/O (Garcia et al., 2014) and SciPy/NumPy (Virtanen et al., 2020; Harris et al., 2020). "
        )

        if file_format:
            parts.append(f"Recordings were acquired in {file_format} format. ")

        if n_recordings > 0 and n_cells > 0:
            parts.append(f"A total of {n_recordings} recordings from {n_cells} cells were analyzed. ")
        elif n_recordings > 0:
            parts.append(f"A total of {n_recordings} recordings were analyzed. ")
        elif n_cells > 0:
            parts.append(f"A total of {n_cells} cells were analyzed. ")

        seen_specs: set = set()
        for analysis in analyses_performed:
            if not isinstance(analysis, dict):
                continue
            name = str(analysis.get("name") or "").strip()
            if not name:
                continue
            raw_params = analysis.get("parameters")
            params = raw_params if isinstance(raw_params, dict) else {}
            param_items = tuple(sorted((str(k), str(v)) for k, v in params.items() if not str(k).startswith("_")))
            dedup_key = (name, param_items)
            if dedup_key in seen_specs:
                continue
            seen_specs.add(dedup_key)
            cite = _resolve_analysis_citation(name)
            cite_suffix = f" ({cite})" if cite else ""
            if param_items:
                param_str = ", ".join(f"{k}={v}" for k, v in param_items)
                parts.append(f"{name} was performed with parameters: {param_str}{cite_suffix}. ")
            else:
                parts.append(f"{name} was performed using default settings{cite_suffix}. ")

        parts.append(
            f"Analysis was performed on {datetime.now().strftime('%Y-%m-%d')}. "
            f"Full parameter sets and raw results are available in the "
            f"exported NWB files (Rubel et al., 2022)."
        )

        return "".join(parts)

    def generate_software_citation(self) -> str:
        """Generate the software citation string."""
        version = getattr(synaptipy, "__version__", "unknown")
        return (
            f"Shahul, A. K. (2026). Synaptipy: An open-source electrophysiology "
            f"visualization and analysis suite (Version {version}). "
            f"https://github.com/anzalks/synaptipy"
        )

    def generate_analysis_summary(
        self,
        analyses_performed: List[Dict[str, Any]],
    ) -> str:
        """Generate a structured summary table (markdown) of all analyses."""
        version = getattr(synaptipy, "__version__", "unknown")
        lines = [
            f"| Software | Synaptipy v{version} |",
            f"| Python | {platform.python_version()} |",
            f"| Platform | {platform.system()} {platform.release()} |",
            f"| Date | {datetime.now().strftime('%Y-%m-%d %H:%M')} |",
            "",
            "| Analysis | Parameters |",
            "|----------|-----------|",
        ]
        for a in analyses_performed:
            if not isinstance(a, dict):
                continue
            name = a.get("name") or "unknown"
            raw_params = a.get("parameters")
            params = raw_params if isinstance(raw_params, dict) else {}
            param_str = "; ".join(f"{k}={v}" for k, v in params.items() if not str(k).startswith("_"))
            lines.append(f"| {name} | {param_str} |")

        return "\n".join(lines)
