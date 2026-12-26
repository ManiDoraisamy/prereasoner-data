"""marks_with_facts.py FACTS_FILE MODULE [ARGS...]: one measurement module's main() with every mark the engine computes
kept beside the facts it read. engine.program.mark.MarkFormula.probability is wrapped, and each (mark, facts) pair is
written to FACTS_FILE, a JSON line each, when the run ends.

For an engine commit whose runs do not keep the facts (before 2026-12-25). The find set's marks of this review
(databench_find_marks.jsonl.gz) were made in a checkout of a3815cf7, whose calls are committed
(regress/sets/calls/ops-find-final-databench-train-engine-*.jsonl.gz), with no key set:

    PYTHONPATH=. python .../marks_with_facts.py facts.jsonl regress.run_public --run ops-facts --set databench-train

and each answer's facts are the pair whose mark is the answer's (no two answers of that run share a mark).

Refuses to start where a Decisions key or a Vertex project can be reached: the run is of recorded calls alone, a
call the records lack fails as it does where the deployment has no key, and nothing can be paid."""
import atexit
import importlib
import json
import sys
import threading


def main() -> int:
    target, module = sys.argv[1], sys.argv[2]
    sys.argv = [module, *sys.argv[3:]]
    from engine import config
    from engine.program import mark
    if config.decisions_key() or config.GOOGLE_CLOUD_PROJECT:
        raise SystemExit("a Decisions key or a Vertex project is set in this environment: this run is of recorded calls alone")
    lock, seen = threading.Lock(), []
    plain = mark.MarkFormula.probability

    def probability(self, features):
        p = plain(self, features)
        with lock:
            seen.append((p, {name: float(features[name]) for name in mark.FEATURES}))
        return p

    mark.MarkFormula.probability = probability

    def keep() -> None:
        with lock, open(target, "w", encoding="utf-8", newline="\n") as sink:
            for p, facts in seen:
                sink.write(json.dumps({"p": p, "facts": facts}) + "\n")
            print(f"{len(seen)} marks kept with their facts", flush=True)

    atexit.register(keep)
    return importlib.import_module(module).main() or 0


if __name__ == "__main__":
    sys.exit(main())
