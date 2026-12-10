"""Layered configuration loading, validation, and provenance resolution."""

from __future__ import annotations

from fovea.settings.layers import LayerData, SettingsContext, load_context, load_yaml_with_lines
from fovea.settings.resolve import (
    explain_checks,
    explain_key,
    resolve,
    resolve_all,
    resolve_launcher,
    validate_context,
)

__all__ = [
    "LayerData",
    "SettingsContext",
    "explain_checks",
    "explain_key",
    "load_context",
    "load_yaml_with_lines",
    "resolve",
    "resolve_all",
    "resolve_launcher",
    "validate_context",
]
