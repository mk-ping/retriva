"""Runs the fixed benchmark against each retrieval setup.
    python eval_run.py            (--no-rerank skips the reranker, --k 5 changes top-K)"""
import argparse
import json
import sys
import time

import numpy as np

import vectorstore


def ranks(hits, case):
    """exact = rank of the gold chunk; lenient = rank of the gold chunk or a neighbour; rel = relevant hits."""
    exact = lenient = None
    rel = 0
    for i, h in enumerate(hits, 1):
        if h["doc_id"] != case["doc_id"]:
            continue
        if h["chunk_index"] == case["chunk_index"] and exact is None:
            exact = i
        if abs(h["chunk_index"] - case["chunk_index"]) <= 1:
            rel += 1
            if lenient is None:
                lenient = i
    return exact, lenient, rel


def ci(vals, n_boot=2000, seed=0):
    v = np.array(vals, dtype=float)
    if len(v) == 0:
        return 0.0, 0.0, 0.0
    means = np.random.default_rng(seed).choice(v, size=(n_boot, len(v))).mean(axis=1)
    return float(v.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def fmt(vals):
    m, lo, hi = ci(vals)
    return f"{m:.2f} [{lo:.2f}-{hi:.2f}]"


def run_config(fn, cases, k):
    fn(cases[0]["question"])   # warm-up: loads the models so latency is not inflated
    rows = []
    for c in cases:
        t0 = time.perf_counter()
        hits = fn(c["question"])
        ms = (time.perf_counter() - t0) * 1000
        row = {"type": c["type"], "style": c["style"], "question": c["question"], "ms": ms,
               "top": hits[0]["score"] if hits else None, "n_hits": len(hits)}
        if c["type"] == "answerable":
            ex, le, rel = ranks(hits, c)
            row.update(recall_exact=float(ex is not None), recall_len=float(le is not None),
                       rr_exact=1 / ex if ex else 0.0, rr_len=1 / le if le else 0.0,
                       prec_len=rel / k, file=c["filename"])
        rows.append(row)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--no-rerank", action="store_true")
    ap.add_argument("--split", choices=["dev", "test"], default=None)
    a = ap.parse_args()
    try:
        with open("eval_benchmark.json", encoding="utf-8") as f:
            bench = json.load(f)
    except FileNotFoundError:
        sys.exit("Run eval_build.py first.")
    kb, corpus, cases, k = bench["meta"]["kb_id"], bench["meta"]["corpus_doc_ids"], bench["cases"], a.k
    cases = [c for c in cases if not a.split or c.get("split") == a.split]

    configs = {
        "Vector only": lambda q: vectorstore._vector_only_query(kb, q, top_k=k, doc_ids=corpus),
        "Hybrid": lambda q: vectorstore.query(kb, q, top_k=k, doc_ids=corpus, rerank=False),
    }
    if not a.no_rerank:
        configs["Hybrid + rerank"] = lambda q: vectorstore.query(kb, q, top_k=k, doc_ids=corpus, rerank=True)

    results = {}
    for name, fn in configs.items():
        print("running", name, "...", flush=True)
        results[name] = run_config(fn, cases, k)

    out = []

    def P(s=""):
        out.append(s)
        print(s)

    A = lambda rows: [r for r in rows if r["type"] == "answerable"]
    U = lambda rows: [r for r in rows if r["type"] == "unanswerable"]
    n_a, n_u = len(A(next(iter(results.values())))), len(U(next(iter(results.values()))))
    P(f"\n{n_a} answerable + {n_u} unanswerable questions, top {k}, fixed benchmark. "
      f"{len(corpus)} documents searched, {len(bench['meta']['held_out'])} held out. 95% bootstrap intervals in brackets.")
    P("Lenient = the gold passage or its neighbouring passage counts. Precision@k is capped at 0.6 for k=5 under this rule.\n")

    P("| Setup | Recall exact | Recall lenient | MRR exact | MRR lenient | Precision lenient | p50 ms | p95 ms |")
    P("|---|---|---|---|---|---|---|---|")
    for name, rows in results.items():
        a_ = A(rows)
        ms = [r["ms"] for r in rows]
        P(f"| {name} | {np.mean([r['recall_exact'] for r in a_]):.2f} | {fmt([r['recall_len'] for r in a_])} | "
          f"{np.mean([r['rr_exact'] for r in a_]):.2f} | {fmt([r['rr_len'] for r in a_])} | "
          f"{np.mean([r['prec_len'] for r in a_]):.2f} | {np.percentile(ms, 50):.0f} | {np.percentile(ms, 95):.0f} |")

    P("\nPaired differences on the same questions (positive = first setup is better):")
    pairs = [("Hybrid", "Vector only"), ("Hybrid + rerank", "Hybrid")]
    for x, y in pairs:
        if x in results and y in results:
            for key, label in (("recall_len", "recall lenient"), ("rr_len", "MRR lenient")):
                d = [p[key] - q[key] for p, q in zip(A(results[x]), A(results[y]))]
                m, lo, hi = ci(d)
                verdict = "clear difference" if (lo > 0 or hi < 0) else "within noise"
                P(f"- {x} vs {y}, {label}: {m:+.3f} [{lo:+.3f}, {hi:+.3f}] -> {verdict}")

    P("\nRecall lenient by question style (natural = everyday words, specific = closer to the passage wording):")
    P("| Setup | natural | specific |")
    P("|---|---|---|")
    for name, rows in results.items():
        cells = []
        for st in ("natural", "specific"):
            v = [r["recall_len"] for r in A(rows) if r["style"] == st]
            cells.append(f"{np.mean(v):.2f} (n={len(v)})" if v else "-")
        P(f"| {name} | {cells[0]} | {cells[1]} |")
    for st in ("natural", "specific"):
        ov = [c["overlap"] for c in cases if c["type"] == "answerable" and c["style"] == st]
        if ov:
            P(f"- Average share of question words found in its passage, {st}: {np.mean(ov):.2f}")

    P("\nUnanswerable questions (the answer is not in the searched documents):")
    P("| Setup | No-evidence rate (higher is better) | Median top score, answerable | Median top score, unanswerable |")
    P("|---|---|---|---|")
    for name, rows in results.items():
        ta = [r["top"] for r in A(rows) if r["top"] is not None]
        tu = [r["top"] for r in U(rows) if r["top"] is not None]
        P(f"| {name} | {np.mean([r['n_hits'] == 0 for r in U(rows)]):.2f} | "
          f"{np.median(ta) if ta else float('nan'):.2f} | {np.median(tu) if tu else float('nan'):.2f} |")
    P("No-evidence rate is how often retrieval returns nothing, which is what makes the app reply \"I couldn't find this\".")

    P("\nQuestions the Hybrid setup missed (lenient), to inspect by hand:")
    for r in [r for r in A(results["Hybrid"]) if r["recall_len"] == 0][:8]:
        P(f"- {r['question']}   (expected file: {r['file']})")

    with open("eval_results.md", "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    with open("eval_results.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print("\nSaved eval_results.md and eval_results.json")


if __name__ == "__main__":
    main()