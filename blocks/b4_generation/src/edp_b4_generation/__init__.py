"""Block 4: Generation, design graph to an editable CadQuery script (plan Phase 4)."""

from edp_b4_generation.block import Generation
from edp_b4_generation.templates import (
    TEMPLATES_BY_PACK,
    NoTemplateError,
    plan_bracket,
    plan_for,
    plan_plate,
    render,
    render_bracket,
    render_plate,
    template_for,
)

__all__ = [
    "TEMPLATES_BY_PACK",
    "Generation",
    "NoTemplateError",
    "plan_bracket",
    "plan_for",
    "plan_plate",
    "render",
    "render_bracket",
    "render_plate",
    "template_for",
]
