from tests.test_doc_filter import FakeEmb


def test_gate_returns_nothing_when_match_is_weak(monkeypatch):
    import vectorstore
    monkeypatch.setattr(vectorstore, "_embeddings", FakeEmb())
    vectorstore._store_cache.clear()
    kb = "gatetest0001"
    vectorstore.add_chunks(kb, "d1", "a.txt", [{"text": "cats purr softly and sleep all day", "page": None}])
    monkeypatch.setattr(vectorstore, "ABSTAIN_MIN", 0.0)
    assert vectorstore.query(kb, "cats") != []
    monkeypatch.setattr(vectorstore, "ABSTAIN_MIN", 0.999)
    assert vectorstore.query(kb, "cats") == []
    vectorstore.delete_collection(kb)