"""The promoted encoder adapter and the released property head from the public weight bundle, at the revision and
hashes the checked-out engine/data/weights_manifest.json pins.
usage (repository root): python fetch_bundle.py LORA_DIR RELEASED_HEAD_DIR"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

from huggingface_hub import hf_hub_download

lora, head = Path(sys.argv[1]), Path(sys.argv[2])
manifest = json.loads(Path("engine/data/weights_manifest.json").read_text(encoding="utf-8"))
for name, folder in (("qwen_lora/adapter_config.json", lora), ("qwen_lora/adapter_model.safetensors", lora),
                     ("schema_property_head.pt", head)):
    got = Path(hf_hub_download(repo_id=manifest["repository"], filename=name, revision=manifest["revision"]))
    if hashlib.sha256(got.read_bytes()).hexdigest() != manifest["files"][name]:
        raise SystemExit(f"{name} is not the file the manifest pins")
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(got, folder / Path(name).name)
shutil.copyfile("engine/data/schema_property_model.json", head / "schema_property_model.json")
print("fetched", manifest["repository"], manifest["revision"][:12])
