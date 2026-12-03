from scripts.eval_preference_memory import load_frozen, profile_matches, score_search, term_matches


def test_negative_material_word_is_not_dislike():
    steel={"term":"不锈钢","negative":False}
    assert term_matches("偏好不锈钢材质",steel)
    assert not term_matches("不喜欢不锈钢",steel)
    assert term_matches("尽量避免塑料",{"term":"塑料","negative":True})
    assert not term_matches("不排除塑料",{"term":"塑料","negative":True})


def test_wrong_scope_and_extra_profile_are_not_hits():
    gold=[{"scope":"水杯","attribute":"材质","term":"玻璃","negative":False}]
    assert profile_matches([{"scope":"杯子","attribute":"材质","value":"偏好玻璃"}],gold)
    assert not profile_matches([{"scope":"ALL","attribute":"材质","value":"玻璃"}],gold)
    assert not profile_matches([{"scope":"水杯","attribute":"材质","value":"不喜欢玻璃"}],gold)
    assert not profile_matches([],gold)


def test_executed_search_must_use_soft_memory_and_not_stale_values():
    gold={"scope":"水杯","attribute":"材质","term":"玻璃","negative":False}
    spec={"required":[gold],"forbidden":["陶瓷"],"hard_material":"","text":"找水杯"}
    search={"query":"水杯","preferences":"偏好玻璃","filters":{},"resolved_type":"水杯"}
    assert score_search([search],spec)["applied"]
    assert not score_search([],spec)["applied"]
    assert not score_search([{**search,"filters":{"material":"玻璃"}}],spec)["applied"]
    assert not score_search([{**search,"query":"陶瓷水杯"}],spec)["applied"]
    assert not score_search([search,{**search,"preferences":""}],spec)["applied"]


def test_frozen_denominators_do_not_mix_guard_cases():
    manifest,cases,products=load_frozen()
    assert sum(c["kind"]=="hit" for c in cases)==manifest["hit_cases"]==16
    assert sum(c["kind"]=="guard" for c in cases)==manifest["guard_cases"]==8
    assert all(c["steps"][-1].get("search") for c in cases)
    assert len({p["skuId"] for p in products})==len(products)
