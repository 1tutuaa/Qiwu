import pytest

from app.commerce.errors import BusinessError
from app.commerce.tools.price_source import check_price_source


@pytest.mark.parametrize(("text", "cents"), [
    ("3000", 300000), ("３，０００港元", 300000), ("预算三千元", 300000),
    ("不超过1.5万元", 1500000), ("预算上限 239.90 港元", 23990),
    ("价格低于20元", 1999), ("3000左右", 300000), ("预算150港仙", 150),
    ("预算2000-3000元", 300000), ("请查订单123456", None), ("想看 3000 的那款", 300000),
])
def test_supported_price_values(text, cents):
    check_price_source(text, cents)


@pytest.mark.parametrize(("text", "cents"), [
    ("预算13000元", 300000), ("单价3000元", 3000), ("请查订单123456", 12345600),
    ("商品编号SKU3000", 300000), ("容量3000毫升", 300000), ("我想看电饭煲", 300000),
    ("订单号：3000，另外想看看耳机", 300000), ("3000件", 300000), ("-3000元", 300000),
    ("预算3万5千元", 500000), ("最高20元", 1999), ("3000元左右", 330000),
])
def test_unverified_price_is_rejected(text, cents):
    with pytest.raises(BusinessError) as failure:
        check_price_source(text, cents)
    assert failure.value.code == "PRICE_SOURCE"
