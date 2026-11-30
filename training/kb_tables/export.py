"""The export of knowledgebase."words" the head's columns and the word vectors are built from: one JSON line a row
(id, surface, canonical, type, qid), in the order of id, gzipped. A read of the knowledgebase the engine is
configured for (engine/config.py KB_PG_*); it writes nothing there.

usage: python -X utf8 -m training.kb_tables.export OUT.jsonl.gz"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    from engine.pg import _pg
    out = Path(argv[0])
    connection = _pg()
    try:
        connection.set_session(readonly=True)
        cursor = connection.cursor(name="words_export")
        cursor.itersize = 50_000
        cursor.execute('SELECT id, surface, canonical, type, qid FROM knowledgebase."words" ORDER BY id')
        count = 0
        with gzip.open(out, "wt", encoding="utf-8", newline="\n") as target:
            for word_id, surface, canonical, kind, qid in cursor:
                target.write(json.dumps({"id": word_id, "surface": surface, "canonical": canonical, "type": kind,
                                         "qid": qid}, ensure_ascii=False) + "\n")
                count += 1
    finally:
        connection.close()
    print(f"{count} words written to {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
