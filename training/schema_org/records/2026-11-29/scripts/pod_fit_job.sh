#!/usr/bin/env bash
# One GPU lease on the round-two corpus: the official Schema.org job at COMMIT (single-precision embeddings, the
# solved head at the trainer's weight, class calibration), its held-out scores and probes, then the same fit at
# other weights of the ordinary tables (weighted_fit.py, a measurement). The candidate, the heads and the reports
# come back; the judged real-workbook fires are scored locally.
# usage: bash job.sh COMMIT RUNNER_IMAGE WEIGHT [WEIGHT ...]
set -euo pipefail
commit="$1"; image="$2"; shift 2
in=/workspace/in; out=/workspace/out; work=/workspace/work
mkdir -p "$out/heads" "$work/heads"
cd /workspace
rm -rf repo
git init --quiet repo
cd repo
git remote add origin https://github.com/ManiDoraisamy/prereasoner-data.git
git fetch --quiet --depth 1 origin "$commit"
git checkout --quiet --detach FETCH_HEAD
test "$(git rev-parse HEAD)" = "$commit"
gunzip -c "$in/corpus.jsonl.gz" > "$work/corpus.jsonl"
gunzip -c "$in/released.jsonl.gz" > "$work/released.jsonl"
python -m training.tools.install_dependencies gpu
python "$in/fetch_bundle.py" "$work/qwen_lora" "$work/released_head"
bash training/tools/run_schema_training.sh "$commit" "$work/corpus.jsonl" "$work/qwen_lora" "$work/none.npz" "$work/candidate" "$image" "$in/manifest.json"
mkdir -p "$out/candidate"
for artifact in schema_property_head.pt schema_property_model.json schema_class_signatures.json schema_training_manifest.json; do
  cp "$work/candidate/$artifact" "$out/candidate/$artifact"
done
cache=training/schema_org/data/schema_embeddings.npz
python "$in/embed_extra.py" "$cache" "$work/extra.npz" "$work/released.jsonl"
flags="--cache $cache --cache $work/extra.npz"
heads="--head released=$work/released_head --head candidate=$work/candidate"
score() { local name="$1"; shift; "$@" > "$out/$name.txt" 2>&1 || echo "FAILED: $name (see $name.txt)"; }
score on_its_test python -m training.schema_org.evaluate --corpus "$work/corpus.jsonl" --seen "$work/released.jsonl" $flags $heads --out "$out/on_its_test.json"
score on_released_test python -m training.schema_org.evaluate --corpus "$work/released.jsonl" --seen "$work/corpus.jsonl" $flags $heads --out "$out/on_released_test.json"
grid=""
for weight in "$@"; do
  python "$in/weighted_fit.py" "$work/corpus.jsonl" "$work/heads/weight_$weight" "$weight" "$cache" > "$out/fit_weight_$weight.txt" 2>&1 || { echo "FAILED: fit at weight $weight"; tail -5 "$out/fit_weight_$weight.txt"; continue; }
  tail -1 "$out/fit_weight_$weight.txt"
  mkdir -p "$out/heads/weight_$weight"
  cp "$work/heads/weight_$weight/"* "$out/heads/weight_$weight/"
  grid="$grid --head weight_$weight=$work/heads/weight_$weight"
done
score grid_on_its_test python -m training.schema_org.evaluate --corpus "$work/corpus.jsonl" --cache "$cache" --head "candidate=$work/candidate" $grid --out "$out/grid_on_its_test.json"
python -c "import torch; print(torch.__version__, torch.cuda.get_device_name(0))" > "$out/runtime.txt"
ls -la "$out" "$out/candidate"
