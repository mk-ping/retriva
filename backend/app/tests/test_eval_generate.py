def test_json_and_abstain_helpers():
    import eval_generate as g
    assert g.as_json('noise {"total": 3, "supported": 2} more') == {"total": 3, "supported": 2}
    assert g.as_json("no json here") is None
    assert g.ABST.search("The documents do not mention this.") or g.ABST.search("I couldn't find this")
    assert not g.ABST.search("BERT uses 12 layers.")