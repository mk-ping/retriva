"""Splits the fixed benchmark into dev (for tuning) and test (for reporting). Safe to re-run."""
import json
import random

b = json.load(open("eval_benchmark.json", encoding="utf-8"))
rng = random.Random(11)
for typ, frac in (("answerable", 2 / 3), ("unanswerable", 0.5)):
    idx = [i for i, c in enumerate(b["cases"]) if c["type"] == typ and "split" not in c]
    rng.shuffle(idx)
    cut = round(len(idx) * frac)
    for n, i in enumerate(idx):
        b["cases"][i]["split"] = "dev" if n < cut else "test"
json.dump(b, open("eval_benchmark.json", "w", encoding="utf-8"), indent=2)
for s in ("dev", "test"):
    for t in ("answerable", "unanswerable"):
        print(s, t, sum(c["type"] == t and c.get("split") == s for c in b["cases"]))