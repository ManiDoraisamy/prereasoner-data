"""The statuses at which a calculation's record serves its answer: engine/calculations/registry.py assesses them and
engine/answer_presentation.py names the currency a served conversion is in. A module of its own, so the chat's lean
image (Dockerfile.orchestrator), which holds no engine/calculations, reads the one definition."""
from __future__ import annotations

# A calculation's record serves its answer when satisfied, or partial: a conversion that left out amounts no rate
# reached (engine/tables.py converted), served with those lines named (engine/program/connected.py unmatched) and never
# asked back for them (CLAUDE.md: the engine's own uncertainty is never asked back).
SERVED = frozenset({"satisfied", "partial"})
