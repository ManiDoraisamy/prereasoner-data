#!/usr/bin/env bash
# One GPU lease: embed texts with the promoted encoder, exactly as the Schema.org trainer embeds a corpus
# (training.schema_org.train_property_head._embeddings at COMMIT), and bring the fingerprinted cache back.
# usage: bash embed_job.sh COMMIT     (inputs under /workspace/in, the cache under /workspace/out)
set -euo pipefail
commit="$1"
in=/workspace/in
out=/workspace/out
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
mkdir -p engine/data/qwen_lora
cp -a "$in/qwen_lora/." engine/data/qwen_lora/
python "$in/embed_texts.py" "$in/texts.json" "$out/schema_embeddings.npz"
python -c "import torch; print(torch.__version__, torch.cuda.get_device_name(0))" > "$out/runtime.txt"
ls -la "$out"
