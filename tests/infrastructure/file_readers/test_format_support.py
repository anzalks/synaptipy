"""Declared acquisition-format support tiers."""

from synaptipy.infrastructure.file_readers.format_support import format_support


def test_core_patch_clamp_and_neo_vendor_formats_are_declared_validated():
    """End-to-end verified hardware and tabular reader paths are labelled accurately."""
    for ext in (".abf", "NWB", ".dat", ".wcp", ".edr", ".axgx", ".axgd", ".smr", ".rhd", ".rhs", ".vhdr"):
        assert format_support(ext).tier == "validated"


def test_other_neo_formats_remain_experimental_until_validated():
    """A Neo mapping alone does not claim full Synaptipy support."""
    support = format_support("ns5")
    assert support.tier == "experimental"
    assert "lacks Synaptipy end-to-end validation" in support.rationale
