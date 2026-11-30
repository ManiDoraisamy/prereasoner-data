#!/usr/bin/env bash
# One GPU lease of training/kb_tables, run from a clone of the repository at COMMIT (training/readers/lease.py
# uploads IN_DIR to /workspace/in and downloads /workspace/out):
#   head            IN_DIR holds the head's four column files (training.kb_tables.head)
#   vectors PART    IN_DIR holds words.jsonl.gz, the export of knowledgebase."words"; PART is places or others
# usage: bash job.sh COMMIT head | bash job.sh COMMIT vectors places|others
set -euo pipefail
commit="$1"; step="$2"; part="${3:-}"
in=/workspace/in; out=/workspace/out
mkdir -p "$out"
cd /workspace
rm -rf repo
git init --quiet repo
cd repo
git remote add origin https://github.com/ManiDoraisamy/prereasoner-data.git
git fetch --quiet --depth 1 origin "$commit"
git checkout --quiet --detach FETCH_HEAD
test "$(git rev-parse HEAD)" = "$commit"
python -m training.tools.install_dependencies gpu
case "$step" in
  head) NAMED_BACKBONE_ONLINE=1 python -m training.kb_tables.head "$in" "$out" > "$out/head.txt" 2>&1 \
          || { echo "FAILED: head"; tail -30 "$out/head.txt"; } ;;
  vectors) NAMED_BACKBONE_ONLINE=1 python -m training.kb_tables.vectors encode "$in/words.jsonl.gz" "$out" "$part" \
          > "$out/vectors_$part.txt" 2>&1 || { echo "FAILED: vectors"; tail -30 "$out/vectors_$part.txt"; } ;;
  *) echo "unknown step $step"; exit 2 ;;
esac
python -c "import torch; print(torch.__version__, torch.cuda.get_device_name(0))" > "$out/runtime.txt"
ls -la "$out"
