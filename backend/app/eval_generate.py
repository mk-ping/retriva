"""End-to-end evaluation: answers, faithfulness, correctness, abstention, latency, cost.
    python eval_generate.py --split test
Resumes after a rate limit (results are cached in eval_gen_cache.json). Use --fresh to start over."""
import argparse
import json
import os
import re
import sys
import time

import numpy as np

import vectorstore
from config import RERANK, ABSTAIN_MIN
from eval_run import ci
from routers.chat import _llm, _prompt, _hits_to_documents, NO_CONTEXT_REPLY
from langchain_groq import ChatGroq
from config import GROQ_API_KEY, GROQ_MODEL

CACHE = "eval_gen_cache.json"
# list prices per million tokens: check the current numbers at console.groq.com/docs/pricing
IN_PRICE = float(os.getenv("INPUT_PRICE_PER_M", "0.075"))
OUT_PRICE = float(os.getenv("OUTPUT_PRICE_PER_M", "0.30"))
ABST = re.compile(r"couldn't find|could not find|not (?:contain|mention|provide|cover|specif)|no information|does not (?:say|specify|contain|mention|provide)|isn't (?:mentioned|covered)|is not (?:mentioned|covered|provided)", re.I)
judge = ChatGroq(model=GROQ_MODEL, api_key=GROQ_API_KEY, temperature=0.0, max_retries=2)


def call(llm, msgs):
    for _ in range(4):
        try:
            return llm.invoke(msgs)
        except Exception as e:
            print("\n  rate limit or error, waiting 25s:", str(e)[:60])
            time.sleep(25)
    return None


def tokens(resp):
    u = getattr(resp, "usage_metadata", None) or {}
    if u:
        return u.get("input_tokens", 0), u.get("output_tokens", 0)
    tu = (getattr(resp, "response_metadata", None) or {}).get("token_usage", {}) or {}
    return tu.get("prompt_tokens", 0), tu.get("completion_tokens", 0)


def as_json(text):
    m = re.search(r"\{.*?\}", text or "", re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except Exception:
        return None


def gold_text(col, c):
    got = col.get(ids=[f"{c['doc_id']}_{c['chunk_index']}"], include=["documents"])
    if not got["documents"]:
        return ""
    return getattr(vectorstore, "_strip_title", lambda s: s)(got["documents"][0])


def run_case(c, kb, corpus, col):
    q = c["question"]
    t0 = time.perf_counter()
    hits = vectorstore.query(kb, q, doc_ids=corpus)
    t_ret = (time.perf_counter() - t0) * 1000
    tin = tout = 0
    t_gen = 0.0
    context = ""
    if not hits:
        answer = NO_CONTEXT_REPLY
    else:
        context = "\n\n".join(d.page_content for d in _hits_to_documents(hits))
        t1 = time.perf_counter()
        resp = call(_llm, _prompt.invoke({"context": context, "history": [], "input": q}))
        t_gen = (time.perf_counter() - t1) * 1000
        if resp is None:
            return None
        answer = resp.content
        tin, tout = tokens(resp)
    row = {"type": c["type"], "split": c.get("split"), "question": q, "answer": answer,
           "abstained": (not hits) or bool(ABST.search(answer)),
           "t_ret": t_ret, "t_gen": t_gen, "tin": tin, "tout": tout,
           "faith": None, "correct": None, "used_llm": bool(hits)}
    if c["type"] == "answerable" and not row["abstained"]:
        ref = call(judge, "Answer the question using only the passage, in one or two sentences.\n\nPassage:\n"
                   + gold_text(col, c)[:1500] + "\n\nQuestion: " + q)
        f = call(judge, "You check whether an answer is supported by passages. Count the distinct factual claims in the "
                 "ANSWER (ignore citation markers like [1]) and how many of them are directly supported by the PASSAGES. "
                 "Output only JSON: {\"total\": N, \"supported\": M}\n\nPASSAGES:\n" + context[:6000] + "\n\nANSWER:\n" + answer)
        j = as_json(f.content if f else "")
        if j and j.get("total"):
            row["faith"] = min(1.0, j["supported"] / j["total"])
        if ref:
            v = call(judge, "Compare ANSWER to REFERENCE for the QUESTION. correct = same key facts; partial = some of them or "
                     "one wrong detail; incorrect = missing or contradicting. Output only JSON: "
                     "{\"verdict\": \"correct\" or \"partial\" or \"incorrect\"}\n\nQUESTION: " + q
                     + "\n\nREFERENCE: " + ref.content + "\n\nANSWER: " + answer)
            j = as_json(v.content if v else "")
            if j:
                row["correct"] = {"correct": 1.0, "partial": 0.5, "incorrect": 0.0}.get(str(j.get("verdict")).lower())
    elif c["type"] == "answerable":
        row["correct"] = 0.0   # wrongly refused to answer
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "test", "all"], default="test")
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args()
    bench = json.load(open("eval_benchmark.json", encoding="utf-8"))
    kb, corpus = bench["meta"]["kb_id"], bench["meta"]["corpus_doc_ids"]
    cases = [c for c in bench["cases"] if a.split == "all" or c.get("split") == a.split]
    if not cases:
        sys.exit("No cases for that split. Run eval_split.py first.")
    cache = {} if a.fresh or not os.path.exists(CACHE) else json.load(open(CACHE, encoding="utf-8"))
    col = vectorstore._get_store(kb)._collection
    vectorstore.query(kb, cases[0]["question"], doc_ids=corpus)   # warm-up
    print(f"{len(cases)} cases, rerank={RERANK}, abstain gate={ABSTAIN_MIN}")
    for i, c in enumerate(cases, 1):
        if c["question"] in cache:
            continue
        row = run_case(c, kb, corpus, col)
        if row:
            cache[c["question"]] = row
            json.dump(cache, open(CACHE, "w", encoding="utf-8"))
        print(f"  {i}/{len(cases)}", end="\r")
        time.sleep(35 if row and row["used_llm"] else 0)   # keeps under Groq's free-tier tokens-per-minute limit
    rows = [cache[c["question"]] for c in cases if c["question"] in cache]
    A = [r for r in rows if r["type"] == "answerable"]
    U = [r for r in rows if r["type"] == "unanswerable"]
    out = []

    def P(s=""):
        out.append(s)
        print(s)

    def stat(vals):
        vals = [v for v in vals if v is not None]
        if not vals:
            return "n/a"
        m, lo, hi = ci(vals)
        return f"{m:.2f} [{lo:.2f}-{hi:.2f}] (n={len(vals)})"

    P(f"\nEnd-to-end, {len(A)} answerable + {len(U)} unanswerable, rerank={RERANK}, abstain gate={ABSTAIN_MIN}")
    P(f"- Faithfulness (answered questions): {stat([r['faith'] for r in A])}")
    P(f"- Answer correctness (wrong refusals count as 0): {stat([r['correct'] for r in A])}")
    P(f"- Wrongly refused answerable questions: {np.mean([r['abstained'] for r in A]):.2f}")
    P(f"- Correctly refused unanswerable questions: {np.mean([r['abstained'] for r in U]) if U else float('nan'):.2f}")
    tot = [r["t_ret"] + r["t_gen"] for r in rows]
    P(f"- Latency ms, retrieval p50/p95: {np.percentile([r['t_ret'] for r in rows], 50):.0f} / {np.percentile([r['t_ret'] for r in rows], 95):.0f}")
    P(f"- Latency ms, end to end p50/p95: {np.percentile(tot, 50):.0f} / {np.percentile(tot, 95):.0f}")
    used = [r for r in rows if r["used_llm"]]
    if used:
        ti, to = np.mean([r["tin"] for r in used]), np.mean([r["tout"] for r in used])
        cost = ti * IN_PRICE / 1e6 + to * OUT_PRICE / 1e6
        P(f"- Tokens per answered query: {ti:.0f} in, {to:.0f} out")
        P(f"- Estimated cost per query: ${cost:.5f} (${cost * 1000:.2f} per 1000 queries) at ${IN_PRICE}/M in, ${OUT_PRICE}/M out. Real cost on the free tier is $0.")
    P("\nUnanswerable questions the app still answered (read these by hand):")
    for r in [r for r in U if not r["abstained"]][:6]:
        P(f"- Q: {r['question']}\n    A: {r['answer'][:220]}")
    open("eval_generate.md", "w", encoding="utf-8").write("\n".join(out) + "\n")
    print("\nSaved eval_generate.md")


if __name__ == "__main__":
    main()