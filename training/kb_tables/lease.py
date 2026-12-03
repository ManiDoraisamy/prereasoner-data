"""The GPU lease of one value-level types candidate (training/kb_tables/dims.py fit), through training/readers/lease.py's
one lease loop: the experiment's assembled inputs go up (a few MB), the pod encodes every text with bge-m3 in fp32 and
fits there, and only the fitted sigmoids and the evaluation texts' scores come back (training/kb_tables/data/
experiments/<id>/out). The pod reads bge-m3 from the hub at its pinned revision (engine/named/backbone.py), with a
torch new enough to load that revision's weights.

usage: python -m training.kb_tables.lease --experiment kbdims-<date> [--minutes 120] [--dry-run]"""
from __future__ import annotations

import argparse
import sys
import tarfile
from pathlib import Path

from training.readers.lease import ALLOC, CUDA_CHECK, LARGE_GPUS, lease

ROOT = Path(__file__).resolve().parents[2]
EXPERIMENTS = ROOT / "training" / "kb_tables" / "data" / "experiments"
INPUTS = ("order.json", "types.json", "hierarchy.json", "tests.json", "semtab.json", "dataset.jsonl.gz", "texts.jsonl.gz",
          "draws.jsonl", "lookups.jsonl")
CODE = ("engine/__init__.py", "engine/named/__init__.py", "engine/named/backbone.py", "training/__init__.py",
        "training/kb_tables/__init__.py", "training/kb_tables/dims.py")
PIP = "pip install -q 'torch>=2.6' 'transformers>=4.44,<5' 2>&1 | tail -1"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--experiment", required=True)
    parser.add_argument("--minutes", type=int, default=120)
    parser.add_argument("--max-hourly-cost", type=float, default=1.0)
    parser.add_argument("--clouds", default="SECURE,COMMUNITY")
    parser.add_argument("--gpus", default="")
    parser.add_argument("--image", default="")
    parser.add_argument("--cuda", default="")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    experiment = EXPERIMENTS / args.experiment
    archive = experiment / "inputs.tar"
    with tarfile.open(archive, "w") as sink:
        for name in INPUTS:
            sink.add(experiment / name, arcname=f"exp/{name}")
    remote = (f"cd /workspace && mkdir -p out && tar -xf inputs.tar && {PIP}; {CUDA_CHECK}; "
              f"{ALLOC} NAMED_BACKBONE_ONLINE=1 python -m training.kb_tables.dims fit exp out --device cuda "
              f"> out/fit.log 2>&1 || {{ tail -20 out/fit.log; exit 4; }}; tail -3 out/fit.log; ls -la out")
    return lease(args, "kbdims", remote, [(str(archive), "/workspace/inputs.tar")], LARGE_GPUS, code=list(CODE),
                 experiments=EXPERIMENTS, state="runpod_kbdims")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
