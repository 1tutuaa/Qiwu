"""类型来自明确条件或完整类型词，不能从自然语言子串中擅自推断。"""
import pytest

from app.commerce.catalog.search import ProductSearch
from app.commerce.config import Config, ROOT
from app.commerce.tools.catalog import prepare_search_args


@pytest.mark.parametrize(("buyer_text", "size_order", "product_type", "expected_type"), [
    ("换成大瓶可乐", "large_first", "罐装", ""),
    ("想要小瓶可乐", "small_first", "听装", ""),
    ("大瓶或罐装都可以", "large_first", "罐装", "罐装"),
    ("看看瓶装饮料", "relevance", "罐装", "罐装"),
])
def test_bottle_size_sort_preserves_original_tool_call(buyer_text, size_order, product_type, expected_type):
    args = {"unitSizeOrder": size_order, "productType": product_type}
    applied = prepare_search_args(args, buyer_text=buyer_text, account_preferences=[])
    assert applied == {"unitSizeOrder": size_order, "productType": expected_type}
    assert args["productType"] == product_type


def test_sentence_does_not_turn_packaging_or_sugar_into_a_hard_type(tmp_path):
    catalog = ProductSearch(Config(data_dir=tmp_path, product_catalog=ROOT / "eval/agent-scenarios/v1/products.json"))
    checks = [
        ("大排档无蔗糖添加即冲豆浆", "P000002371"),
        ("维记236毫升小包装牛奶饮品", "P000000122"),
        ("给狗吃的罐装湿粮", "P000002358"),
        ("Meadows五点五升大包装蒸馏水", "P000003885"),
    ]
    for query, expected_pid in checks:
        filters = catalog.filter_for(query, "ALL", {})
        assert not filters.product_types
        assert any(d.row["productId"] == expected_pid and filters.matches(d.row) for d in catalog.documents)


def test_explicit_type_and_whole_type_query_still_filter(tmp_path):
    catalog = ProductSearch(Config(data_dir=tmp_path, product_catalog=ROOT / "tests/fixtures/legacy-shop/products.json"))
    assert catalog.filter_for("电饭煲", "ALL", {}).product_types == {"电饭煲"}
    assert not catalog.filter_for("我不要电饭煲", "ALL", {}).product_types
    assert not catalog.filter_for("小厨房电饭煲", "ALL", {}).product_types
    assert not catalog.filter_for("电饭煲", "ALL", {}, "").product_types
    explicit = catalog.filter_for("预约煮饭", "KITCHEN", {"maxPriceCents": 24000}, "电饭煲")
    assert {d.product_id for d in catalog.documents if explicit.matches(d.row)} == {"SKU1001W"}


@pytest.mark.parametrize("weight", [0, -1, float("nan"), float("inf")])
def test_invalid_weight_fails_before_retrieval(weight):
    with pytest.raises(ValueError, match="有限正数"):
        ProductSearch(Config(product_vector_weight=weight))
