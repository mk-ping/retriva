from database import SessionLocal, KnowledgeBase, Document, User
import vectorstore
with SessionLocal() as db:
    for kb in db.query(KnowledgeBase).all():
        owner = db.query(User).filter(User.id == kb.user_id).first()
        docs = db.query(Document).filter(Document.knowledge_base_id == kb.id).count()
        try:
            n = vectorstore._get_store(kb.id)._collection.count()
        except BaseException:
            n = "?"
        print(f"{kb.name!r:30} docs={docs:<3} passages={n:<5} owner={owner.email if owner else '-'}  id={kb.id}")
