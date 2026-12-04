"""Loads PDFs from eval_docs/ straight into a knowledge base, using the app's own processing code."""
import hashlib, os, shutil, sys
from database import SessionLocal, KnowledgeBase, Document
from config import UPLOAD_DIR
from routers.knowledge_bases import _process_document

KB_ID = sys.argv[1]
with SessionLocal() as db:
    kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == KB_ID).first()
    if not kb:
        sys.exit("Knowledge base id not found.")
    files = sorted(f for f in os.listdir("eval_docs") if f.lower().endswith(".pdf"))
    print(f"loading {len(files)} files into '{kb.name}'")
    for name in files:
        path = os.path.join("eval_docs", name)
        data = open(path, "rb").read()
        h = hashlib.sha256(data).hexdigest()
        if db.query(Document).filter(Document.knowledge_base_id == kb.id, Document.file_hash == h).first():
            print("  skip (already there):", name)
            continue
        doc = Document(knowledge_base_id=kb.id, filename=name, file_type=".pdf",
                       file_size_bytes=len(data), file_hash=h, status="processing")
        db.add(doc); db.commit(); db.refresh(doc)
        dest_dir = os.path.join(UPLOAD_DIR, kb.id)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, doc.id + ".pdf")
        shutil.copyfile(path, dest)
        print("  processing", name, "...", flush=True)
        _process_document(doc.id, kb.id, dest, ".pdf")
        db.refresh(doc)
        print("   ->", doc.status, doc.chunk_count, "passages", doc.error_message or "")
