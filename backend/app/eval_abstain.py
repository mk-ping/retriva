"""Picks the abstention threshold on DEV questions only, then reports it on TEST questions."""
import json
import sys

import numpy as np

import vectorstore

vectorstore.ABSTAIN_MIN = 0.0   # measure raw scores with the gate off
b = json.load(open("eval_benchmark.json", encoding="utf-8"))
kb, corpus, cases = b["meta"]["kb_id"], b["meta"]["corpus_doc_ids"], b["cases"]
if not all("split" in c for c in cases):
    sys.exit("Run eval_split.py first.")

for c in cases:
    hits = vectorstore.query(kb, c["question"], doc_ids=corpus, rerank=False)
    c["top"] = max((h["score"] for h in hits), default=0.0)


def rates(split, t):
    a = [c["top"] for c in cases if c["type"] == "answerable" and c["split"] == split]
    u = [c["top"] for c in cases if c["type"] == "unanswerable" and c["split"] == split]
    return np.mean([x >= t for x in a]), np.mean([x < t for x in u]), len(a), len(u)


out = []
def P(s=""):
    out.append(s); print(s)

grid = [round(x, 2) for x in np.arange(0.20, 0.66, 0.02)]
P("| Threshold | DEV answers kept | DEV unanswerable refused | Balanced |")
P("|---|---|---|---|")
best = (-1, None)
for t in grid:
    ak, ur, _, _ = rates("dev", t)
    bal = (ak + ur) / 2
    P(f"| {t:.2f} | {ak:.2f} | {ur:.2f} | {bal:.2f} |")
    if bal > best[0] + 1e-9:   # strictly better only, so ties keep the lower threshold
        best = (bal, t)

t = best[1]
ak, ur, na, nu = rates("test", t)
P(f"\nChosen on dev: ABSTAIN_MIN={t:.2f}")
P(f"TEST (n={na} answerable, {nu} unanswerable): answers kept {ak:.2f}, unanswerable refused {ur:.2f}")
P("Test uses questions the threshold was never tuned on. With about 10 unanswerable questions, one question moves the rate by 10 points.")
open("eval_abstain.md", "w", encoding="utf-8").write("\n".join(out) + "\n")