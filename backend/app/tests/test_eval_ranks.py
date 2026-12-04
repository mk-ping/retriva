from eval_run import ranks


def test_ranks_exact_and_neighbour():
    hits = [{"doc_id": "d", "chunk_index": 5}, {"doc_id": "x", "chunk_index": 3}, {"doc_id": "d", "chunk_index": 3}]
    assert ranks(hits, {"doc_id": "d", "chunk_index": 3}) == (3, 3, 1)
    assert ranks([{"doc_id": "d", "chunk_index": 4}], {"doc_id": "d", "chunk_index": 3}) == (None, 1, 1)