"""The key head (engine/relations.py): which column of one table holds keys of another's rows. The one writer of
engine/data/key_head.json.

1. ``features``: every candidate key of Spider's and BIRD's training databases (data/inputs/, the archive group
   ``keys``), in each reading (``READINGS``: as the database has it; its key values written another way; and its key
   headers neutral too), its features as engine/relations.py key_pairs computes them for a served
   request, and its label: a declared key, or for Spider one both judges call real (data/inputs/judge/). Text cells
   read by meaning take their bge-m3 vectors from a store (data/<experiment>/vectors.npz) the step fills as it needs.
2. ``fit``: gradient-boosted trees on the fitted half (all of Spider's calibration databases and half of BIRD's, by a
   hash of the database's name), the threshold chosen on that half, scored on the held-out halves beside today's
   detector; the trees written as engine/relations.py KeyHead reads them.
3. ``measure``: the detector as served (the head, then the Decisions API with the value check) on the held-out halves,
   in MEASURED, the API's answers recorded by body.
4. ``promote``: the fitted head into engine/data/key_head.json, pinned in engine/data/weights_manifest.json.

Every step writes under training/keys/data/ (gitignored) until ``promote``."""

READINGS = ("clean", "values", "headers")
# ``measure`` reads one more: every table cut to its first FEW_ROWS rows, where a few small numbers fall inside another
# table's ids by chance, as on a sheet of a few rows (fitted on too, it cost held-out keys and fixed none: 2026-11-30).
MEASURED = (*READINGS, "few")
FEW_ROWS = 8
