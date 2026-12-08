"""The key head (engine/relations.py): which column of one table holds keys of another's rows. The one writer of
engine/data/key_head.json.

0. ``sheets``: the corpus of real workbooks as the web upload sends them, and the test workbooks no fit reads
   (data/inputs/sheets_train.json.gz, freshdev_sheets.json.gz). A workbook declares no key: of these a pair is a label
   only where two judges read it (training/keys/features.py UNDECLARED).
1. ``features``: every candidate key of Spider's and BIRD's training databases and of the workbooks (data/inputs/, the
   archive groups ``keys``, ``keys-20261203`` and ``keys-20261204``), in each reading (``READINGS``: as the database has it; its key values written another way; and its key
   headers neutral too), its features as engine/relations.py key_pairs computes them for a served
   request, with each candidate child header's vector. A key is true when its database declares it or two judges
   both call it real (data/inputs/judge/: the undeclared pairs that look like keys, of both corpora and both halves).
   Text cells read by meaning take their bge-m3 vectors from a store (data/<experiment>/vectors.npz) the step fills
   as it needs.
2. ``fit``: the header reading (a logistic reading of a child header's vector: does a column so headed refer to
   another table's rows) and gradient-boosted trees on the fitted half (half of Spider's and of BIRD's databases, by a
   hash of the database's name), scored on the held-out halves; both written as engine/relations.py KeyHead reads
   them, with each of five folds' head fitted without that fold's databases.
3. ``measure``: the detector as served (the head, then the Decisions API with the value check) on the held-out halves,
   in MEASURED, and on the test workbooks, the API's answers recorded by body. ``--calibrate`` sets the head's two
   thresholds (the one at which it takes a key alone, and engine/relations.py ASK_FLOOR, the one from which the API is
   asked) on a third split: the fitted half, each database read through the head of its own fold.
4. ``audit``: the labels the fit read, before any promotion: no fitted candidate the fit itself holds a key is left
   labelled none without two judges having read it, and no judged pair is half judged.
5. ``promote``: the fitted head into engine/data/key_head.json, pinned in engine/data/weights_manifest.json; it refuses
   a head whose labels' audit has not passed.

Every step writes under training/keys/data/ (gitignored) until ``promote``."""

READINGS = ("clean", "values", "headers")
# ``measure`` reads two more. "few": every table cut to its first FEW_ROWS rows, where a few small numbers fall inside
# another table's ids by chance, as on a sheet of a few rows. "named": each declared key written by the parent's name
# column (training/keys/features.py named), the shape of a sheet's key, which no database of the corpora writes: the
# head of 2026-12-03 gives the demo's orders.customer -> customers.name 0.14 and finds it only through the Decisions
# API. Fitted on too, neither was kept: "few" alone cost held-out keys and fixed none (2026-11-30); "named" raised
# that key to 0.98 and lost the 8-row reading, and with both the head found 27 more keys by name and 16 fewer of the
# others, and answered two fewer of the 34 served workbook questions (2026-12-04, experiments k9 and k10).
MEASURED = (*READINGS, "few", "named")
FEW_ROWS = 8
