"""写账号偏好前，把范围、维度和值与买家原话核对。证据不清楚时让导购澄清。"""
import re

from ..errors import BusinessError


# 常见维度可以由取值推断；开放维度（如品牌、容量）也允许买家直接点名。
MATERIALS = {"玻璃", "不锈钢", "陶瓷", "塑料", "硅胶", "纯棉", "棉", "棉麻", "木质", "竹制",
             "皮革", "金属", "铝合金", "钛", "羊毛", "真丝"}
COLORS = re.compile(r"(?:[深浅亮暖冷纯米奶墨藏天]?[红黄蓝绿黑白灰紫粉橙棕金银]|深|浅|暖|冷)色(?:系)?")
DIMENSIONS = {"材质": ("材质", "材料", "面料"), "颜色": ("颜色", "色系", "色调")}
CUP = re.compile(r"(?:水杯|杯子|玻璃杯|保温杯|陶瓷杯|不锈钢杯)(?!垫|盖|套|刷|架)")
GLOBAL = re.compile(r"全局|通用|所有商品|全部商品|任何商品|各种商品|不管买什么|买什么都|买东西")
HABIT = r"(?:我|以后|平时|一直|通常|一般|总是|都|更|还是|比较|最|只|会|想|请|帮我|记住|买东西)*"
LIKE = r"(?:喜欢|爱用|偏好|偏爱|优先选|优先看|优先|改成|换成)"
DISLIKE = r"(?:不(?:太|怎么|再|那么|是很|是)?(?:喜欢|爱用|偏好|偏爱|想要)|讨厌|不爱|不选|不要|不含|拒绝|排除|避免|避开)"
ATTITUDE = re.compile(DISLIKE + "|" + LIKE)
DELETE = re.compile(r"忘记|忘掉|删除|删掉|清除|移除|取消记录|取消偏好")
CLAUSE = re.compile(r"(?:(?!但是|不过|而是|但)[^，,。；;！!？?\n])+")
# 值要和喜恶词直接关联。例如“喜欢玻璃杯但对不锈钢过敏”不能推成喜欢不锈钢。
BETWEEN = re.compile(r"(?:用|买|选|的|是|看|偏|稍微|一点|比较|更|这种|那种|以|为主|材质|颜色|品牌|款式|容量)*")
QUESTION_OR_REPORT = re.compile(r"吗|么[？?]|是否|要不要|能不能|有没有|说过|没说|并非|不代表|不意味着|谁说|[？?]")
UNCERTAIN = re.compile(r"假如|假设|如果|据说|转述|这次(?:给|替|帮)?|我(?:朋友|同事|妈妈|爸爸)(?:说|平时|喜欢)|送给")


def value_term(value):
    """把“喜欢玻璃”和“玻璃”对齐到同一个原文片段，方向另行核验。"""
    return re.sub("^(?:" + DISLIKE + "|" + LIKE + ")", "", value).removesuffix("优先")


REMEMBER_REQUEST = re.compile(r"(?:请|麻烦)?(?:你)?(?:帮我|给我)?(?:记住|记下|记一下|记下来)(?:这一点|这个偏好|这个|这点|一下)?(?:吧|哦)?")


def supported_scope(scope, clause, attribute, value, clauses):
    """商品范围要有同一分句的依据，不能从“喜欢玻璃杯”只摘“喜欢玻璃”推成全局材质。"""
    if scope != "ALL":
        if scope in MATERIALS or COLORS.fullmatch(scope) or (value and scope == value_term(value)):
            return False
        if scope == "水杯":
            return bool(CUP.search(clause))
        if scope == "我" or ATTITUDE.fullmatch(scope) or scope in DIMENSIONS:
            return False
        return scope in clause

    term = re.escape(value_term(value))
    # “买任何商品都喜欢浅色”明确指全局；限定词到取值之间只能出现习惯或喜恶表述。
    global_mark = GLOBAL.search(clause)
    bare = HABIT + "(?:" + LIKE + "|" + DISLIKE + ")"
    # “轻便的材质”里的“材质”是维度。只接受对应维度作后缀，
    # 而“喜欢玻璃杯”里的“杯”限定了商品，不能把它忽略。
    dimension = "|".join(re.escape(word) for word in DIMENSIONS.get(attribute, (attribute,)))
    target = bare + term + rf"(?:的?(?:{dimension})|的|系)?"
    if global_mark:
        return bool(re.fullmatch(target, clause[global_mark.end():]))
    if not re.fullmatch(target, clause):
        return False
    # 无商品限定的单句习惯，或“我平时喜欢浅色，以后改成深色”这样的连续改口。
    return all(c == clause or REMEMBER_REQUEST.fullmatch(c) or re.fullmatch(bare + COLORS.pattern, c)
               for c in clauses)


def supported_value(attribute, value, clause, quote):
    """用同一个值同时核对维度、引文和喜恶方向。"""
    negative = re.match(DISLIKE, value)
    term = value_term(value)
    if not term or term not in quote or term not in clause:
        return False
    if term in MATERIALS:
        dimension_ok = attribute == "材质"
    elif COLORS.fullmatch(term):
        dimension_ok = attribute == "颜色"
    else:
        dimension_ok = (any(word in clause for word in DIMENSIONS.get(attribute, (attribute,)))
                        or attribute == "选购倾向")
    if not dimension_ok:
        return False
    if len(list(ATTITUDE.finditer(clause))) > 1:
        # 没有分隔的多项喜好无法可靠配对商品与值，留待澄清。
        return False

    # 使用完整分句，防止只摘“不喜欢不锈钢”中的“喜欢不锈钢”绕过否定。
    at = clause.index(term)
    before = list(ATTITUDE.finditer(clause[:at]))
    if before:
        attitude = before[-1]
        gap = clause[attitude.end():at]
        if not BETWEEN.fullmatch(gap):
            return False
    else:
        tail = clause[at + len(term):]
        attitude = ATTITUDE.search(tail)
        if not attitude or tail[attitude.end():].strip("的了呀呢啊 "):
            return False
        if not re.fullmatch(r"(?:杯子?|水杯|材质|颜色|的)?(?:我|平时|一般|更|一直)*", tail[:attitude.start()]):
            return False
    return bool(negative) == bool(re.fullmatch(DISLIKE, attitude.group()))


def check_preference_source(buyer_text, args):
    # 删除按账号、范围和维度定位；只有新增或修改才需要核对取值的原话依据。
    if "value" in args and args["value"] is None:
        return
    quote = args.get("quote")
    if not isinstance(quote, str) or not quote.strip() or quote not in buyer_text:
        raise BusinessError("PREFERENCE_SOURCE", "请逐字引用买家本轮表达偏好的原话。")
    scope = args.get("scope", "ALL")
    attribute, value = args.get("attribute"), args.get("value")
    if not isinstance(scope, str) or not scope.strip() or not isinstance(attribute, str) or not attribute.strip():
        raise BusinessError("INVALID_ARGUMENTS", "请填写商品范围和偏好维度。")
    if "value" not in args or (value is not None and not isinstance(value, str)):
        raise BusinessError("INVALID_ARGUMENTS", "请填写偏好值，删除时显式填 null。")
    scope, attribute = scope.strip(), attribute.strip()
    value = value.strip() if value is not None else None

    # 引文可以只摘一段。回到原消息取它所在的完整分句，不能把别的商品或别的操作拼进来。
    sentences = list(CLAUSE.finditer(buyer_text))
    clauses = [m.group().strip() for m in sentences]
    start = buyer_text.index(quote)
    for sentence in sentences:
        if sentence.end() <= start or sentence.start() >= start + len(quote):
            continue
        clause = sentence.group().strip()
        evidence = buyer_text[max(start, sentence.start()):min(start + len(quote), sentence.end())]
        if UNCERTAIN.search(clause) or QUESTION_OR_REPORT.search(clause):
            continue
        if not supported_scope(scope, clause, attribute, value, clauses):
            continue
        if not DELETE.search(clause) and supported_value(attribute, value, clause, evidence):
            return
    raise BusinessError("PREFERENCE_MISMATCH", "这项偏好的范围、维度、取值缺少一致的原话依据。请核对；有歧义时向买家确认。")
