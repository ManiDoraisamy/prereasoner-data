"""The Decisions path's stock reading parts: the closed heads, the stock text encoder, a table's targets, the reading the
program path carries, and the engine's prior candidate order.

names.py     the closed heads
backbone.py  the stock text encoder, bge-m3 at a pinned revision
units.py     a table's targets: what a question's words can link to, in an order that does not depend on the sheet's
reader.py    a question's reading: the decoder's coordinates and the closed heads' probabilities
chooser.py   the prior candidate order: a linear score over named evidence

Encoder only, float32, deterministic: scores are rounded before anything compares them.
"""
