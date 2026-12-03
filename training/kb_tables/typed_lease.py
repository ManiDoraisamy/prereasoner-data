"""The GPU lease of one typed column head (training/kb_tables/typed_head.py), through training/readers/lease.py's one
lease loop: the experiment's built columns go up (a few MB), the pod encodes every text with bge-m3 in fp32 and fits
there, and the fitted sigmoids and the evaluation texts' scores come back (training/kb_tables/data/experiments/<id>/out).
Only columns the audit has passed are leased (training/kb_tables/typed_audit.py: EXP/audit.json, of these very rows).
The pod reads bge-m3 from the hub at its pinned revision (engine/named/backbone.py), with a torch new enough to load it.

usage: python -m training.kb_tables.typed_lease --experiment kbcols-<date> [--minutes 90] [--dry-run]"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
from pathlib import Path

from training.kb_tables.typed_head import INPUTS
from training.readers.lease import ALLOC, CUDA_CHECK, LARGE_GPUS, lease

ROOT = Path(__file__).resolve().parents[2]
EXPERIMENTS = ROOT / "training" / "kb_tables" / "data" / "experiments"
CODE = ("engine/__init__.py", "engine/named/__init__.py", "engine/named/backbone.py", "engine/type_order.py",
        "training/__init__.py", "training/kb_tables/__init__.py", "training/kb_tables/cuts.py",
        "training/kb_tables/typed_head.py")
PIP = "pip install -q 'torch>=2.6' 'transformers>=4.44,<5' 2>&1 | tail -1"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment", required=True)
    parser.add_argument("--minutes", type=int, default=90)
    parser.add_argument("--max-hourly-cost", type=float, default=1.0)
    parser.add_argument("--clouds", default="SECURE,COMMUNITY")
    parser.add_argument("--gpus", default="")
    parser.add_argument("--image", default="")
    parser.add_argument("--cuda", default="")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--hidden", type=int, default=0, help="the hidden layer's units (training/kb_tables/typed_head.py)")
    args = parser.parse_args(argv)
    experiment = EXPERIMENTS / args.experiment
    audit = experiment / "audit.json"                    # no lease of columns the audit has not passed as they are
    passed = json.loads(audit.read_text(encoding="utf-8")) if audit.exists() else {}
    if not passed.get("ok") or passed.get("rows_sha256") != hashlib.sha256((experiment / "rows.jsonl.gz").read_bytes()).hexdigest():
        print(f"{args.experiment}: python -m training.kb_tables.typed_audit has not passed these rows; no lease", file=sys.stderr)
        return 2
    archive = experiment / "inputs.tar"
    with tarfile.open(archive, "w") as sink:
        for name in INPUTS:
            sink.add(experiment / name, arcname=f"exp/{name}")
    remote = (f"cd /workspace && mkdir -p out && tar -xf inputs.tar && {PIP}; {CUDA_CHECK}; "
              f"{ALLOC} NAMED_BACKBONE_ONLINE=1 python -m training.kb_tables.typed_head exp out "
              f"{f'--hidden {args.hidden} ' if args.hidden else ''}"
              f"> out/fit.log 2>&1 || {{ tail -20 out/fit.log; exit 4; }}; tail -3 out/fit.log; ls -la out")
    return lease(args, "kbcols", remote, [(str(archive), "/workspace/inputs.tar")], LARGE_GPUS, code=list(CODE),
                 experiments=EXPERIMENTS, state="runpod_kbcols")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
