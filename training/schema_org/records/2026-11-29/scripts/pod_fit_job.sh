#!/usr/bin/env bash
# One GPU lease: the official Schema.org job at COMMIT on a candidate corpus and its manifest (single-precision
# embeddings, the solved head, class calibration), then every score read on the pod; only the candidate and the
# reports come back.
# usage: bash job.sh COMMIT RUNNER_IMAGE     (inputs under /workspace/in, results under /workspace/out)
set -euo pipefail
commit="$1"; image="$2"
in=/workspace/in; out=/workspace/out; work=/workspace/work
mkdir -p "$out" "$work"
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
python "$in/embed_extra.py" "$cache" "$work/extra.npz" "$in/real_texts.jsonl" "$in/training_texts.jsonl" "$in/probe_texts.json" "$work/released.jsonl"
flags="--cache $cache --cache $work/extra.npz"
heads="--head released=$work/released_head --head candidate=$work/candidate"
score() { local name="$1"; shift; "$@" > "$out/$name.txt" 2>&1 || echo "FAILED: $name (see $name.txt)"; }
score on_its_test python -m training.schema_org.evaluate --corpus "$work/corpus.jsonl" --seen "$work/released.jsonl" $flags $heads --out "$out/on_its_test.json"
score on_released_test python -m training.schema_org.evaluate --corpus "$work/released.jsonl" --seen "$work/corpus.jsonl" $flags $heads --out "$out/on_released_test.json"
score fires_dev python -m training.schema_org.real_sheets fires --texts "$in/real_texts.jsonl" $flags $heads --out "$out/fires_dev"
score fires_training python -m training.schema_org.real_sheets fires --texts "$in/training_texts.jsonl" $flags $heads --out "$out/fires_training"
score probes python "$in/probe_pod.py" "$in/probe_texts.json" "$work/extra.npz" "released=$work/released_head" "candidate=$work/candidate"
python -c "import torch; print(torch.__version__, torch.cuda.get_device_name(0))" > "$out/runtime.txt"
tail -3 "$out/fires_dev.txt" "$out/probes.txt"
ls -la "$out" "$out/candidate"
