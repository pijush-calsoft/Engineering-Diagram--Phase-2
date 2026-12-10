"""Shared service kit: event bus and block service helpers (ADR-0008)."""

from edp_kit.events import Event, EventBus, InMemoryEventBus, UnknownSubjectError
from edp_kit.overrides import OverrideError, overrides, parse_overrides
from edp_kit.passthrough import domain_pack, is_placeholder, pass_through, skip_reason
from edp_kit.readings import (
    CorrectionError,
    apply_corrections,
    apply_feature_edits,
    check_corrections_kept,
    confidence_by_feature,
    corrected,
    feature_changes,
    live_features,
    parse_corrections,
    parse_feature_edits,
    wants_review,
)
from edp_kit.service import create_block_app, run_block
from edp_kit.storage import ArtifactStore

__all__ = [
    "ArtifactStore",
    "CorrectionError",
    "Event",
    "EventBus",
    "InMemoryEventBus",
    "OverrideError",
    "UnknownSubjectError",
    "apply_corrections",
    "apply_feature_edits",
    "check_corrections_kept",
    "confidence_by_feature",
    "corrected",
    "create_block_app",
    "domain_pack",
    "feature_changes",
    "is_placeholder",
    "live_features",
    "overrides",
    "parse_corrections",
    "parse_feature_edits",
    "parse_overrides",
    "pass_through",
    "run_block",
    "skip_reason",
    "wants_review",
]
