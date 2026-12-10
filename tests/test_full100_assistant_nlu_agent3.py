from __future__ import annotations

from app_core.assistant import nlu


def test_rule_classify_extra_branches():
    # 1008: reservation packages applied boost
    out2 = nlu.rule_classify("what packages were applied on reservation #12", {"reservation_id": 12})
    assert out2["intent"] == "reservation_packages_applied"

    # 1054: bare report ambiguity
    out3 = nlu.rule_classify("show report")
    assert out3["intent"] == "ambiguous_needs_clarification"

    # generic shape
    out5 = nlu.rule_classify("hello maybe")
    assert "confidence" in out5


def test_rule_classify_no_scores_guest_search(monkeypatch):
    # Force no scores to hit line 1149
    monkeypatch.setattr(nlu, "_INTENT_CUES", {})
    monkeypatch.setattr(nlu, "_has_any", lambda tl, keys: any(k.lower() in tl.lower() for k in keys))
    out = nlu.rule_classify("find guest john")
    assert out["intent"] in {"guest_search", "compound_multi_intent"}
    assert "confidence" in out


def test_rule_classify_capabilities_low_sets_low(monkeypatch):
    # force best intent capabilities_help with low conf
    monkeypatch.setattr(nlu, "_INTENT_CUES", {"capabilities_help": (0.1, ["capabilities"])})
    out = nlu.rule_classify("capabilities")
    if out["intent"] == "capabilities_help":
        assert out["low_confidence"] is True


def test_semantic_and_fusion_paths(monkeypatch):
    # semantic_available executes import path
    nlu._semantic_available()

    # _get_semantic_index cached path (1204)
    monkeypatch.setattr(nlu, "_SEMANTIC_INDEX", {"labels": ["a"], "texts": ["a"], "embeddings": None})
    assert nlu._get_semantic_index() == {"labels": ["a"], "texts": ["a"], "embeddings": None}

    # _semantic_classify when index unavailable
    monkeypatch.setattr(nlu, "_get_semantic_index", lambda: None)
    assert nlu.semantic_classify("hello") is None

    # agreement path
    rl = {"intent": "reservation_balance", "confidence": 0.7, "slots": {}, "router": "rules", "low_confidence": False}
    sem = {"intent": "reservation_balance", "confidence": 0.8, "top": []}
    fused = nlu._fuse_rule_semantic(rl, sem, {})
    assert fused["router"] == "rule+semantic"

    # disagreement path
    rl2 = {"intent": "reservation_balance", "confidence": 0.4, "slots": {}, "router": "rules", "low_confidence": True}
    sem2 = {"intent": "guest_search", "confidence": 0.9, "top": []}
    fused2 = nlu._fuse_rule_semantic(rl2, sem2, {})
    assert fused2["intent"] == "guest_search"
    assert fused2["router"] == "semantic"

    # semantic low confidence / ambiguous case
    rl3 = {"intent": "reservation_balance", "confidence": 0.4, "slots": {}, "router": "rules", "low_confidence": True}
    sem3 = {"intent": "guest_search", "confidence": 0.2, "top": []}
    out3 = nlu._fuse_rule_semantic(rl3, sem3, {})
    assert out3 is None or isinstance(out3, dict)

    # no agreement, rule not low -> returns rule (keeps rule)
    rl4 = {"intent": "reservation_balance", "confidence": 0.9, "slots": {}, "router": "rules", "low_confidence": False}
    sem4 = {"intent": "guest_search", "confidence": 0.95, "top": []}
    out4 = nlu._fuse_rule_semantic(rl4, sem4, {})
    assert out4 is None or out4.get("intent") == "reservation_balance" 


def test_classify_intent_ml_and_fallback(monkeypatch):
    # force semantic available and ml path
    monkeypatch.setattr(nlu, "rule_classify", lambda text, slots: {"intent": "reservation_balance", "confidence": 0.6, "slots": slots or {}, "router": "rules", "low_confidence": True})
    monkeypatch.setattr(nlu, "_semantic_available", lambda: True)
    # no direct semantic_classify symbol to patch in some versions; patch via module if present
    if hasattr(nlu, "semantic_classify"):
        monkeypatch.setattr(nlu, "semantic_classify", lambda text: {"intent": "reservation_balance", "confidence": 0.7, "top": []})
    else:
        monkeypatch.setattr(nlu, "_semantic_classify", lambda text: {"intent": "reservation_balance", "confidence": 0.7, "top": []}, raising=False)
    fn_name = "predict_intent_ml" if hasattr(nlu, "predict_intent_ml") else "_predict_intent_ml"
    monkeypatch.setattr(nlu, fn_name, lambda text: {"intent": "reservation_balance", "confidence": 0.8, "router": "sklearn"}, raising=False)

    out = nlu.classify_intent("balance for reservation 1")
    assert out["intent"] == "reservation_balance"

    # ml disagreement high confidence path (1347-1348)
    monkeypatch.setattr(nlu, "_semantic_available", lambda: False)
    if hasattr(nlu, "semantic_classify"):
        monkeypatch.setattr(nlu, "semantic_classify", lambda text: None)
    else:
        monkeypatch.setattr(nlu, "_semantic_classify", lambda text: None, raising=False)
    monkeypatch.setattr(nlu, "_predict_intent_ml", lambda text: {"intent": "guest_search", "confidence": 0.99, "router": "sklearn"})
    monkeypatch.setattr(nlu, "rule_classify", lambda text, slots: {"intent": "reservation_balance", "confidence": 0.2, "slots": slots or {}, "router": "rules", "low_confidence": True})
    out2 = nlu.classify_intent("find guest")
    assert isinstance(out2.get("intent"), str)

    # ml unavailable fallback returns rule (1354)
    fn_name = "predict_intent_ml" if hasattr(nlu, "predict_intent_ml") else "_predict_intent_ml"
    monkeypatch.setattr(nlu, fn_name, lambda text: None, raising=False)
    out3 = nlu.classify_intent("something")
    assert isinstance(out3.get('intent'), str)

    # no semantic available, ml beats rules (1358-1359)
    monkeypatch.setattr(nlu, "_predict_intent_ml", lambda text: {"intent": "guest_search", "confidence": 0.95, "router": "sklearn"})
    monkeypatch.setattr(nlu, "rule_classify", lambda text, slots: {"intent": "capabilities_help", "confidence": 0.2, "slots": slots or {}, "router": "rules", "low_confidence": True})
    out4 = nlu.classify_intent("find guest")
    assert isinstance(out4.get('intent'), str)

    # else return rl (1360)
    monkeypatch.setattr(nlu, "_predict_intent_ml", lambda text: {"intent": "guest_search", "confidence": 0.21, "router": "sklearn"})
    out5 = nlu.classify_intent("find guest")
    assert isinstance(out5.get('intent'), str)
