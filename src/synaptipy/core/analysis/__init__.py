# src/synaptipy/core/analysis/__init__.py
"""
Synaptipy Analysis Sub-package.

Provides functions for analysing electrophysiology data represented
by the core data models.

This module also imports all analysis modules to trigger registration
of analysis functions with the AnalysisRegistry for batch processing.
"""

from synaptipy.core.protocols import (  # noqa: F401
    BUILTIN_ANALYSIS_REQUIREMENTS,
    ProtocolAssignment,
    ProtocolMap,
    ProtocolRequirement,
    ProtocolSource,
    ResolvedProtocol,
    apply_builtin_protocol_requirements,
)

# Keep batch_engine importable
# Import new consolidated modules to trigger @AnalysisRegistry.register decorators
from . import batch_engine  # noqa: F401
from . import epoch_manager  # noqa: F401 - EpochManager for TTL and manual epoch management
from . import evoked_responses  # noqa: F401 - registers: optogenetic_sync
from . import firing_dynamics  # noqa: F401 - registers: excitability_analysis, burst_analysis, train_dynamics
from . import ion_channels  # noqa: F401 - registers voltage-clamp ion-channel analyses
from . import passive_properties  # noqa: F401 - registers passive-property analyses
from . import preprocessing  # noqa: F401 - registers batch signal preprocessors
from . import single_spike  # noqa: F401 - registers: spike_detection, phase_plane_analysis
from . import synaptic_events  # noqa: F401 - registers event-detection analyses
from .contracts import ANALYSIS_RESULT_SCHEMA_VERSION, AnalysisResult  # noqa: F401
from .epoch_manager import Epoch, EpochManager  # noqa: F401
from .execution_kernel import BUILTIN_AGGREGATION_POLICIES, apply_builtin_aggregation_policies  # noqa: F401

# Expose stable direct-analysis helpers.
from .passive_properties import calculate_rin, calculate_rmp, calculate_sag_ratio, calculate_tau

# Import registry first so the decorator is available when modules load
from .registry import AnalysisRegistry  # noqa: F401
from .single_spike import detect_spikes_threshold

# Attach common protocol and biophysical aggregation contracts to supplied analyses.
apply_builtin_protocol_requirements(AnalysisRegistry)
apply_builtin_aggregation_policies(AnalysisRegistry)

# Define what `from synaptipy.core.analysis import *` imports
__all__ = [
    "AnalysisRegistry",
    "AnalysisResult",
    "ANALYSIS_RESULT_SCHEMA_VERSION",
    "calculate_rmp",
    "detect_spikes_threshold",
    "calculate_rin",
    "calculate_tau",
    "calculate_sag_ratio",
    "ProtocolAssignment",
    "ProtocolMap",
    "ProtocolRequirement",
    "ProtocolSource",
    "ResolvedProtocol",
    "BUILTIN_ANALYSIS_REQUIREMENTS",
]
