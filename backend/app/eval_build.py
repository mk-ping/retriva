"""Builds the FIXED evaluation benchmark. Run once, then reuse it for every experiment.
    python eval_build.py --kb eval --n 60 --unanswerable 20
Stopped by a rate limit? Run the same command again: it resumes. Use --rebuild to start over."""
import argparse
import json
import os
import random
import re
import sys
import time
from collections import defaultdict
from datetime import datetime

from langchain_groq import ChatGroq

from config import GROQ_API_KEY, GROQ_MODEL, CHUNK_SIZE
from database import SessionLocal, KnowledgeBase
import vectorstore

OUT = "eval_benchmark.json"
STYLES = ["natural", "specific"]
PROMPTS = {
    "natural": "Write ONE question a real person might ask whose answer is in the passage below. Use everyday words and avoid copying the passage's distinctive terms.",
    "specific": "Write ONE specific factual question that the passage below answers.",
}
RULES = " The question must make sense on its own: never mention 'the passage', 'the text', 'the document' or 'the author'. Output only the question.\n\nPassage:\n"
BAD = re.compile(r"\b(passage|excerpt|the text|the document|the author)\b", re.I)
STOP = set("the a an and or of to in on for is are was were be this that it as at by with from what which who how do does did".split())


def words(t):
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in STOP and len(w) > 2}


def make_question(llm, style, text):
    for _ in range(3):
        try:
            q = llm.invoke(PROMPTS[style] + RULES + text[:1200]).content.strip().strip('"').strip()
        except Exception as e:
            print("\n  rate limit or error, waiting 25s:", str(e)[:70])
            time.sleep(25)
            continue
        if 10 < len(q) < 250 and not BAD.search(q):
            return q
    return None


def round_robin(groups, rng, count):
    pools = {k: rng.sample(v, len(v)) for k, v in sorted(groups.items())}
    picks = []
    while len(picks) < count and any(pools.values()):
        for k in sorted(pools):
            if pools[k] and len(picks) < count:
                picks.append(pools[k].pop())
    return picks


def save(meta, cases):
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "cases": cases}, f, indent=2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True, help="knowledge base name or id")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--unanswerable", type=int, default=20)
    ap.add_argument("--holdout", type=int, default=2, help="documents removed from the search to make unanswerable questions")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args()

    with SessionLocal() as db:
        kb = db.query(KnowledgeBase).filter((KnowledgeBase.name == a.kb) | (KnowledgeBase.id == a.kb)).first()
        if not kb:
            sys.exit("Knowledge base not found. Use its exact name (or id).")
        kb_id, kb_name = kb.id, kb.name

    strip = getattr(vectorstore, "_strip_title", lambda s: s)
    data = vectorstore._get_store(kb_id)._collection.get(include=["documents", "metadatas"])
    min_len = min(300, int(CHUNK_SIZE * 0.4))
    by_doc, names = defaultdict(list), {}
    for d, m in zip(data["documents"], data["metadatas"]):
        names[m["doc_id"]] = m["filename"]
        text = strip(d)
        if len(text) >= min_len:
            by_doc[m["doc_id"]].append({"text": text, "doc_id": m["doc_id"], "filename": m["filename"],
                                        "chunk_index": m["chunk_index"], "page": m.get("page")})
    print(f"{len(names)} documents, {sum(len(v) for v in by_doc.values())} usable passages")
    for did, nm in names.items():
        print(f"   {nm}: {len(by_doc.get(did, []))} passages")
    if len(by_doc) < 4:
        sys.exit("Need at least 4 documents with real text in this knowledge base.")

    rng = random.Random(a.seed)
    ids = sorted(by_doc)
    held = set(rng.sample(ids, max(1, min(a.holdout, len(ids) // 3))))
    corpus_ids = sorted(set(names) - held)
    ans = round_robin({d: by_doc[d] for d in ids if d not in held}, rng, a.n)
    unans = round_robin({d: by_doc[d] for d in held}, rng, a.unanswerable)
    jobs = [("answerable", p) for p in ans] + [("unanswerable", p) for p in unans]

    meta = {"kb_id": kb_id, "kb_name": kb_name, "seed": a.seed, "chunk_size": CHUNK_SIZE,
            "created": datetime.utcnow().isoformat(), "corpus_doc_ids": corpus_ids,
            "held_out": [{"doc_id": d, "filename": names[d]} for d in sorted(held)]}
    cases = []
    if os.path.exists(OUT) and not a.rebuild:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
        if old["meta"]["kb_id"] != kb_id or sorted(old["meta"]["corpus_doc_ids"]) != corpus_ids:
            sys.exit("eval_benchmark.json was built for different documents. Use --rebuild to start over.")
        meta, cases = old["meta"], old["cases"]

    done = {(c["type"], c["doc_id"], c["chunk_index"]) for c in cases}
    todo = [(t, p) for t, p in jobs if (t, p["doc_id"], p["chunk_index"]) not in done]
    print(f"{len(cases)} cases already saved, {len(todo)} to generate")
    llm = ChatGroq(model=GROQ_MODEL, api_key=GROQ_API_KEY, temperature=0.3, max_retries=3)
    for i, (typ, p) in enumerate(todo, 1):
        style = STYLES[len(cases) % 2]
        q = make_question(llm, style, p["text"])
        if q:
            qw = words(q)
            cases.append({"type": typ, "style": style, "question": q, "doc_id": p["doc_id"],
                          "filename": p["filename"], "chunk_index": p["chunk_index"], "page": p["page"],
                          "overlap": round(len(qw & words(p["text"])) / max(1, len(qw)), 2)})
            save(meta, cases)
        print(f"  {i}/{len(todo)}", end="\r")
        time.sleep(4.5)   # stays under Groq's free-tier tokens-per-minute limit

    n_a = sum(c["type"] == "answerable" for c in cases)
    print(f"\nSaved {len(cases)} cases to {OUT}: {n_a} answerable, {len(cases) - n_a} unanswerable.")
    print("Held-out documents (removed from the search for the unanswerable test):")
    for h in meta["held_out"]:
        print("   ", h["filename"])


main()