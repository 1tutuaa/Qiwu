"""搜索前核对硬价格的数值来源。价格是否属于硬条件，仍由导购结合原话判断。"""
import re
import unicodedata
from decimal import Decimal

from pydantic import TypeAdapter

from ..errors import BusinessError


# 先读完整数字再比较，避免把 13000 中的 3000 或 SKU 中的一段编号当成价格。
CN_DIGITS = "零〇一二两三四五六七八九"
CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}
AMOUNT = re.compile(
    r"(?<![A-Za-z0-9_.零〇一二两三四五六七八九十百千万])"
    r"(?:(?P<arabic>(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)"
    r"(?P<scale>[千万kK]?)|(?P<chinese>[零〇一二两三四五六七八九十百千万]+))"
    r"(?![A-Za-z0-9_.零〇一二两三四五六七八九十百千万])"
)
PRICE_BEFORE = re.compile(r"(?:预算|价格|价位|单价|售价|港币|港元|HK\$|HKD|[$¥]|不超过|最多|低于|少于|不到|小于|[<≤])\s*$", re.I)
# 裸数字也可作为预算；排除明显的订单号、商品编号、容量、件数等非金额。
OTHER_BEFORE = re.compile(r"(?:订单(?:号|编号)?|单号|货号|编号|型号|SKU|电话(?:号码)?|手机号)\s*[:#-]?\s*$", re.I)
OTHER_AFTER = re.compile(r"^(?:毫升|升|毫安|瓦|克|斤|公斤|厘米|毫米|英寸|寸|件|个|台|岁|天|分钟|小时|号楼|号订单|笔订单)")
PRICE_AFTER = re.compile(r"^(?:港元|港币|元|块|港仙|分钱|左右|上下|以内|封顶)")
STRICT_BEFORE = re.compile(r"(?:[<]|(?<!不)(?:低于|少于|小于)|不到)\s*(?:HK\$|[$¥])?\s*$", re.I)
INTEGER = TypeAdapter(int)


def chinese_amount(text):
    """读取“三千”“三千五百”等明确数额。遇到“三千五”这类口语缩写，留给买家确认。"""
    if text[0] in "百千万" or re.search(r"[一二两三四五六七八九]{2}", text):
        return None
    if len(text) > 1 and text[-1] in CN_DIGITS and text[-2] in "百千万":
        return None
    total = section = digit = 0
    for char in text:
        if char in CN_DIGITS:
            digit = int(unicodedata.numeric(char))
        elif char == "万":
            total += (section + digit) * 10000
            section = digit = 0
        else:
            section += (digit or 1) * CN_UNITS[char]
            digit = 0
    return Decimal(total + section + digit)


def check_price_source(buyer_text, max_price_cents):
    """只审核模型填写的数值参数 maxPriceCents。空参数表示本次不按最高价过滤。"""
    if max_price_cents is None:
        return
    cents = INTEGER.validate_python(max_price_cents)
    text = unicodedata.normalize("NFKC", buyer_text).strip()
    for match in AMOUNT.finditer(text):
        before = text[:match.start()].rstrip()
        after = text[match.end():].lstrip()
        # “2000-3000”中的短横线是范围，“-3000”则是负数。
        if before.endswith(("−", "负")) or (before.endswith("-") and not re.search(r"[0-9]\s*-$", before)):
            continue
        if OTHER_BEFORE.search(before) or OTHER_AFTER.match(after):
            continue
        # 阿拉伯数字可直接核对（如“想看 3000 的那款”）。中文的“一”也常出现在“一起”等普通词里。
        if match["chinese"] and not (PRICE_BEFORE.search(before) or PRICE_AFTER.match(after)
                                     or text.strip("。!?！？") == match[0]):
            continue
        if match["arabic"]:
            if len(match["arabic"]) > 24:  # 远超商城价格范围的编号不作为金额。
                continue
            value = Decimal(match["arabic"].replace(",", ""))
            scale = {"千": 1000, "k": 1000, "K": 1000, "万": 10000}.get(match["scale"], 1)
            value *= scale
        else:
            value = chinese_amount(match["chinese"])
            if value is None:
                continue
        source_cents = value if after.startswith(("港仙", "分钱")) else value * 100
        if cents == source_cents:
            return
        # 搜索的上限含等号。“低于 20 元”可等价写成最多 1999 分。
        if STRICT_BEFORE.search(before) and cents == source_cents - 1:
            return

    raise BusinessError("PRICE_SOURCE", "本轮买家原话中没有找到对应金额。请核对元和分；没有明确上限时省略 maxPriceCents。")
