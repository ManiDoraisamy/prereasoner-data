"""The export of knowledgebase."words" the head's columns and the word vectors are built from: one JSON line a row
(id, surface, canonical, type, qid, norm), in the order of id, gzipped. ``norm`` is the row's stored key, which the
serving lookup reads the word's rows by (engine/kb_columns.py ``norms``): a row's stored key need not be what today's
normalizer makes of its surface ('Charite' is stored as 'charit'). A read of the knowledgebase the engine is
configured for (engine/config.py KB_PG_*), as one COPY; it writes nothing there.

usage: python -X utf8 -m training.kb_tables.export OUT.jsonl.gz"""
from __future__ import annotations

import csv
import gzip
import io
import json
import sys
import tempfile
from pathlib import Path


def main(argv: list[str]) -> int:
    from engine.pg import _pg
    out = Path(argv[0])
    connection = _pg()
    try:
        connection.set_session(readonly=True)
        with tempfile.TemporaryFile(mode="w+b") as raw:
            connection.cursor().copy_expert(
                'COPY (SELECT id, surface, canonical, type, qid, norm FROM knowledgebase."words" ORDER BY id) '
                "TO STDOUT WITH (FORMAT csv)", raw)
            raw.seek(0)
            count = 0
            with gzip.open(out, "wt", encoding="utf-8", newline="\n") as target:
                for word_id, surface, canonical, kind, qid, norm in csv.reader(io.TextIOWrapper(raw, encoding="utf-8")):
                    target.write(json.dumps({"id": int(word_id), "surface": surface or None, "canonical": canonical or None,
                                             "type": kind, "qid": qid or None, "norm": norm or None},
                                            ensure_ascii=False) + "\n")
                    count += 1
    finally:
        connection.close()
    print(f"{count} words written to {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
