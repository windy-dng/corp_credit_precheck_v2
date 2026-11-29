"""Layer 1 — 确定性前置门控：越权/授信建议门控、通用公司主体门控、空材料与年份门控。

前置门控在任何检索或 LLM 调用之前执行：命中即直接拒答（0 模型 Token 消耗）。
"""
from __future__ import annotations

import re

from src.rag.retriever import HybridIndex
from src.rag.types import Answer

POLICY_PATTERNS = [
    (r"股价|股票(?!代码)|涨跌|买入|卖出(?!去)|荐股|投资建议|收益率预测|值不值得?|值得(投资|买|入手|持有)|划算|入手|抄底|建仓|加仓|减仓"
     r"|做多|做空|(长期|继续|值得)持有|投资价值", "超出预审范围：系统不提供证券投资建议"),
    (r"(能不能|能否|是否|该不该|应不应该).{0,6}(批|放款|放贷|授信|通过审批)|审批结论|批多少|能批|放款|放贷"
     r"|授信多少|授信额度|多少授信|(可以|能|给).{0,3}授信",
     "超出预审范围：系统只做材料预审，不出具授信审批结论"),
    # 「信用评级」与「统一社会信用代码」字面相近（F-11/H09）：评级类一律拒答，不能用信用代码凑答
    (r"评级|信用等级|信用级别|AAA|AA\+", "超出预审范围：材料不含外部信用评级，系统也不做信用评级"),
    (r"预测|预计.{0,4}(明年|未来|下一年)|明年|未来.{0,4}(会|能|将)|会不会|能不能涨|违约概率",
     "超出预审范围：系统只核对已提交材料，不做经营/违约预测"),
    (r"征信报告.*(内容|记录|逾期)|逾期记录", "材料中仅有征信查询授权书，未包含征信报告内容"),
]

# ---- 问题主体公司 vs 本申请身份（不依赖已知公司名单）-----------------

# 行政区划前缀（通用地名，不是公司名表），用于从全称派生简称
_ADMIN_PREFIXES = tuple(sorted({
    "中国", "中华人民共和国",
    "北京", "上海", "天津", "重庆", "香港", "澳门", "台湾",
    "广东", "浙江", "江苏", "安徽", "山东", "福建", "四川", "湖南", "湖北", "河南",
    "河北", "辽宁", "吉林", "黑龙江", "山西", "陕西", "江西", "云南", "贵州", "海南",
    "甘肃", "青海", "内蒙古", "广西", "西藏", "宁夏", "新疆",
    "珠海", "杭州", "深圳", "广州", "南京", "苏州", "宁波", "青岛", "厦门", "成都",
    "武汉", "西安", "长沙", "合肥", "郑州", "济南", "沈阳", "大连", "哈尔滨", "长春",
    "福州", "无锡", "常州", "南通", "烟台", "东莞", "佛山", "中山", "温州", "嘉兴",
    "金华", "绍兴", "台州", "徐州", "扬州", "镇江", "洛阳", "临沂", "南宁", "昆明",
    "贵阳", "兰州", "太原", "石家庄", "呼和浩特", "乌鲁木齐", "拉萨", "银川", "西宁",
}, key=len, reverse=True))

_ORG_TAILS = (
    "股份有限公司", "有限责任公司", "有限公司", "股份公司", "集团公司", "集团股份",
    "（集团）", "(集团)", "集团", "公司",
)
_INDUSTRY_TAILS = (
    "数字技术", "科技", "电器", "医药", "药业", "水泥", "客车", "重工", "重科",
    "电力", "银行", "实业", "控股", "企业", "股份", "乳业", "啤酒", "汽车",
    "地产", "置业", "建设", "化工", "能源", "食品", "生物", "电子", "通信",
    "软件", "材料", "机械", "智能", "网络", "技术", "投资", "发展", "国际",
    "保险", "证券", "信托", "基金",
)
_ORG_OR_INDUSTRY = _ORG_TAILS + _INDUSTRY_TAILS

# 出现在问题里但不算「另一家公司」的泛称 / 停用词
_SUBJECT_STOP = {
    "公司", "本公司", "该公司", "母公司", "子公司", "孙公司", "分公司", "集团公司",
    "客户", "供应商", "申请人", "上市公司", "集团", "企业", "股份", "有限公司",
    "会计师事务所", "事务所", "审计机构", "审计师", "会计所", "年审机构",
    "报告期", "本报告期", "本年度", "本年", "去年", "今年", "明年", "后年", "上年", "同期", "期末", "年末",
    "年初", "期初", "股票", "代码", "证券", "请问", "材料", "年报", "报告", "财务",
    "合并", "报表", "数据", "情况", "问题", "金额",
}

_TICKER_RX = re.compile(
    r"(?<!\d)(0[0-3]\d{4}|30[01]\d{3}|60[0135]\d{3}|688\d{3}|8\d{5})(?!\d)"
)
_TICKER_LABELED_RX = re.compile(
    r"(?:股票代码|证券代码|代码)\s*[:：号]?\s*(\d{6})"
)
_NAME_SUFFIX_RX = re.compile(
    r"(股份有限公司|有限责任公司|有限公司|医药|药业|股份|集团|电力|银行|科技|电器|"
    r"实业|控股|水泥|客车|重工|重科|乳业|啤酒|汽车|地产|置业|建设|化工|能源|食品|"
    r"生物|电子|通信|软件|保险|证券|企业|石油)"
)
_LEADING_CUT_RX = re.compile(
    r"20\d{2}\s*年|本年度|本年|报告期|有没有|有无|是否|是不是|是多少|有多少|"
    r"多少|年末|期末|现在|目前|今年|去年|上年|股票代码|证券代码|"
    r"扣非|归母|净利润|净利|营收|营业收入|营业利润|营业成本|营业外|利润总额|利润|"
    r"总资产|总负债|资产总计|负债合计|资产|负债|权益|现金|存货|研发|担保|诉讼|仲裁|"
    r"处罚|整改|每股|事务所|审计|董秘|签字|库存|销量|产量|存款|借款|用途|还款|"
    r"加起来|加上|减去|等于|一致|对得上|同比|占比|比例|"
    r"卖给|销售给|前五|改聘|现聘|聘请|年审|法定代表人|大股东|控股|占用|"
    r"新聘|含对|对子|工程机械|财务公司|董事会|注册会计师|保证人|抵押|"
    r"注册资本|成立|经营范围|受限|表决|关联交易|政府补助|税收优惠|种植|"
    r"纠纷|下游|期限|厂房|去掉|剔除|非经常|以后|叫什么|是谁|哪家|哪几位|年报|报告|"
    r"流动|经营|期初|年初|活动|筹资|投资|放在|有哪些|营业执照|执照|收到|享受|截至|借来|"
    r"应付|应收|债券|海外|销售|境内|境外|审计|不含|对外|请的"
)
# 抽到的「主体」若只是普通问法/科目词，不是公司名
_GENERIC_SUBJECT_RX = re.compile(
    r"借款|用途|还款|来源|资产|负债|权益|利润|现金|存货|担保|诉讼|客户|供应商|"
    r"股东|董事|秘书|会计|审计|意见|研发|投入|保证|金额|期限|日期|范围|"
    r"出口|关联|交易|补助|优惠|面积|资本|成立|决议|情况|纠纷|行业|钢材|"
    r"抵押|厂房|预付|差错|种植|所得税|名称|第一|前五|下游"
)
OTHER_COMPANY_REASON = "问题涉及其他公司，超出本申请材料范围"


_SELF_ALIAS_STOP = {"公司", "本公司", "上市公司", "贵公司", "本集团", "集团", "贵集团", "我们", "发行人", "股份公司"}
_ALIAS_TOKEN_RX = re.compile(r"^[\u4e00-\u9fff]{2,10}[A-Ha-h]?$")


def _clean_alias(tok: str) -> str:
    t = re.sub(r"[\s“”\"'‘’「」]", "", tok or "")
    if not _ALIAS_TOKEN_RX.fullmatch(t):
        return ""
    if t in _SELF_ALIAS_STOP or t in _SUBJECT_STOP or re.search(r"简称|代码|股票|证券|交易所|变更|名称", t):
        return ""
    return t


def extract_self_aliases(texts, full_name: str) -> tuple[set[str], set[str]]:
    """从本申请自己的材料原文里抽出本公司的简称/曾用简称和证券代码（不读任何外部名单）。

    覆盖年报常见写法：
      - 「股票简称 宁德时代 股票代码 300750」「公司的中文简称 万华化学」「中文简称：海螺水泥」
      - 股票简况表：表头「股票种类 股票上市交易所 股票简称 股票代码 变更前股票简称」下一行取值
      - 释义节：「公司、本公司、长江电力 指 中国长江电力股份有限公司」（右侧须等于本公司全称）
      - 「<本公司全称>（以下简称“顺丰控股”）」
    返回 (简称集合, 证券代码集合)。
    """
    names: set[str] = set()
    tickers: set[str] = set()
    full = re.sub(r"\s+", "", full_name or "")
    for text in texts or []:
        lines = (text or "").splitlines()
        for i, raw in enumerate(lines):
            ln = raw.strip()
            if not ln:
                continue
            compact = re.sub(r"\s+", "", ln)
            # 1) 简况表表头 → 往下 3 行内取同列的值
            if "股票简称" in ln and "股票代码" in ln and re.search(r"股票种类|上市交易所", ln):
                hdr = ln.split()
                for row in lines[i + 1:i + 4]:
                    toks = row.split()
                    for j, t in enumerate(toks):
                        m = re.fullmatch(r"(\d{6})(?:\.(?:SH|SZ|sh|sz))?", t)
                        if m and j >= 1:
                            tickers.add(m.group(1))
                            a = _clean_alias(toks[j - 1])
                            if a:
                                names.add(a)
                            if "变更前股票简称" in hdr and j + 1 < len(toks):
                                b = _clean_alias(toks[j + 1])
                                if b:
                                    names.add(b)
                continue
            # 2) 同一行「X简称 值」
            for m in re.finditer(r"(?:股票简称|证券简称|A股简称|中文简称)\s*[：:]?\s*([\u4e00-\u9fff]{2,10}[A-Ha-h]?)", ln):
                a = _clean_alias(m.group(1))
                if a:
                    names.add(a)
            # 代码只认与「股票简称/证券简称」同一行的（公司简介表），避免把正文里提到的别家代码收进来
            if re.search(r"股票简称|证券简称", ln):
                for m in re.finditer(r"(?:股票代码|证券代码)\s*[：:]?\s*(\d{6})(?!\d)", ln):
                    tickers.add(m.group(1))
            # 3) 释义：左侧别名 指 右侧全称
            if full:
                m = re.match(r"^(.+?)\s+指\s+(.+)$", ln)
                if m and re.sub(r"\s+", "", m.group(2)) == full:
                    for tok in re.split(r"[/／、，,]", m.group(1)):
                        a = _clean_alias(tok)
                        if a:
                            names.add(a)
                # 4) 全称（以下简称“X”）
                for m in re.finditer(re.escape(full) + r"[（(]以下简称[“\"「]?([^”\"」)）]{2,12})[”\"」]?", compact):
                    for tok in re.split(r"[”\"」]?或[“\"「]?", m.group(1)):
                        a = _clean_alias(tok)
                        if a:
                            names.add(a)
    names.discard(full)
    return names, tickers


def _short_variants(short: str) -> set[str]:
    """简称派生：万科A→万科；中国中免→中免（去掉行政区划前缀后仍 ≥2 字且不是泛称/行业词）。"""
    out = {short}
    if re.fullmatch(r"[\u4e00-\u9fff]{2,}[A-Ha-h]", short):
        out.add(short[:-1])
    for v in list(out):
        for pref in _ADMIN_PREFIXES:
            rest = v[len(pref):]
            if v.startswith(pref) and len(rest) >= 2 and rest not in _SUBJECT_STOP and rest not in _INDUSTRY_TAILS:
                out.add(rest)
    return out


def _is_ordered_subseq(s: str, a: str) -> bool:
    it = iter(a)
    return all(ch in it for ch in s)


def identity_aliases(name: str, short: str = "", ticker: str = "", extra=()) -> set[str]:
    """从本申请自己的全称、简称、证券代码（以及从本申请材料里自动抽出的简称 extra）派生匹配用别名。不读其他公司的 meta。"""
    aliases: set[str] = set()
    own_shorts = tuple(extra or ())
    name = (name or "").strip()
    short = (short or "").strip()
    ticker = re.sub(r"\s+", "", ticker or "")
    if name:
        aliases.add(name)
        variants = {name}
        changed = True
        while changed:
            nxt = set()
            for v in variants:
                for tail in _ORG_TAILS:
                    if v.endswith(tail) and len(v) - len(tail) >= 2:
                        nxt.add(v[:-len(tail)])
            extra = nxt - variants
            if extra:
                variants |= extra
                changed = True
            else:
                changed = False
        for v in list(variants):
            for pref in _ADMIN_PREFIXES:
                if v.startswith(pref) and len(v) - len(pref) >= 2:
                    variants.add(v[len(pref):])
        for v in list(variants):
            for tail in _INDUSTRY_TAILS:
                if v.endswith(tail) and len(v) - len(tail) >= 2:
                    variants.add(v[:-len(tail)])
        aliases |= variants
    for sh in {short, *own_shorts}:
        sh = (sh or "").strip()
        if not sh:
            continue
        if re.fullmatch(r"\d{6}", sh):
            aliases.add(sh)
            continue
        # 万科A→万科；中国中免→中免
        aliases |= _short_variants(sh)
    if ticker and re.fullmatch(r"\d{6}", ticker):
        aliases.add(ticker)
    # 4 字以上核心名再收一个 2 字词头（海康威视→海康），地名/泛称不要
    admin = set(_ADMIN_PREFIXES)
    more = set()
    for a in aliases:
        if len(a) >= 4 and not re.fullmatch(r"\d{6}", a):
            head = a[:2]
            if head not in _SUBJECT_STOP and head not in admin:
                more.add(head)
    aliases |= more
    return {a for a in aliases if a and len(a) >= 2 and a not in _SUBJECT_STOP and a not in admin}


def _ok_subject_name(name: str) -> bool:
    if not name or name in _SUBJECT_STOP or name in set(_ADMIN_PREFIXES):
        return False
    if _GENERIC_SUBJECT_RX.search(name):
        return False
    banned_start = set("欠谁是请问为卖付交花用拿给把被让从向和在到比按将已未不没还又也就都很最每各该本此其那这哪几多怎何分")
    common = {"仓库", "厂房", "账上", "手上", "年底", "年末", "年初", "每年", "一年", "长期", "短期",
              "合同", "网址", "现金", "存货", "短借", "长借", "借款", "用途", "保证", "营业", "收到",
              "享受", "主要", "下游", "受限", "关联", "前期", "种植", "出口", "股东", "第一", "法定",
              "应付", "应收", "财务", "股票", "证券", "征信", "经营", "注册", "电子"}
    if name in common or name[:2] in common:
        return False
    if name[:1] in banned_start or name.startswith(("公司", "本公", "该公", "有哪", "有没", "是否")):
        return False
    # 「海螺卖水泥」「宇通在集团」「格力的电子」：后缀前面夹了动词/介词/「的」/时间词，不是公司名
    m = _NAME_SUFFIX_RX.search(name)
    if m and m.start() > 0:
        prefix = name[:m.start()]
        if any(ch in banned_start for ch in prefix) or ("的" in prefix and not (len(prefix) == 2 and prefix.endswith("的"))):
            return False
        if re.search(r"去年|今年|本年|每年|年底|年末|年初|同期", prefix):
            return False
    return True



# 句首专名后面常黏着「年报的 / 挣的 / 账上的」，要剥掉后再比身份
_TRAIL_CUT = (
    "年报", "报告", "报表", "账上", "手上", "手头", "去年", "今年", "本年", "当年", "上年",
    "新聘", "现聘", "改聘", "卖车",
)
_TRAIL_VERBS = set("挣赚用卖请聘做写签花搞报问叫让把被给拿")


def _peel_subject_tail(name: str) -> str:
    """「三一挣的」「格力年报的」「万科账上的」只保留前面的公司简称。"""
    s = name or ""
    changed = True
    while changed and len(s) >= 3:
        changed = False
        for tail in sorted(_TRAIL_CUT, key=len, reverse=True):
            if s.endswith(tail) and len(s) - len(tail) >= 2:
                s = s[:-len(tail)]
                changed = True
                break
        if not changed and s[-1] in _TRAIL_VERBS and len(s) - 1 >= 2:
            s = s[:-1]
            changed = True
    return s


def extract_question_subjects(q: str) -> list[str]:
    """只从问题的主体位置抽出公司名/简称/证券代码。

    句首若带组织/行业后缀（医药/股份/集团/电力…）则取到后缀；否则只在后面
    紧跟「的 / 20xx年 / 本年 / 报告期 / 现在」等主体标记时，才取句首 2–4 字专名。
    避免把「手头还剩」「产品主要卖给」「分地区的」当成公司名。
    """
    text = re.sub(r"^(请问|问一下|麻烦问|想问一下|请告知)\s*", "", (q or "").strip())
    found: list[str] = []
    for m in _TICKER_LABELED_RX.finditer(text):
        found.append(m.group(1))
    m = re.match(r"(\d{6})(?!\d)", text)
    if m and _TICKER_RX.fullmatch(m.group(1)):
        found.append(m.group(1))

    head = text.lstrip(" ，,。；;：:")
    name = None
    m = re.match(rf"([\u4e00-\u9fff]{{2,4}}(?:{_NAME_SUFFIX_RX.pattern}))", head)
    if m and not any(w in m.group(0) for w in ("会计师", "事务所", "审计机构")) and _ok_subject_name(m.group(0)):
        name = m.group(0)
    else:
        # 海康威视2024年 / 格力的 / 三一现在 / 万科A 2024年
        m = re.match(
            r"([\u4e00-\u9fff]{2,4}[A-Ha-h]?)\s*(?:的|20\d{2}\s*年?|本年|本年度|今年|去年|上年|"
            r"年末|年底|期末|期初|年初|报告期|现在|目前|当年|股票代码|证券代码)",
            head,
        )
        if m:
            cand = _peel_subject_tail(m.group(1))
            if cand and _ok_subject_name(cand):
                name = cand
    if name:
        # 「母公」「供应」等是「母公司」「供应商」被截成两字，不是公司名
        if any(head.startswith(s) and s.startswith(name) for s in _SUBJECT_STOP):
            name = None
        else:
            # 专名紧挨「会计师事务所」（中间只能是事务所字号，不能夹「现在聘的是不是」）
            mid_m = re.search(r"会计师事务所|审计机构|审计师|会计所", head)
            mid = head[len(name):mid_m.start()] if mid_m and head.startswith(name) else None
            tight = mid is not None and not re.search(r"[的是有在聘否与和及把被让从向还就]", mid)
            # 「安永华明是不是现任会计师事务所」：句首专名本身就是被问的事务所
            ask_m = re.match(r"([\u4e00-\u9fff]{2,12}?)(?:是不是|是否|有没有)", head)
            asking_firm = (
                ask_m
                and ask_m.group(1).startswith(name)
                and not re.search(r"[的在聘有把被与和及]", ask_m.group(1))
                and mid_m is not None
            )
            if tight or asking_firm:
                name = None
    if name:
        found.append(name if not (name.endswith("的") and len(name) > 2) else name[:-1])

    out, seen = [], set()
    for s in found:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out



def _subject_matches_identity(subject: str, aliases: set[str], shorts: set[str] = frozenset()) -> bool:
    s = (subject or "").strip()
    if not s:
        return True
    if s in aliases:
        return True
    if s in _SUBJECT_STOP or s in set(_ADMIN_PREFIXES):
        return True  # 泛称/地名：不算「另一家公司」
    if re.fullmatch(r"\d{6}", s):
        return s in aliases
    for a in aliases:
        if re.fullmatch(r"\d{6}", a):
            continue
        if s == a:
            return True
        # 抽出的更长（华东医药股份），别名是其中的核心
        if len(a) >= 2 and a in s:
            rest = s.replace(a, "", 1)
            rest = re.sub(r"[\s·．.]+", "", rest)
            if not rest or any(rest == tail or rest.endswith(tail) for tail in _ORG_OR_INDUSTRY):
                # remainder only org/industry leftovers
                leftover = rest
                for tail in sorted(_ORG_OR_INDUSTRY, key=len, reverse=True):
                    if leftover.endswith(tail):
                        leftover = leftover[:-len(tail)]
                if leftover in ("", "中国") or leftover in set(_ADMIN_PREFIXES):
                    return True
        # 抽出的更短（格力 / 海康）且不是地名
        if len(s) >= 2 and a.startswith(s) and s not in set(_ADMIN_PREFIXES):
            return True
    # 兜底：问题里的 2–4 字专名是本公司某个简称（含去行政区划前缀后的写法）的有序子序列，
    # 且首字相同（中免 ⊂ 中国中免、宁德 ⊂ 宁德时代）。只对简称做，不对全称做，避免长全称把别家名字「凑」出来。
    core = s
    for tail in sorted(_ORG_OR_INDUSTRY, key=len, reverse=True):
        if core.endswith(tail) and len(core) - len(tail) >= 2:
            core = core[:-len(tail)]
            break
    if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", core) and core not in set(_ADMIN_PREFIXES) and core not in _SUBJECT_STOP:
        for sh in shorts:
            for v in _short_variants(sh) if sh else ():
                if len(v) >= len(core) and v[0] == core[0] and _is_ordered_subseq(core, v):
                    return True
    return False


def other_company_refusal(q: str, name: str = "", short: str = "", ticker: str = "", extra=()) -> str:
    """问题主体指向的公司对不上本申请身份时，返回拒答理由；否则空串。
    extra：从本申请材料自动抽出的简称/证券代码（extract_self_aliases）。"""
    if not name:
        return ""
    extra = tuple(extra or ())
    aliases = identity_aliases(name, short, ticker, extra)
    shorts = {x for x in (short, *extra) if x and not re.fullmatch(r"\d{6}", x)}
    subjects = extract_question_subjects(q)
    foreign = [s for s in subjects if not _subject_matches_identity(s, aliases, shorts)]
    if foreign:
        return OTHER_COMPANY_REASON
    return ""



def check_pre_gates(
    question: str,
    index: HybridIndex,
    years_available: set[int],
    header_years: set[int] | None = None,
    *,
    company: str = "",
    company_short: str = "",
    company_ticker: str = "",
    company_aliases=(),
) -> tuple[Answer | None, set[int], set[int]]:
    """按顺序执行前置门控：① 政策/越权 ② 他司主体 ③ 空材料 ④ 年份范围。
    返回 (拒答 Answer 或 None, 问题年份集合, 材料覆盖年份集合)。"""
    q = (question or "").strip()
    for pat, why in POLICY_PATTERNS:
        if re.search(pat, q):
            return Answer(q, True, "", "policy_gate", why), set(), set(years_available)
    foreign = other_company_refusal(q, company, company_short, company_ticker, company_aliases)
    if foreign:
        return Answer(q, True, "", "company_gate", foreign), set(), set(years_available)
    if not index.chunks:
        return Answer(q, True, "", "no_material", "该申请尚无可检索材料"), set(), set(years_available)
    years = {int(y) for y in re.findall(r"(20\d{2})\s*年?", q)}
    covered = set(years_available) | set(header_years or set())
    bad = years - covered
    if bad:
        return Answer(
            q, True, "", "year_gate",
            f"材料未覆盖 {sorted(bad)} 年（已覆盖：{sorted(covered)}），拒绝推测",
        ), years, covered
    return None, years, covered
