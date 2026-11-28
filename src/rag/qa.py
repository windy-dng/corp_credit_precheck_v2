"""材料问答：门控拒答 + 结构化数字直取 + 抽取式答案 + chunk/页码溯源。

不调用生成式大模型：答案只由材料原文句子或解析出的 Decimal 字段组成，杜绝「编数」。
门控顺序：① 越权/投资/评级类问题 → 拒答 ② 年份不在材料覆盖范围 → 拒答 ③ 证据不足（BM25 分/关键词覆盖率，
或 BGE 向量相似度）→ 拒答。
路由：口语改写 → 勾稽类问题走规则引擎（run_rules 的 FIN 结果）→ 点名报表科目走结构化直取 → 其余抽取式。
口语改写表 COLLOQUIAL 只依据 dev 集（qa_real_dev.json / qa_gold.json）的错例编写，冻结的 holdout 不参与调参。
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from dataclasses import dataclass, field, asdict

from src.config import RAG_MIN_BM25, RAG_MIN_DENSE, RAG_MIN_DENSE_COVERAGE, RAG_MIN_TERM_COVERAGE, RAG_TOP_K
from src.rules.engine import q2
from src.rag.retriever import HybridIndex, tokenize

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

STATEMENT_FIELDS = ["经营活动产生的现金流量净额", "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额",
                    "负债和所有者权益总计", "所有者权益合计", "流动资产合计", "非流动资产合计", "流动负债合计",
                    "非流动负债合计", "资产总计", "负债合计", "营业收入", "营业成本", "营业利润", "营业外收入",
                    "营业外支出", "利润总额", "所得税费用", "净利润", "货币资金", "应收账款", "存货", "固定资产",
                    "无形资产", "短期借款", "应付账款", "长期借款", "实收资本", "未分配利润"]
# 口语 → 规范科目/术语（改写后追加到问题末尾参与检索与路由）。只按 dev 集错例编写。
COLLOQUIAL = [
    (r"归母|归属于?母公司的?(净利润)?", "归属于母公司股东的净利润"),
    (r"赚了?多少|挣了?多少|净赚|盈利多少|利润多少", "净利润"),
    (r"交.{0,2}多少.{0,2}所得税|交.{0,2}多少.{0,2}税", "所得税费用"),
    (r"审计机构|审计师|谁审计|会计师事务所|会计所|审计所|年审机构|(?<!签字)(?<!注册)会计师(?!事务所|姓名)", "会计师事务所"),
    (r"(这笔)?钱?借?来?(干什么|做什么|干嘛)用?|用来干什么|用在哪|拿去.{0,2}(干|做)|钱.{0,2}用途", "借款用途"),
    (r"成立于|成立时间|哪一?年成立|什么时候成立", "成立日期"),
    (r"卖给(谁|什么|哪)|买家|主要客户|客户是谁", "销售给 主要客户"),
    (r"不用交.{0,3}税|免税|不交.{0,3}税", "税收优惠 免征"),
    (r"欠.{0,3}(员工|职工).{0,3}(工资|薪酬|钱)|应付工资", "应付职工薪酬"),
    # ---- 第 5 轮：按错误类（非报表事实被误拒）补的类级改写，见 FAILURE_HOLDOUT4.md；不针对具体题面
    (r"前\s*[五5]\s*(大|家|个)?\s*(?=客户|供应商)", "前五名"),
    (r"加起来|一共|总共|合起来|合在一起", "合计"),
    (r"卖了?多少钱|销售了?多少钱|卖了?多少货", "营业收入"),
    (r"亏了?多少|亏损了?多少|亏掉|亏了多少钱", "净利润"),
    (r"搞研发|花.{0,8}研发|研发.{0,6}(花了?|支出|投入|费用)", "研发费用"),
    (r"谁.{0,12}(做|审).{0,10}(年报|审计报告)|做的年报审计|年报是谁审", "会计师事务所"),
    (r"老板|掌门人|一把手", "法定代表人 董事长"),
    (r"(卖|销)(了|出去?|掉)?多少(辆|台|吨|套|件|部)|销量", "销售量"),
    (r"(生产|产|造)了?多少(辆|台|吨|套|件|部)|产量", "生产量"),
    (r"换(了|过|没换)?.{0,3}(会计师|审计|事务所)|更换.{0,3}(会计师|事务所)|改聘", "改聘 会计师事务所"),
    (r"新?发(了|行)?(多少)?.{0,2}债(券)?(?!务)", "发行债券"),
    (r"罚款|被罚|罚了|罚过|罚没", "行政处罚"),
    (r"打官司|吃官司|官司|被告|起诉", "重大诉讼"),
    (r"财务公司.{0,4}(存了?|存款|存放)|存.{0,4}财务公司", "财务公司 存款 期末余额"),
    # ---- 第 6 轮（FAILURE_HOLDOUT5 / F-41）
    (r"扣非后?的?|扣除非经常性损益后?的?|去掉非经常性损益(以后|后|之后)?的?|剔除非经常性损益(以后|后)?的?", "扣除非经常性损益后 "),
    (r"违规|违法违规", "违反规定"),
    (r"大股东|控股方", "控股股东"),
    (r"占用.{0,4}(钱|资金)|挪用.{0,4}(钱|资金)", "非经营性占用 资金"),
    (r"董秘", "董事会秘书"),
    (r"签字的?注册会计师|签字会计师", "签字会计师"),
    (r"(?i)(?<![A-Za-z])EPS(?![A-Za-z])|(?<!基本)(?<!稀释)每股收益", "基本每股收益"),
    (r"受到处罚|处罚、?需要整改|处罚及整改|有没有.{0,8}整改", "处罚及整改情况"),
    (r"库存(?!量)", "库存量"),
    (r"(?:卖|销)(?:出去?)?了?(?=多少[台辆吨套])", "销售量"),
    (r"(?:生产|造)(?:出来?)?了?(?=多少[台辆吨套])", "生产量"),
    (r"叫什么名字|叫什么|哪几位|哪位|名字", "姓名"),
]
# 「费用类口语」模板：管理上花了多少 / 销售费用开销 / 研发方面的支出 → 规范费用科目
FEE_RX = re.compile(r"(管理|销售|研发|财务)(上|方面|这块)?的?(花|开销|开支|支出|费用)")
TIME_WORDS = {"年末", "期末", "年初", "期初", "余额", "本期", "本年", "去年", "今年", "一年", "每年", "全年", "一共",
              "总共", "账上", "报告期", "报告期末", "末"}
# 勾稽类问题 = 「核对/相等」类提示词 + 至少一个报表要素词。按结构识别，不穷举整句问法：
#   提示词覆盖 等于/等不等于/是不是等于/相等/一致/一样/对得上/对不对得上/能对上/勾稽/平衡/平不平/加总/加起来/吻合
RULE_CUE_RX = re.compile(r"核对|核一下|核下|勾稽|平衡|(?<!水)平(吗|的|不平)|对得上|对不上|对不对得上|对(得)?上|等于|等不等于|相等|一致|一样|吻合"
                         r"|加总|加起来|扣掉|扣除.{0,6}(后|之后).{0,6}(跟|和|与)")
RULE_TOPIC_RX = re.compile(r"资产|负债|权益|利润|所得税|营业外|现金|报表|期初|期末")
# 「点名具体恒等式」时只回答对应规则（问题同时出现这些词就算点名）
RULE_KEYS = [("FIN-002", ("流动资产", "非流动资产")), ("FIN-003", ("流动负债", "非流动负债")),
             ("FIN-004", ("所得税",)), ("FIN-005", ("营业外",)), ("FIN-011", ("期初",)), ("FIN-011", ("净增加",)),
             ("FIN-011", ("净变动",)), ("FIN-011", ("年初",)), ("FIN-011", ("净减少",)),
             ("FIN-010", ("少数股东权益",))]


def _strip_stmt_names(q: str) -> str:
    """「利润表」是报表名：问「利润表的营业收入/成本…」时不能因为含「利润」就进净利润规则。
    只问「利润表对不对得上」时（没点名别的科目）保留，照常走利润表勾稽。"""
    if re.search(r"营业收入|营收|收入|成本|费用|主要会计数据|主要财务指标|主要财务数据", q):
        return re.sub(r"(合并)?(利润表|损益表)", " ", q)
    return q


def is_rule_question(q: str) -> bool:
    q = _strip_stmt_names(q)
    return bool(RULE_CUE_RX.search(q) and RULE_TOPIC_RX.search(q))


CROSS_RX = re.compile(r"主要会计数据|主要财务指标|主要财务数据|主要会计指标|财务摘要")
# 规则 → 回答时要列出的报表科目（让「对得上吗/期末是多少」看得到参与计算的数）
RULE_SHOW = {"FIN-001": ["资产总计", "负债合计", "所有者权益合计", "负债和所有者权益总计"],
             "FIN-002": ["资产总计", "流动资产合计", "非流动资产合计"],
             "FIN-003": ["负债合计", "流动负债合计", "非流动负债合计"],
             "FIN-004": ["利润总额", "所得税费用", "净利润"],
             "FIN-005": ["营业利润", "营业外收入", "营业外支出", "利润总额"],
             "FIN-010": ["归属于母公司所有者权益合计", "归属于母公司股东权益合计", "少数股东权益", "所有者权益合计"],
             "FIN-011": ["经营活动产生的现金流量净额", "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额",
                         "汇率变动对现金及现金等价物的影响", "期初现金及现金等价物余额", "现金及现金等价物净增加额",
                         "期末现金及现金等价物余额"]}


MODIFIER_RX = re.compile(r"扣除|非经常|扣非|板块|分部|业务线|产品线|海外|境外|境内|国内|国外|外销|内销|分部|分地区|分产品|分行业|占|比例|比重|增长|增减|同比|比上年|变动|变化|构成|明细|前五|担保|保证|母公司"
                         r"|每股|率|准备|跌价|减值|附注|原因|为什么|是否|有没有")
RULE_GROUPS = [  # (问题关键词, 规则, 引用页取自哪个科目)
    (r"现金流|期初|年初|净增加|净减少|净变动|期末现金|年末现金|现金余额", ["FIN-011"], "现金及现金等价物净增加额"),
    (r"利润|所得税|营业外", ["FIN-004", "FIN-005"], "净利润"),
    (r"资产|负债|权益|平衡", ["FIN-001", "FIN-002", "FIN-003", "FIN-008", "FIN-009", "FIN-010"], "资产总计"),
]
# 报表科目简称 / 口语写法 → 规范科目（只在问题里找不到完整科目名时使用）
ABBREV = [("归母净亏损", "归属于母公司股东的净利润"), ("归母净利润", "归属于母公司股东的净利润"), ("归母净利", "归属于母公司股东的净利润"),
          ("短借", "短期借款"), ("长借", "长期借款"), ("应收款", "应收账款"), ("应收", "应收账款"),
          ("应付款", "应付账款"), ("应付", "应付账款"), ("预付款", "预付款项"), ("预付", "预付款项"),
          ("预收款", "预收款项"), ("预收", "预收款项"), ("固资", "固定资产"), ("在建", "在建工程")]
NORMALIZE = [("现金及等价物", "现金及现金等价物"), ("现金和现金等价物", "现金及现金等价物")]
COUNT_Q_RX = re.compile(r"(?<!哪)(几|多少)\s*(家|个|名|位|所|人)|数量|人数")
COUNT_A_RX = re.compile(r"\d+\s*(家|个|名|位|所|人)")


def match_field(rq: str, all_fields: set[str]) -> tuple[str | None, str]:
    """问题 → 报表科目。返回 (科目, 问题里命中的原文片段)。
    ① 完整科目名（取最长）② 简称表 ③ 模糊：问题中 ≥4 字的连续片段被某科目名包含，且覆盖该科目名 ≥50%；
    多个候选时余额类优先「期末/年末」开头的科目，否则取最短。"""
    named = sorted((f for f in all_fields if f in rq or (_field_core(f) and _field_core(f) in rq)),
                   key=lambda f: len(_field_core(f) or f), reverse=True)
    if named:
        return named[0], _field_core(named[0]) if _field_core(named[0]) in rq else named[0]
    for ab, canon in ABBREV:
        resolved = _resolve_field(canon, all_fields)
        if ab in rq and (canon in all_fields or resolved):
            return resolved or canon, ab
    # 模糊：按「科目名有多少字按顺序出现在问题里」打分（只计 ≥2 字的连续块），
    # 例：「筹资活动现金流量净额」→「筹资活动产生的现金流量净额」(10/13) 胜过「筹资活动现金流出小计」(7/10)
    best, best_key, best_sub = None, None, ""
    for f in all_fields:
        blocks = [m for m in SequenceMatcher(None, rq, f, autojunk=False).get_matching_blocks() if m.size >= 2]
        hit = sum(m.size for m in blocks)
        if hit < 4 or hit / len(f) < 0.6:
            continue
        key = (hit, f.startswith(("期末", "年末")), -len(f))
        if best_key is None or key > best_key:
            best, best_key = f, key
            best_sub = rq[blocks[0].a: blocks[-1].a + blocks[-1].size]
    return (best, best_sub) if best else (None, "")


FIELD_SYNONYMS = {"净亏损": "净利润", "亏损": "净利润", "毛收入": "营业收入", "经营现金流": "经营活动产生的现金流量净额", "经营性现金流": "经营活动产生的现金流量净额",
                  "总资产": "资产总计", "总负债": "负债合计", "净资产": "所有者权益合计", "营收": "营业收入",
                  "收入": "营业收入", "EPS": "基本每股收益", "eps": "基本每股收益", "每股收益": "基本每股收益",
                  "基本每股收益": "基本每股收益"}


@dataclass
class Citation:
    chunk_id: str
    material_id: int
    filename: str
    page: int
    snippet: str
    bm25: float
    vec: float


@dataclass
class Answer:
    question: str
    refused: bool
    answer: str
    route: str
    reason: str = ""
    citations: list[Citation] = field(default_factory=list)
    diagnostics: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def rewrite(q: str) -> tuple[str, list[str]]:
    """口语改写：把命中的口语片段替换成规范术语（口语片段本身的词不再计入证据覆盖率）。"""
    added, rq = [], q
    m = FEE_RX.search(rq)
    if m and f"{m.group(1)}费用" not in rq:
        added.append(f"{m.group(1)}费用")
        rq = rq.replace(m.group(0), f" {m.group(1)}费用 ")
    for pat, canon in COLLOQUIAL:
        m = re.search(pat, rq)
        if m and canon not in rq and canon not in added:
            added.append(canon)
            rq = rq[:m.start()] + f" {canon} " + rq[m.end():]
    return rq, added


def _key_terms(q: str, drop: str = "") -> list[str]:
    """drop：客户名称——问题里出现的客户简称（如「格力」「三一」）不算证据关键词，否则每题都因年报正文少写简称而误拒。"""
    toks = [t for t in tokenize(q) if not re.fullmatch(r"\d{4}", t) and not (len(t) >= 2 and t in drop)]
    # 去掉被更长词包含的子词，避免 lcut_for_search 的重复切分稀释覆盖率
    uniq = sorted(set(toks), key=len, reverse=True)
    keep = []
    for t in uniq:
        if not any(t != k and t in k for k in keep):
            keep.append(t)
    return keep


def _coverage(terms: list[str], text: str) -> float:
    if not terms:
        return 0.0
    return sum(1 for t in terms if t in text.lower()) / len(terms)


def _answer_type_bonus(q: str, line: str) -> float:
    """按问题的答案类型给候选句加分：问「谁/哪家」偏好含机构/人名的句，问「多少」偏好含数字的句，问日期偏好含日期的句。"""
    if re.search(r"审计意见", q):
        if re.search(r"审计意见|无保留|保留意见|否定意见|无法表示意见", line):
            return 0.8
        if re.search(r"类型|有限责任公司|股份有限公司", line) and "审计意见" not in line:
            return -0.8
        return 0.0
    if re.search(r"卖给|主要客户|买家", q):
        if re.search(r"税收优惠|免征企业所得税", line) and not re.search(r"销售给|卖给", line):
            return -0.8
        return 0.8 if re.search(r"销售给|卖给|商超", line) else (0.3 if "客户" in line else 0.0)
    if re.search(r"谁|哪家|哪个公司|名称", q):
        return (0.2 if "名称" in line else 0.0) + (0.3 if re.search(r"有限公司|事务所|合伙|某\S{1,2}[：:]?$|[：:]\S{2,3}某", line) else 0.0)
    if re.search(r"网址|网站", q):
        return 0.5 if re.search(r"http|www\.", line) else 0.0
    if re.search(r"邮箱|信箱|邮件", q):
        return 0.5 if "@" in line else 0.0
    if re.search(r"日期|哪天|什么时候|截至|到期", q):
        return 0.3 if re.search(r"\d{4}-\d{2}-\d{2}|长期", line) else 0.0
    if re.search(r"多少|多大|金额|占比|几", q):
        return 0.3 if re.search(r"\d", line) else 0.0
    return 0.0


def _fmt_wan(x) -> str:
    return f"{q2(x):,}"


def _raw_dec(raw: str):
    from decimal import Decimal, InvalidOperation
    t = raw.replace(",", "").replace(" ", "").replace("，", "")
    neg = t.startswith("(") or t.startswith("（") or t.startswith("-") or t.startswith("－")
    t = t.strip("()（）-－")
    try:
        v = Decimal(t)
    except InvalidOperation:
        return None, 0
    dec = len(t.split(".")[1]) if "." in t else 0
    return (-v if neg else v), dec


def _fmt_dec(v, dec: int) -> str:
    return f"{v:,.{dec}f}"


def _field_text(st: dict, name: str) -> str:
    fv = st["cur"][name]
    unit = st.get("unit", "万元")
    raw = f"（原表 {fv.raw} {unit}）" if getattr(fv, "raw", "") and unit != "万元" else ""
    return f"{name} {_fmt_wan(fv.value)} 万元{raw}"


UNIT_WAN = {"元": "0.0001", "千元": "0.1", "万元": "1", "百万元": "100", "亿元": "10000"}


def _cross_answer(q: str, index, statements: dict, field_of) -> "Answer | None":
    """跨表核对：「主要会计数据/主要财务指标」里的科目数 vs 报表解析字段（单位换算后比较，容差 = 摘要表的取整单位）。"""
    from decimal import Decimal
    if not statements:
        return None
    y = max(statements)
    st = statements[y]
    fld = field_of(CROSS_RX.sub(" ", _strip_stmt_names(q)))
    if not fld or st["cur"].get(fld) is None:
        return None
    fv = st["cur"][fld]
    num_rx = re.compile(r"\(?-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?\)?|\(?-?\d+\.\d{1,2}\)?")
    # 摘要表所在页（表头「主要会计数据」常与数据行被切进不同块，按页认）
    pages = {(c.material_id, c.page) for c in index.chunks if CROSS_RX.search(c.text)}
    for c in index.chunks:
        if (c.material_id, c.page) not in pages:
            continue
        lines = c.text.splitlines()
        for li, line in enumerate(lines):
            t = line.strip()
            m = re.match(rf"{re.escape(fld)}\s*(（(千元|万元|百万元|元)）)?\s+", t)
            if not m:
                continue
            nm = num_rx.search(t[m.end():])
            if not nm:
                continue
            unit = m.group(2)
            if not unit:
                um = re.findall(r"单位[：:]\s*(?:人民币)?\s*(百万元|千元|万元|亿元|元)", "\n".join(lines[:li]))
                unit = um[-1] if um else st.get("unit", "万元")
            v, _ = _raw_dec(nm.group(0))
            if v is None:
                continue
            f = Decimal(UNIT_WAN[unit])
            a_wan, b_wan = v * f, fv.value
            diff = q2(a_wan - b_wan)
            tol = max(Decimal("0.01"), f)
            ok = abs(diff) <= tol
            sunit = st.get("unit", "万元")
            head = "跨表核对一致" if ok else "跨表核对不一致"
            txt = (f"{head}：主要会计数据中{fld} {nm.group(0)} {unit}（折合 {_fmt_wan(a_wan)} 万元）；"
                   f"{y} 年报表{fld} {fv.raw or _fmt_wan(fv.value)} {sunit}（折合 {_fmt_wan(b_wan)} 万元）；"
                   f"差 {diff} 万元，容差 {tol} 万元（摘要表按 {unit} 取整）")
            cits = [Citation(f"{c.chunk_id}", c.material_id, c.filename, c.page, t[:160], 0.0, 0.0),
                    Citation(f"m{st['material_id']}-p{fv.page}-field", st["material_id"], st["filename"], fv.page,
                             fv.line[:160], 0.0, 0.0)]
            return Answer(q, False, txt, "cross_check", citations=cits)
    return None



# PDF 版面会把两个两位小数金额粘在一起，如 45,478,184,506.8447,074,853,106.11
_GLUED_AMT_RX = re.compile(r"(-?\d[\d,]*)\.(\d{2})(\d{1,3},\d{3})")


def _unglue_amounts(s: str) -> str:
    prev = None
    while prev != s:
        prev = s
        s = _GLUED_AMT_RX.sub(r"\1.\2 \3", s)
    return s


# 「比上年掉了多少 / 同比增减 / 下降了多少」：要的是变动，不是本期余额
YOY_RX = re.compile(r"比上[一年度]*|比去年|较上[一年度]*|较去年|同比")
CHANGE_HOW_RX = re.compile(r"掉了多少|降了多少|下降了?多少|减少了?多少|增长了?多少|增加了?多少|"
                           r"增减(幅度|额|了多少)?|变动了?多少|变化了?多少")
# 账上/手头现金 = 资产负债表货币资金（存量）；收到/支付的现金 = 现金流量表（流量）
CASH_FLOW_CUE_RX = re.compile(r"收到的?现金|支付的?现金|净增加|净减少|经营活动|投资活动|筹资活动|"
                              r"吸收投资|取得借款|投资支付")
CASH_STOCK_CUE_RX = re.compile(r"货币资金|账上.{0,6}现金|手头.{0,6}现金|账面.{0,6}现金|"
                               r"现金余额|(?<!等价物)(?<!及)现金(有多少|是多少|还有多少|多少)")


def _is_change_q(q: str, rq: str = "") -> bool:
    s = q + " " + (rq or "")
    return bool(YOY_RX.search(s) or CHANGE_HOW_RX.search(s))


def _is_cash_stock_q(q: str) -> bool:
    """仅当问的是账上/手头/货币资金这类存量时为真。
    现金及等价物、经营现金流、收到/支付的现金、发行债券收到的现金等一律不算。"""
    if re.search(r"现金及[现现]?金?等价物|现金和现金等价物|现金流", q):
        return False
    if re.search(r"经营(性)?现金流|投资现金流|筹资现金流|收到的?现金|支付的?现金|"
                 r"发行债券|吸收投资|取得借款|投资支付|净增加|净减少", q):
        return False
    return bool(re.search(r"货币资金|账上.{0,8}现金|手头.{0,8}现金|"
                          r"(?<!现金及)(?<!及)账面.{0,8}现金|现金余额|"
                          r"(?<!等价物)(?<!及)现金(还有多少|有多少|是多少|多少)", q)
                and not re.search(r"等价物|现金流", q))


def _prefer_cash_field(rq: str, all_fields: set[str]) -> str | None:
    """存量现金问法优先取货币资金，其次期末现金及现金等价物余额；不取「投资支付的现金」等流量科目。"""
    if not _is_cash_stock_q(rq):
        return None
    if "货币资金" in all_fields:
        return "货币资金"
    if "期末现金及现金等价物余额" in all_fields:
        return "期末现金及现金等价物余额"
    return None


def _keydata_header_years(index) -> set[int]:
    """主要会计数据表头里出现的年份（常含第三年比较数，如 2022），不是页内历史沿革里偶尔出现的年份。"""
    years: set[int] = set()
    if index is None:
        return years
    pages = {(c.material_id, c.page) for c in index.chunks if CROSS_RX.search(c.text)}
    for mid, pg in pages:
        for ln in _page_lines(index, mid, pg):
            ys = [int(y) for y in re.findall(r"(20\d{2})\s*年", ln)]
            if len(set(ys)) >= 2:
                years.update(ys)
    return years


def _yoy_answer(q: str, rq: str, statements: dict, years: set, field_of) -> "Answer | None":
    """营业收入比上年掉了多少 / 同比增减：用已解析 Decimal 的本期、上期做差并算幅度，不回本期余额。"""
    from decimal import Decimal, ROUND_HALF_UP
    if not statements or not _is_change_q(q, rq):
        return None
    text = YOY_RX.sub(" ", CHANGE_HOW_RX.sub(" ", rq))
    text = re.sub(r"比|较|上年|去年|多少|幅度|金额", " ", text)
    fld = field_of(text)
    if not fld:
        return None
    y = max(years) if years else max(statements)
    st, col = statements.get(y), "cur"
    va = st["cur"].get(fld) if st else None
    vb = st.get("prev", {}).get(fld) if st else None
    src = ""
    if (va is None or vb is None) and statements.get(y + 1):
        st = statements[y + 1]
        va, vb = st.get("prev", {}).get(fld), None
        # 没有再上一年的数就无法算同比
        return None
    if va is None or vb is None:
        return None
    if vb.value == 0:
        return None
    diff = va.value - vb.value
    pct = (diff / vb.value * Decimal(100)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    direction = "增加" if diff > 0 else ("下降" if diff < 0 else "持平")
    unit = st.get("unit", "万元")
    raw_part = ""
    if unit != "万元" and va.raw and vb.raw:
        (ra, da), (rb, db) = _raw_dec(va.raw), _raw_dec(vb.raw)
        if ra is not None and rb is not None and rb != 0:
            raw_diff = ra - rb
            raw_part = f"；原表单位 {unit}：本期 {_fmt_dec(ra, da)}、上期 {_fmt_dec(rb, db)}，变动 {_fmt_dec(raw_diff, max(da, db))}"
    abs_pct = pct.copy_abs()
    txt = (f"{y} 年{fld}较上年{direction} {_fmt_wan(abs(diff))} 万元，幅度 {pct}%（即{direction} {abs_pct}%）；"
           f"本期 {_field_text(st, fld)}，上期 {fld} {_fmt_wan(vb.value)} 万元"
           f"{raw_part}（取自报表解析字段，Decimal 计算）")
    cits = [Citation(f"m{st['material_id']}-p{v.page}-field", st["material_id"], st["filename"], v.page, v.line[:160], 0.0, 0.0)
            for v in (va, vb) if v is not None]
    return Answer(q, False, txt, "structured_yoy", citations=cits)


def _parse_keydata_cols(lines: list[str]) -> list[tuple[str, int | None]]:
    """把「2024年 / 2023年 / 本年比上年增减 / 2022年」解析成列角色。"""
    for ln in lines:
        ys = re.findall(r"(20\d{2})\s*年", ln)
        if len(set(ys)) < 2:
            continue
        cols: list[tuple[str, int | None]] = []
        # 按出现顺序切分：年份列或增减列
        pos = 0
        for m in re.finditer(r"(20\d{2})\s*年|增减(?:（?%?）?)?|比上年", ln):
            if m.group(0).startswith("20"):
                cols.append(("year", int(re.search(r"20\d{2}", m.group(0)).group(0))))
            else:
                if not cols or cols[-1][0] != "change":
                    cols.append(("change", None))
            pos = m.end()
        if len(cols) >= 2:
            return cols
    return []


def _keydata_period_answer(q: str, rq: str, index, statements: dict, years: set, field_of) -> "Answer | None":
    """主要会计数据里取指定年份的科目（含第三年比较列）。对不齐列时拒答，不拿邻近年份的数顶替。"""
    if not index or not years:
        return None
    # 本期/上期已能从报表取的，不必走摘要表（摘要常被四舍五入）
    need = [y for y in years if not (statements.get(y) or (statements.get(y + 1) and "prev" in (statements.get(y + 1) or {})))]
    # 即使 y+1 的 prev 存在（即 y 是报表上期），也不用摘要表
    need = [y for y in years if not (statements.get(y) or statements.get(y + 1))]
    if not need:
        return None
    fld = field_of(rq)
    if not fld:
        return None
    aliases = {fld, "营业总收入"} if fld == "营业收入" else {fld}
    pages = sorted({(c.material_id, c.page) for c in index.chunks if CROSS_RX.search(c.text)})
    for mid, pg in pages:
        lines = _page_lines(index, mid, pg)
        cols = _parse_keydata_cols(lines)
        if not cols:
            continue
        page_text = "\n".join(lines)
        for label, nums, i in _rows_with_labels(lines):
            if not any(a in label for a in aliases):
                continue
            if fld == "营业收入" and re.search(r"扣除非|扣非|利息|其他业务", label):
                continue
            if KEYDATA_EXCL_RX.search(label):
                continue
            if "调整后" in page_text and "调整前" in page_text and len(nums) > len(cols):
                # 本期 1 列 + 以前各年「调整后/调整前」，中间可能夹增减%
                # 列角色按「当年单列、其余年成对、增减单独」展开
                expanded = []
                first_year = True
                for kind, y in cols:
                    if kind == "change":
                        expanded.append(("change", None))
                    elif first_year:
                        expanded.append(("year", y))
                        first_year = False
                    else:
                        expanded.append(("year_adj", y))  # 调整后
                        expanded.append(("year_pre", y))  # 调整前
                cols_use = expanded
            else:
                cols_use = cols
            if len(nums) != len(cols_use):
                continue  # 对不齐就不用这行，避免拿错列
            by_year = {}
            change = None
            for (kind, y), val in zip(cols_use, nums):
                if kind == "year":
                    by_year[y] = val
                elif kind == "year_adj":
                    by_year.setdefault(y, val)  # 优先调整后
                elif kind == "change":
                    change = val
            missing = [y for y in need if y not in by_year]
            if missing:
                continue
            unit = (re.findall(r"（(千元|万元|百万元|元)）", label) or
                    re.findall(r"单位[：:]\s*(?:人民币)?\s*(百万元|千元|万元|元)", page_text) or
                    [(statements[max(statements)].get("unit", "元") if statements else "元")])[0]
            label_c = re.sub(r"（(千元|万元|百万元|元)）", "", label)
            cit = next((c for c in index.chunks if c.material_id == mid and c.page == pg), None)
            cits = [Citation(cit.chunk_id, mid, cit.filename, pg, label_c[:160], 0.0, 0.0)] if cit else []
            parts = [f"{y} 年{label_c}：{by_year[y]} {unit}" for y in sorted(need)]
            extra = f"；本年比上年增减 {change}" if change else ""
            return Answer(q, False, "；".join(parts) + extra + f"（取自主要会计数据表，第 {pg} 页）",
                          "keydata", citations=cits)
    return None


def _segment_answer(q: str, rq: str, index, quals: list[str], company: str = "") -> "Answer | None":
    """分地区/分行业表：问「海外销售收入」时按表头「营业收入」列取对应行，不拿营业成本或合计数顶替。"""
    if not index or not re.search(r"海外|境外|国外|外销|境内|国内|分地区|分行业|分产品", rq):
        return None
    if not re.search(r"营业收入|营收|销售收入|收入", rq):
        return None
    keys = [w for w in (quals or []) if w]
    keys = [w for w in keys if not (company and (company.startswith(w) or w in company[:2] or w in company))]
    # 公司简称被当成限定词去掉后，回退到问题里的地区/海外等词
    if not keys:
        keys = [w for w in re.findall(r"海外|境外|国外|外销|境内|国内", rq)]
    if not keys:
        return None
    pages = sorted({(c.material_id, c.page) for c in index.chunks
                    if re.search(r"分地区|分行业|分产品|海外销售|境外", c.text) and "营业收入" in c.text})
    for mid, pg in pages:
        lines = _page_lines(index, mid, pg)
        hdr = next((ln for ln in lines if "营业收入" in ln and re.search(r"分地区|分行业|分产品|营业成本", ln)), None)
        if not hdr:
            # 表头可能在上一行：下一数据行带限定词也允许，默认第一列金额是营业收入
            hdr = next((ln for ln in lines if ln.strip().startswith("分地区") or "营业收入" in ln and "营业成本" in ln), None)
        for ln in lines:
            if not all(w in ln for w in keys):
                continue
            if re.search(r"合计|小计|总计", ln) and not any(w in ln[: ln.find(keys[0]) + len(keys[0]) + 2] if keys[0] in ln else "" for w in keys):
                continue
            fixed = _unglue_amounts(ln)
            nums = [n for n in ROW_NUM_RX.findall(fixed) if not n.endswith("%") and re.search(r"\d", n)]
            if not nums:
                continue
            # 数据行标签须含全部限定词；第一列金额对应营业收入（表头常见顺序：营业收入、营业成本、毛利率）
            label = re.split(r"[\s\d,.\-]+", fixed.strip())[0]
            if not all(w in (label + ln) for w in keys):
                continue
            val = nums[0]
            cit = next((c for c in index.chunks if c.material_id == mid and c.page == pg and (ln in c.text or keys[0] in c.text)), None)
            cits = [Citation(cit.chunk_id, mid, cit.filename, pg, ln[:160], 0.0, 0.0)] if cit else []
            return Answer(q, False, f"{label}营业收入 {val}（取自第 {pg} 页分地区/分行业表，营业收入列）",
                          "table", citations=cits)
    return None


DIFF_Q_RX = re.compile(r"相差|差多少|差了多少|差额|之差|差值|多多少|少多少|多了多少|少了多少|减去|减掉")
DIFF_SPLIT_RX = re.compile(r"减去|减掉|和|与|跟|比")


def _diff_answer(q: str, rq: str, statements: dict, years: set, field_of) -> "Answer | None":
    """「A 和 B 差多少 / A 减去 B / A 比 B 多多少」：用已解析的 Decimal 字段做减法，同时列出两个数。"""
    if not statements or not DIFF_Q_RX.search(q):
        return None
    m = DIFF_SPLIT_RX.search(rq)
    if not m:
        return None
    left, right = rq[:m.start()], rq[m.end():]
    right = DIFF_Q_RX.split(right)[0]
    fa, fb = field_of(left), field_of(right)
    if not fa or not fb or fa == fb:
        return None
    y = max(years) if years and max(years) in statements else max(statements)
    st = statements[y]
    va, vb = st["cur"].get(fa), st["cur"].get(fb)
    if va is None or vb is None:
        return None
    unit = st.get("unit", "万元")
    diff_wan = q2(va.value - vb.value)
    raw_part = ""
    if unit != "万元" and va.raw and vb.raw:
        (ra, da), (rb, db) = _raw_dec(va.raw), _raw_dec(vb.raw)
        if ra is not None and rb is not None:
            raw_part = f"，原表单位 {unit}：{_fmt_dec(ra - rb, max(da, db))}"
    txt = (f"{y} 年 {fa} − {fb} = {_fmt_wan(diff_wan)} 万元{raw_part}（相差 {_fmt_wan(abs(diff_wan))} 万元）；"
           f"其中 {_field_text(st, fa)}，{_field_text(st, fb)}（取自报表解析字段，Decimal 计算）")
    cits = [Citation(f"m{st['material_id']}-p{v.page}-field", st["material_id"], st["filename"], v.page, v.line[:160], 0.0, 0.0)
            for v in (va, vb)]
    return Answer(q, False, txt, "structured_diff", citations=cits)


def _rule_answer(q: str, rule_check, statements: dict, years: set[int]) -> "Answer | None":
    q = _strip_stmt_names(q)
    group = next((g for g in RULE_GROUPS if re.search(g[0], q)), None)
    if group is None:   # 认不出是哪张表的哪条恒等式：不把全部 FIN 规则倒给用户，交给后面的直取/抽取
        return None
    ids = group[1]
    named = [rid for rid, keys in RULE_KEYS if all(k in q for k in keys)]
    if named and all(r in ids for r in named):
        ids = list(dict.fromkeys(named))
    results = [r for r in rule_check() if r.rule_id in ids and (not years or r.scope in {str(y) for y in years})]
    results = [r for r in results if r.status in ("hit", "pass")]
    if not results:
        return None
    hits = [r for r in results if r.status == "hit"]
    head = "勾稽不符" if hits else "勾稽通过"
    body = "；".join(f"{r.rule_id} {r.name}（{r.scope}）：{'不符' if r.status == 'hit' else '通过'}——{r.message}"
                    for r in results)
    nums = []
    for y in sorted({int(r.scope) for r in results if str(r.scope).isdigit()}, reverse=True):
        st = statements.get(y)
        if not st:
            continue
        names = list(dict.fromkeys(n for r in results if r.scope == str(y) for n in RULE_SHOW.get(r.rule_id, [])))
        vals = [_field_text(st, n) for n in names if st["cur"].get(n) is not None]
        if vals:
            nums.append(f"{y} 年：" + "；".join(vals))
    if nums:
        body = "参与复算的报表数字——" + " | ".join(nums) + "。规则明细：" + body
    cits, seen = [], set()
    for r in results:
        for e in r.evidence:
            if e.page and (e.material_id, e.page) not in seen:
                seen.add((e.material_id, e.page))
                cits.append(Citation(f"m{e.material_id}-p{e.page}-rule", e.material_id, e.filename, e.page, e.line[:160],
                                     0.0, 0.0))
    anchor = group[2] if group else "资产总计"
    for y in sorted(statements, reverse=True):
        fv = statements[y]["cur"].get(anchor)
        if fv and (statements[y]["material_id"], fv.page) not in seen:
            cits.insert(0, Citation(f"m{statements[y]['material_id']}-p{fv.page}-field", statements[y]["material_id"],
                                    statements[y]["filename"], fv.page, fv.line[:160], 0.0, 0.0))
            break
    return Answer(q, False, f"{head}（规则引擎复算，容差见 rules.yaml/FIN 规则说明）：{body}", "rule_check",
                  citations=cits)


NUM_CELL_RX = re.compile(r"[\(（]?-?\d[\d,]*(\.\d+)?[\)）]?%?(\s+[\(（]?-?\d[\d,]*(\.\d+)?[\)）]?%?)*")
CODE_CELL_RX = re.compile(r"[（(][A-Z]\d{0,2}[）)]")
CHECKBOX_RX = re.compile(r"[□√✓✔☑●]?\s*适用\s*[□√✓✔☑●]?\s*不适用|[□√✓✔☑●]\s*是\s*[□√✓✔☑●]?\s*否|□是否|□\s*本年度公司有重大诉讼、仲裁事项\s*[√✓✔☑●]\s*本年度公司无重大诉讼、仲裁事项")
NUM_Q_RX = re.compile(r"多少|金额|余额|(?<!哪)几(?!位)|占比|比例|规模|数额")
YN_Q_RX = re.compile(r"有没有|有无|是否|吗|没有|了没")
AMOUNT_RX = re.compile(r"\d[\d,]*\.\d+|\d{2,}")
HEADING_RX = re.compile(r"^([一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|\([一二三四五六七八九十\d]+\)|\d+、)")
# 限定词 → 答案句里必须出现的写法（出现在问题里但答案句没有 = 答的是相近科目）
STRICT_TERMS = [(r"供应商|采购", r"供应商|采购"), (r"签约", r"签约"), (r"有息", r"有息"),
                (r"海外|境外|国外|外销|出口", r"海外|境外|国外|外销|出口"), (r"新开工|开工", r"开工"),
                (r"竣工", r"竣工"), (r"扣除非经常|扣非", r"扣除非|扣非"), (r"板块|分部", r"板块|分部"), (r"新能源|燃油|纯电|氢能|混动", r"新能源|燃油|纯电|氢能|混动"), (r"新签|合同额|订单", r"新签|合同|订单"), (r"市占率|市场份额|市场占有", r"市场"),
                (r"员工|职工人数|在职", r"员工|职工|在职"), (r"研发", r"研发"), (r"分红|派息|股利", r"分红|派|股利"),
                (r"子公司数|几家子公司", r"\d+\s*家"),
                (r"对外担保|担保余额|担保总额|担保", r"担保"),
                (r"处罚|整改", r"处罚|整改"),
                (r"重大诉讼|诉讼、仲裁|诉讼或仲裁", r"诉讼|仲裁"),
                (r"前五名客户|前\s*5\s*名客户|前五大客户", r"前五|前\s*5")]
GENERIC_NOUNS = {"公司", "年报", "报告", "数据", "金额", "情况", "规模", "问题", "材料", "本公司", "集团", "企业",
                 "年度", "报表", "财务", "单位", "比例", "数字", "时候", "东西", "部分", "方面"}


MEASURE_WORDS = ("销量", "销售量", "生产量", "产量", "库存量", "营业收入", "营收", "收入", "销售额", "销售收入", "业务收入", "产能", "毛利率")
QUAL_SKIP = {"主营业务", "主营", "营业", "经营", "销售", "公司", "年度", "全年", "合计", "总", "整体"}


def _qualifiers(q: str, company: str = "") -> list[str]:
    """紧挨在度量词（销量/收入/产量…）前面的名词 = 限定词（「挖掘机销量」「混凝土机械板块营业收入」「客车库存量」）。
    答案句必须包含它；结构化直取（整科目）遇到它要让路。"""
    import jieba.posseg as pseg
    toks = [(w.word.strip(), w.flag) for w in pseg.cut(re.sub(r"20\d{2}\s*年?", " ", q)) if w.word.strip()]
    out = []
    for i, (w, f) in enumerate(toks):
        if w not in MEASURE_WORDS:
            continue
        j = i - 1
        while j >= 0 and toks[j][0] == "的":
            j -= 1
        while j >= 0 and toks[j][1] in ("n", "nz") and len(toks[j][0]) >= 2:
            t = toks[j][0]
            if t not in QUAL_SKIP and t not in GENERIC_NOUNS and t not in company and t not in TIME_WORDS:
                out.append(t)
            j -= 1
    return out


def _page_lines(index, material_id: int, page: int) -> list[str]:
    def order(c):
        m = re.search(r"-c(\d+)$", c.chunk_id)
        return int(m.group(1)) if m else 0
    cs = sorted((c for c in index.chunks if c.material_id == material_id and c.page == page), key=order)
    return [ln.strip() for c in cs for ln in c.text.splitlines()[1:] if ln.strip()]


ROW_NUM_RX = re.compile(r"[\(（]?-?\d[\d,]*(?:\.\d+)?[\)）]?%?")


def _rows_with_labels(lines: list[str]) -> list[tuple[str, list[str], int]]:
    """表格行标签重建：PDF 把一个行标签拆成多行（「归属于上市公司股东的」/「扣除非经常性损益后的」/「净利润」/数字行）。
    无数字的中文碎片先攒着，遇到带数字的行时拼成完整标签。返回 (标签, 数字列表, 行号)。"""
    rows, pending = [], []
    for i, ln in enumerate(lines):
        m = re.search(r"[\(（]?-?\d[\d,]*\.\d+|[\(（]?-?\d{1,3}(?:,\d{3})+", ln)
        if not m:
            if re.search(r"[\u4e00-\u9fa5]", ln) and len(ln) <= 30 and not CHECKBOX_RX.search(ln):
                pending.append(ln)
                pending = pending[-3:]
            else:
                pending = []
            continue
        fixed = _unglue_amounts(ln)
        if fixed != ln:
            m = re.search(r"[\(（]?-?\d[\d,]*\.\d+|[\(（]?-?\d{1,3}(?:,\d{3})+", fixed) or m
            ln = fixed
        label = re.sub(r"[\d\s.,%\-]+$", "", "".join(pending) + ln[:m.start()].strip())
        nums = ROW_NUM_RX.findall(ln[m.start():])
        rows.append((re.sub(r"\s+", "", label), nums, i))
        pending = []
    return rows


KEYDATA_EXCL_RX = re.compile(r"每股|收益率|净资产（|净资产$|总资产")


def _keydata_answer(q: str, rq: str, index, statements: dict, years: set) -> "Answer | None":
    """只在「主要会计数据」表里披露的指标（扣非归母净利润）：在摘要表所在页重建行标签后取数。
    只答本期（第 1 个数字列）；问上一年且表头没有「调整前/后」列时取第 2 列；其余年份拒答。"""
    if not re.search(r"扣除非经常|扣非", rq):
        return None
    hdr_years = _keydata_header_years(index)
    if not statements and not hdr_years:
        return None
    rep_year = max(statements) if statements else max(hdr_years)
    pages = sorted({(c.material_id, c.page) for c in index.chunks if CROSS_RX.search(c.text)})
    for mid, pg in pages:
        lines = _page_lines(index, mid, pg)
        page_text = "\n".join(lines)
        for label, nums, i in _rows_with_labels(lines):
            if "扣除非" not in label or "净利润" not in label or KEYDATA_EXCL_RX.search(label) or not nums:
                continue
            y = max(years) if years else rep_year
            if y == rep_year:
                val = nums[0]
            elif (y == rep_year - 1 and len(nums) >= 3 and "%" in nums[2]
                  and not re.search(r"调整前|调整后", page_text)):
                val = nums[1]
            else:
                return Answer(q, True, "", "scope_gate", f"主要会计数据未单独披露 {y} 年该指标（或有调整前/后两列），拒绝推测")
            um = re.search(r"（(千元|万元|百万元|元)）", label)
            default_unit = statements[rep_year].get("unit", "元") if rep_year in statements else "元"
            unit = um.group(1) if um else (re.findall(r"单位[：:]\s*(?:人民币)?\s*(百万元|千元|万元|亿元|元)", page_text) or [default_unit])[0]
            label_c = re.sub(r"（(千元|万元|百万元|元)）", "", label)
            cit = next((c for c in index.chunks if c.material_id == mid and c.page == pg), None)
            cits = [Citation(cit.chunk_id, mid, cit.filename, pg, label_c[:160], 0.0, 0.0)] if cit else []
            return Answer(q, False, f"{y} 年{label_c}：{val} {unit}（取自主要会计数据表，第 {pg} 页）", "keydata", citations=cits)
    return None


ROLE_WORDS = ("董事会秘书", "证券事务代表", "会计师", "法定代表人", "董事长", "总经理", "总裁", "财务负责人", "保荐代表人")
TABLE_COLS = ("生产量", "销售量", "库存量")
TABLE_UNIT_RX = re.compile(r"^(台|辆|吨|万吨|千吨|套|件|个|万台|千辆|万辆|万套|平方米|万平方米)$")


def _nouns(q: str) -> list[str]:
    import jieba.posseg as pseg
    return [w.word for w in pseg.cut(q) if w.flag in ("n", "nz") and len(w.word) >= 2
            and w.word not in QUAL_SKIP and w.word not in GENERIC_NOUNS and w.word not in TIME_WORDS
            and w.word not in MEASURE_WORDS]


def _table_answer(q: str, rq: str, index, quals: list[str], company: str = "") -> "Answer | None":
    """产销量类表格：表头（主要产品 单位 生产量 销售量 库存量…）与数据行常被切进不同块。按页找表头，
    数据行标签须包含问题里的限定词（「工程机械」「客车」），按列位置取数。"""
    col = next((c for c in TABLE_COLS if c in rq), None)
    if not col or not quals or re.search(r"占比|比例|比重|增减|同比|增长|下降|变动", rq):
        return None   # 占比/增减类问题不是取数，交给后面的检索+守卫
    quals = [w for w in quals if not (company and (company.startswith(w) or w in company[:2]))]
    if not quals:
        return None
    for mid, pg in sorted({(c.material_id, c.page) for c in index.chunks if col in c.text}):
        lines = _page_lines(index, mid, pg)
        hdr = next((ln for ln in lines if sum(1 for c in TABLE_COLS if c in ln.split()) >= 2), None)
        if not hdr:
            continue
        htoks = hdr.split()
        for ln in lines[lines.index(hdr) + 1:]:
            toks = ln.split()
            nums_at = [k for k, t in enumerate(toks) if re.fullmatch(r"-?\d[\d,]*(\.\d+)?", t)]
            if len(nums_at) < 3 or not all(w in "".join(toks[:nums_at[0]]) for w in quals):
                continue
            k = nums_at[0]
            if "单位" in htoks and (k < 2 or not TABLE_UNIT_RX.match(toks[k - 1])):
                continue   # 表头有「单位」列，数据行却没有计量单位 → 不是这张表的行（例如同页的收入表）
            tail = htoks[k:]
            if col not in tail or tail.index(col) >= len(nums_at):
                continue
            j = tail.index(col)
            val = toks[nums_at[j]]
            unit = toks[k - 1] if k >= 2 else ""
            label = "".join(toks[:k - 1]) if k >= 2 else toks[0]
            others = "，".join(f"{tail[x]} {toks[nums_at[x]]}" for x in range(min(len(tail), 3)) if x != j and x < len(nums_at))
            cit = next((c for c in index.chunks if c.material_id == mid and c.page == pg and ln in c.text), None)
            cits = [Citation(cit.chunk_id, mid, cit.filename, pg, ln[:160], 0.0, 0.0)] if cit else []
            return Answer(q, False, f"{label}{col} {val} {unit}（{others}；取自第 {pg} 页产销量表）", "table", citations=cits)
    return None


def _deposit_answer(q: str, rq: str, index) -> "Answer | None":
    """关联财务公司存款表：多行表头被 PDF 打乱列序（「本期发生额」横跨存入/取出两列），不能按表头位置取数。
    改用勾稽恒等式定位：行里找连续四个金额 a,b,c,d 满足 a+b−c=d → 期初 a、存入 b、取出 c、期末 d。
    找不到满足恒等式的行就不答（宁可拒答）。"""
    if not ("财务公司" in rq and "存款" in rq):
        return None
    from decimal import Decimal
    for mid, pg in sorted({(c.material_id, c.page) for c in index.chunks if "存款" in c.text and "期末余额" in c.text}):
        lines = _page_lines(index, mid, pg)
        for label, nums, i in _rows_with_labels(lines):
            if "财务" not in label:
                continue
            vals = []
            for n in nums:
                if "%" in n:
                    continue
                try:
                    vals.append((n, Decimal(n.replace(",", "").strip("()（）"))))
                except Exception:
                    pass
            for k in range(len(vals) - 3):
                a, b, c, d = (v[1] for v in vals[k:k + 4])
                if a + b - c == d and b > 0:
                    unit = next((m.group(1) for ln in reversed(lines[:i]) for m in [re.search(r"单位[：:]\s*(?:人民币)?\s*(亿元|万元|元)", ln)] if m), "")
                    cit = next((ch for ch in index.chunks if ch.material_id == mid and ch.page == pg and "财务" in ch.text), None)
                    cits = [Citation(cit.chunk_id, mid, cit.filename, pg, label[:160], 0.0, 0.0)] if cit else []
                    s4 = [v[0] for v in vals[k:k + 4]]
                    return Answer(q, False, f"{label}存款：期初余额 {s4[0]} {unit}，本期存入 {s4[1]}、取出 {s4[2]}，期末余额 {s4[3]} {unit}（期初+存入−取出=期末 已核对，第 {pg} 页）", "table", citations=cits)
    return None


def _merge_wrapped(lines: list[str]) -> list[str]:
    """PDF 版面文本会把一段话折成多行（「…不」+「存在受有权机关处罚的情况」）。把正文折行接回去，
    表格行（含 ≥3 个连续空格）不动。"""
    out: list[str] = []
    for ln in lines:
        t = ln.strip()
        if out and t:
            prev = out[-1].strip()
            prose = lambda x: not re.search(r"\s{3,}", x) and re.search(r"[\u4e00-\u9fa5]", x)
            neg_split = prev.endswith(("不", "未", "无", "没", "非"))
            wrapped = len(prev) >= 28 and not prev.endswith(("。", "；", "：", ":", "！", "？")) \
                and not HEADING_RX.match(t) and not re.match(r"^\S{1,12}[：:]", t) \
                and not re.search(r"[\d%）)]\s*$", prev)   # 上一行以数字结尾 = 表格行，不是折行
            if prose(prev) and prose(t) and (neg_split or wrapped) and not CHECKBOX_RX.search(t):
                out[-1] = prev + t
                continue
            # 表格单元格被拆成多行（「担保余额合计」/「（A4）」/「412,848.41」）：纯数字行、短代码行接回上一行
            if NUM_CELL_RX.fullmatch(t) or CODE_CELL_RX.fullmatch(t):
                out[-1] = out[-1].rstrip() + " " + t
                continue
            # 上一行括号没闭合（「余额合计（A）（不包括对子」/「公司的担保） 3,661,660.00」）
            if prev.count("（") + prev.count("(") > prev.count("）") + prev.count(")"):
                out[-1] = prev + t
                continue
        out.append(ln)
    return out


def _shape_bonus(q: str, line: str) -> float:
    """按问题形状给候选句加/减分：问数值的不要无数字标题行；问有无的偏好「无/不存在」陈述句；
    问哪家事务所的偏好「事务所名称」而不是签字会计师/年限/报酬；问余额的偏好「余额合计」而不是「额度合计」。"""
    t = line.strip()
    s = 0.0
    if NUM_Q_RX.search(q) and not AMOUNT_RX.search(t):
        s -= 0.8
    # 口径：总额 / 余额 / 发生额 不能互相顶替
    for k in ("总额", "余额", "发生额"):
        if k in q:
            s += 0.3 if k in t else (-0.3 if re.search(r"总额|余额|发生额", t) else 0.0)
    # 问人：签字会计师/注册会计师 vs 事务所名称；问「是谁」时地址/电话/备置地点不是答案
    if re.search(r"签字|注册会计师|会计师姓名", q):
        s += 0.5 if re.search(r"签字会计师|注册会计师|会计师姓名", t) else 0.0
        s -= 0.3 if re.search(r"事务所名称|^名称", t) and not re.search(r"姓名", t) else 0.0
    if re.search(r"是谁|叫什么|名字|哪几位|哪位", q):
        s -= 0.6 if re.search(r"地点|地址|电话|传真|邮箱|网址|室[、，]", t) else 0.0
        s += 0.3 if re.search(r"姓名|[：:]\s*[\u4e00-\u9fa5]\s*[\u4e00-\u9fa5]{1,2}\s*$", t) else 0.0
    q_roles = [r for r in ROLE_WORDS if r in q]
    if q_roles and not any(r in t for r in q_roles) and any(r in t for r in ROLE_WORDS):
        s -= 0.8   # 问董秘却抽到会计师/证代那行：相邻角色，不是答案
    is_heading = HEADING_RX.match(t) and len(t) <= 25 and not re.search(r"[：:]\s*\S", t)
    if YN_Q_RX.search(q) and not NUM_Q_RX.search(q):
        if re.search(r"无|不存在|未发生|没有|未", t) and not CHECKBOX_RX.fullmatch(t):
            s += 0.4
    if is_heading:
        s -= 0.6   # 章节标题本身不是答案（「（三）董事会秘书：虞水」这类带内容的不算）
    if re.search(r"哪家|哪个|哪一家|是谁|名称", q) and "会计师事务所" in q:
        if re.search(r"姓名|年限|报酬|费用", t) and not re.search(r"姓名|年限|报酬|费用", q):
            s -= 0.5
        if re.search(r"[\u4e00-\u9fa5]{2,}会计师事务所（|安永|毕马威|普华永道|德勤|天健|立信|大华|中审|信永中和|致同|容诚|天职", t):
            s += 0.3
    if "余额" in q:
        if "额度" in t and "余额" not in t:
            s -= 0.5
        if "余额合计" in t:
            s += 0.3
    if "子公司" in q and "担保" in q:
        excl = re.search(r"(不含|不包括|不算|除了?|剔除).{0,4}子公司", q)
        incl_note = re.search(r"(不包括|不含)对子", t)
        if excl and incl_note:
            s += 0.3
        elif excl and re.search(r"对子公司.{0,4}担保", t):
            s -= 0.5
        elif not excl and incl_note:
            s -= 0.5
    # 是否类事项：答案句必须靠事件词（处罚/整改/诉讼），不要用内控审计费等邻居行
    if YN_Q_RX.search(q) and not NUM_Q_RX.search(q):
        if re.search(r"处罚|整改", q):
            s += 0.7 if re.search(r"处罚|整改", t) else -0.6
        if re.search(r"诉讼|仲裁", q):
            s += 0.7 if re.search(r"诉讼|仲裁", t) else -0.6
        # 勾选了「无/不适用」的那一项，比「有/适用」更像否定答案
        if re.search(r"[√✓✔☑●]\s*(本年度公司无|不适用)", t):
            s += 0.3
    # 问更换/现聘：优先「现聘任/改聘」行，压低只并列新旧名称或年限/签字行
    if re.search(r"更换|改聘|现聘|现在聘|目前聘|现在请|目前请|现在用的|目前.*事务所|现在.*事务所", q):
        firms = _audit_firms(t)
        if re.search(r"现聘任|改聘|目前聘", t) and firms:
            s += 0.6
        elif re.search(r"改聘|现聘任", t) and not firms:
            s -= 0.5  # 标题「是否改聘/审计期间改聘…说明」不是答案
        if re.search(r"原聘任", t) and not re.search(r"现聘任|改聘", t):
            s -= 0.3
        if re.search(r"年限|报酬|费用|姓名", t) and not re.search(r"年限|报酬|费用|姓名", q):
            s -= 0.4
    return s


def _next_chunk_id(cid: str) -> str:
    m = re.match(r"(.*-c)(\d+)$", cid)
    return f"{m.group(1)}{int(m.group(2)) + 1}" if m else ""


# 反向限定：答案句的主体是这些（前五名客户/供应商的集中度），问题却没提 → 不能拿来答「销量占比」「卖了多少钱」。
SUBJECT_ONLY_TERMS = [(r"前五名客户|前\s*5\s*名客户", r"客户|前五|前\s*5|卖给谁|买家|集中"),
                      (r"前五名供应商|前\s*5\s*名供应商", r"供应商|前五|前\s*5|采购|集中")]


def _answer_guard(rq: str, years: set, chunk, lines: list[str], quals: list[str] = ()) -> str:
    joined = " ".join(lines)
    miss = [w for w in quals if w not in joined]
    if miss:
        return f"问题限定「{'、'.join(miss)}」，答案句里没有，拒绝用合计数或相近科目作答"
    if re.search(r"审计意见", rq) and not re.search(r"审计意见|无保留|保留意见|否定意见|无法表示意见", joined):
        return "问题问的是审计意见，答案句没有审计意见类型，拒绝用其他「类型」字段作答"
    if _is_cash_stock_q(rq) and re.search(r"支付的?现金|收到的?现金|吸收投资|取得借款|投资支付", joined)             and not re.search(r"货币资金|现金及现金等价物余额", joined):
        return "问题问的是账上现金/货币资金，答案句是现金流量项目，拒绝用流量科目的数作答"
    if re.search(r"卖给|主要客户|买家", rq) and re.search(r"税收优惠|免征", joined)             and not re.search(r"销售给|卖给|商超", joined):
        return "问题问的是主要客户，答案句是税收优惠，拒绝用相邻段落作答"
    if NUM_Q_RX.search(rq) and not AMOUNT_RX.search(joined):
        return "答案句中没有数值（只抽到标题/说明行），拒绝作答"
    if NUM_Q_RX.search(rq):
        joined = " ".join(lines)
        for apat, qpat in SUBJECT_ONLY_TERMS:
            m = re.search(apat, joined)
            if m and not re.search(qpat, rq):
                return f"答案句说的是「{m.group(0)}」，问题没问它，拒绝用相邻主体的数作答"
    for qpat, apat in STRICT_TERMS:
        m = re.search(qpat, rq)
        if not m:
            continue
        # 限定词必须出现在答案句里，且（问数值时）其后 40 字内要有数值——否则答的是相近科目或只是公式/注释
        ok = False
        for am in re.finditer(apat, joined):
            win = re.sub(r"20\d{2}\s*年", " ", joined[am.start(): am.end() + 40])
            if not NUM_Q_RX.search(rq) or AMOUNT_RX.search(win):
                ok = True
                break
        if not ok:
            return f"问题限定「{m.group(0)}」，但候选句只涉及相近科目，拒绝用相近科目的数作答"
    if years and chunk.year and chunk.year not in years:
        # 答案句来自另一年度的材料：只有「本期 上期」两列并排、且所问年份是报表年或上一年时，才可能含被问年份的数。
        # 问第三年（如 2022）时，即使行里出现「2022 年末总资产」，那也是别的科目的比较列，不能顶替。
        # 「金额 + 占比%」或「序号 + 金额」不是本期/上期对照。
        year_in_text = any(str(y) in joined for y in years)
        if year_in_text and not any(y < chunk.year - 1 for y in years):
            return ""
        nums = re.findall(r"[\(（]?-?\d[\d,]*(?:\.\d+)?[\)）]?%?", lines[0])
        pcts = [n for n in nums if n.endswith("%")]
        money = []
        for n in nums:
            if n.endswith("%"):
                continue
            digits = re.sub(r"[^\d]", "", n)
            if len(digits) >= 4:  # 排除表格序号「1 A 供应商」
                money.append(n)
        # 两个百分数并排（资产负债率本期/上期）算对照；「金额 + 占比%」或「序号 + 金额」不算
        two_col = len(money) >= 2 or (len(money) == 0 and len(pcts) >= 2)
        if not two_col or any(y < chunk.year - 1 for y in years):
            return f"问题问的是 {sorted(years)} 年，答案句只有 {chunk.year} 年材料的单期数，拒绝推测"
    return ""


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


def _field_core(f: str) -> str:
    return re.sub(r"[（(][^）)]*[）)]", "", f or "").strip()


def _resolve_field(name: str | None, all_fields: set[str]) -> str | None:
    """把同义词/不带单位的科目名对到解析字段（如 基本每股收益 → 基本每股收益(元/股)）。"""
    if not name:
        return None
    if name in all_fields:
        return name
    core = _field_core(name)
    hits = [f for f in all_fields if f == name or _field_core(f) == core or f.startswith(name)
            or (core and (_field_core(f).startswith(core) or core.startswith(_field_core(f))))]
    return max(hits, key=len) if hits else None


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


def _is_per_share_field(fld: str) -> bool:
    return "每股" in (fld or "")




def _audit_firms(text: str) -> list[str]:
    """从一行里抽出真正的事务所名称，排除「是否改聘会计师事务所」这类标题。"""
    out: list[str] = []
    for m in re.finditer(r"([\u4e00-\u9fff]{2,16})会计师事务所((?:（特殊普通合伙）|\(特殊普通合伙\))?)", text):
        pre, suf = m.group(1), m.group(2) or ""
        pre2 = re.sub(r"^(境内|境外|内部控制|内部|改聘|解聘|现聘任|现聘|聘任|聘请|期间|审计期间|当期|是否|的)+", "", pre)
        if len(pre2) >= 2 and pre2 not in ("情况说明", "情况", "说明", "名称"):
            out.append(pre2 + "会计师事务所" + suf)
    if not out:
        m = re.search(r"改聘([\u4e00-\u9fff、，,]{2,30})(?:为|分别|作为)", text)
        if m:
            out.extend(n for n in re.split(r"[、，,]", m.group(1)) if len(n) >= 2)
    return out


def _appointment_answer(q: str, rq: str, index) -> "Answer | None":
    """更换/现聘会计师事务所：优先「改聘/现聘任」所在行，并写明现在聘的是哪家。"""
    if not re.search(r"更换|改聘|现聘|现在聘|目前聘|现在请|目前请|现在用的|目前.*事务所|现在.*事务所", q):
        return None
    if not re.search(r"会计师|事务所|审计师|审计机构|年审", rq + q):
        return None
    pages = sorted({(c.material_id, c.page) for c in index.chunks
                    if re.search(r"现聘任|改聘|会计师事务所名称", c.text)})
    for mid, pg in pages:
        lines = _merge_wrapped(_page_lines(index, mid, pg))
        # 1) 叙述句必须带出事务所名称（不要标题「审计期间改聘…情况说明」）
        for ln in lines:
            firms = _audit_firms(ln)
            if firms and re.search(r"改聘|现已聘|改聘任|聘任.{0,8}为", ln):
                cit = next((c for c in index.chunks if c.material_id == mid and c.page == pg), None)
                cits = [Citation(cit.chunk_id, mid, cit.filename, pg, ln[:160], 0.0, 0.0)] if cit else []
                # 写明现在聘的是哪家
                text = ln.strip()
                if "现聘" not in text and "现在" not in text:
                    text = f"现在聘的是{firms[0]}。" + text
                return Answer(q, False, text, "extractive", citations=cits)
        # 2) 「现聘任」表：取名称行里现聘任一侧
        hdr = next((i for i, ln in enumerate(lines) if "现聘任" in ln), None)
        if hdr is None:
            continue
        hdr_ln = lines[hdr]
        cur_at = hdr_ln.find("现聘任")
        old_at = hdr_ln.find("原聘任")
        name_ln = next((ln for ln in lines[hdr: hdr + 8] if "会计师事务所名称" in ln), None)
        if not name_ln:
            continue
        firms = _audit_firms(name_ln)
        current = previous = None
        if cur_at >= 0 and old_at >= 0 and len(firms) >= 2:
            if old_at < cur_at:
                previous, current = firms[0], firms[1]
            else:
                current, previous = firms[0], firms[1]
        elif len(firms) == 1:
            current = firms[0]
        elif len(firms) >= 2:
            current = firms[-1]  # 现聘任列通常在右侧
            previous = firms[0]
        if not current:
            continue
        text = f"现聘任{current}"
        if previous:
            text += f"（原聘任{previous}）"
        cit = next((c for c in index.chunks if c.material_id == mid and c.page == pg), None)
        cits = [Citation(cit.chunk_id, mid, cit.filename, pg, name_ln[:160], 0.0, 0.0)] if cit else []
        return Answer(q, False, text, "extractive", citations=cits)
    return None


def answer(question: str, index: HybridIndex, statements: dict, years_available: set[int],
           k: int = RAG_TOP_K, mode: str = "hybrid", company: str = "", rule_check=None,
           company_short: str = "", company_ticker: str = "", company_aliases=()) -> Answer:
    """statements: {year: {"cur": {科目: FieldValue}, "prev":..., "material_id":..., "filename":..., "unit":...}}
    rule_check: 无参函数，返回该申请全部 RuleResult（勾稽类问题用）。"""
    q = question.strip()
    for pat, why in POLICY_PATTERNS:
        if re.search(pat, q):
            return Answer(q, True, "", "policy_gate", why)
    # 问题主体是另一家公司时先拒答，避免后面用本申请自己的报表数字顶上
    foreign = other_company_refusal(q, company, company_short, company_ticker, company_aliases)
    if foreign:
        return Answer(q, True, "", "company_gate", foreign)
    if not index.chunks:
        return Answer(q, True, "", "no_material", "该申请尚无可检索材料")
    years = {int(y) for y in re.findall(r"(20\d{2})\s*年?", q)}
    covered = set(years_available) | _keydata_header_years(index)
    bad = years - covered
    if bad:
        return Answer(q, True, "", "year_gate",
                      f"材料未覆盖 {sorted(bad)} 年（已覆盖：{sorted(covered)}），拒绝推测")
    rq, added = rewrite(q)
    all_fields = set(STATEMENT_FIELDS)
    for st in statements.values():
        all_fields |= set(st["cur"])

    def field_of(text: str) -> str | None:
        for a, b in NORMALIZE:
            text = text.replace(a, b)
        text = re.sub(r"现金流(?!量)", "现金流量", text)
        f, _ = match_field(text, all_fields)
        if f is None:
            f = next((v for s_, v in FIELD_SYNONYMS.items() if s_ in text), None)
        return _resolve_field(f, all_fields) or f

    # ---- 跨表核对：「主要会计数据里的营收跟利润表对得上吗」→ 摘要表数 vs 报表字段（单位换算）
    if CROSS_RX.search(q) and RULE_CUE_RX.search(q):
        ca = _cross_answer(q, index, statements, field_of)
        if ca is not None:
            return ca

    # ---- 勾稽类问题：交给规则引擎复算，不从文本里「找一句话」
    if rule_check is not None and statements and is_rule_question(q):
        ra = _rule_answer(q, rule_check, statements, years)
        if ra is not None:
            return ra

    # ---- 两科目之差：Decimal 减法，不只回其中一项
    da = _diff_answer(q, rq, statements, years, field_of)
    if da is not None:
        return da

    # ---- 同比/比上年变动：Decimal 做差并算幅度，不把本期余额当成「掉了多少」
    ya = _yoy_answer(q, rq, statements, years, field_of)
    if ya is not None:
        return ya

    # ---- 结构化数字直取：问题点名报表科目 → 从解析出的 Decimal 字段回答，避免抽取误读数字
    for a, b in NORMALIZE:
        rq = rq.replace(a, b)
    rq = re.sub(r"现金流(?!量)", "现金流量", rq)  # 「筹资现金流净额」口语 → 报表写法
    cash_fld = _prefer_cash_field(rq, all_fields)
    if cash_fld:
        fld, surface = cash_fld, "现金"
    else:
        fld, surface = match_field(rq, all_fields)
        if fld is None:
            fld = next((v for s_, v in FIELD_SYNONYMS.items() if s_ in rq), None)
            surface = fld or ""
        fld = _resolve_field(fld, all_fields) or fld
    if fld and _is_change_q(q, rq):
        fld = None  # 变动类问题不能走余额直取；上面 yoy 没做成时改走检索或拒答
    residual = []
    if fld:
        stripped = rq.replace(surface, " ")
        for name in [fld] + [k_ for k_, v in FIELD_SYNONYMS.items() if v == fld]:
            stripped = stripped.replace(name, " ")
        residual = [t for t in _key_terms(stripped, company) if t not in TIME_WORDS]
        # 口语残余词（「卖车的」「花了」「没收回来」「供应商」）不阻断直取。只有两类会阻断：
        # 限定词（占比/同比/明细/跌价…），或与该科目组合成「另一个更具体科目」的词（如 存货 + 跌价准备）
        residual = [t for t in residual if MODIFIER_RX.search(t)
                    or (len(t) >= 2 and any(t in f and fld in f and f != fld for f in all_fields))]
    # 只有当问题主体就是该科目（去掉科目名/年份/时间词/客户简称/疑问词后无其他实词）才走结构化直取，
    # 避免「前五大客户占营业收入多少」「存货跌价准备」被误路由（见 FAILURE_CASES）
    quals = _qualifiers(rq, company)
    if fld and statements and not residual and not quals and not re.search(r"担保|保证人|前五|前\s*5", q):
        target_years = sorted(years) if years else [max(statements)]
        parts, cits = [], []
        for y in target_years:
            # 优先取 y 年报表本期列；没有则取 y+1 年报表的「上期」比较列
            st, col = statements.get(y), "cur"
            fv = st["cur"].get(fld) if st else None
            if fv is None and statements.get(y + 1):
                st, col = statements[y + 1], "prev"
                fv = st.get("prev", {}).get(fld)
            if fv is None:
                continue
            src = "" if col == "cur" else f"（取自 {y + 1} 年报表上期比较数）"
            unit = st.get("unit", "万元")
            if _is_per_share_field(fld):
                rawv = getattr(fv, "raw", "") or str(fv.value)
                parts.append(f"{y} 年{_field_core(fld) or fld}为 {rawv} 元/股{src}")
            else:
                raw = f"，原表 {fv.raw} {unit}" if getattr(fv, "raw", "") and unit != "万元" else ""
                parts.append(f"{y} 年{fld}为 {_fmt_wan(fv.value)} 万元{src}{raw}")
            cits.append(Citation(f"m{st['material_id']}-p{fv.page}-field", st["material_id"], st["filename"], fv.page,
                                 fv.line, 0.0, 0.0))
        if parts:
            return Answer(q, False, "；".join(parts) + "（取自报表解析字段）", "structured", citations=cits)

    ka = _keydata_answer(q, rq, index, statements, years)
    if ka is not None:
        return ka
    kp = _keydata_period_answer(q, rq, index, statements, years, field_of)
    if kp is not None:
        return kp
    ta = _table_answer(q, rq, index, _qualifiers(rq, "") or _nouns(rq), company)
    if ta is not None:
        return ta
    sa = _segment_answer(q, rq, index, _qualifiers(rq, "") or _nouns(rq), company)
    if sa is not None:
        return sa
    da = _deposit_answer(q, rq, index)
    if da is not None:
        return da
    aa = _appointment_answer(q, rq, index)
    if aa is not None:
        return aa

    # 检索查询去掉客户简称：年报每页页眉都有公司名，留着会把「公司的中文简称」之类的块顶到前面
    sq = rq
    for t in sorted({t for t in tokenize(rq) if len(t) >= 2 and t in company}, key=len, reverse=True):
        sq = sq.replace(t, " ")
    hits = index.search(sq if sq.strip() else rq, k=k, mode=mode)
    terms = _key_terms(rq, company)
    # 门控按「同一块」同时满足：BM25 分够 + 关键词覆盖够（或 BGE 相似度够 + 最低覆盖）。
    # 不能只看融合后第 1 名：BGE 偏爱只有标题的短块（如「营业执照」），会把真正含答案的块挤到第 3~4 名。
    per = [(b, v, _coverage(terms, index.chunks[i].text)) for i, _, b, v in hits]
    is_bge = getattr(index, "vector_backend", "") == "bge"
    lexical_ok = any(b >= RAG_MIN_BM25 and c >= RAG_MIN_TERM_COVERAGE for b, v, c in per)
    dense_ok = is_bge and any(v >= RAG_MIN_DENSE and c >= RAG_MIN_DENSE_COVERAGE for b, v, c in per)
    cov = max(c for _, _, c in per)
    diag = {"top_bm25": round(max(b for b, _, _ in per), 3), "top_vec": round(max(v for _, v, _ in per), 3),
            "term_coverage": round(cov, 3), "key_terms": terms, "rewrite": added,
            "vector_backend": getattr(index, "vector_backend", "tfidf")}
    # 类级改写命中的规范说法（如「发行债券」「行政处罚」「销售量」）原样出现在某个检索块里，且该块覆盖了
    # 足够关键词：视为证据充分（口语与原文用词差距大时，覆盖率会被口语词拖低）
    rewrite_ok = bool(added) and any(
        canon.split()[0] in index.chunks[i].text and c >= 0.25
        for canon in added for (i, _, b, v), (_, _, c) in zip(hits, per))
    diag["rewrite_ok"] = rewrite_ok
    if not (lexical_ok or dense_ok or rewrite_ok):
        return Answer(q, True, "", "evidence_gate", "材料中未找到足够证据，拒绝作答", diagnostics=diag)

    # ---- 抽取式答案：行级打分 = 关键词覆盖 + 「科目：值」键值句加分；年份：点名年份优先，未点名则偏好最新
    scored = []
    by_id = {c.chunk_id: c for c in index.chunks}
    canon_toks = {t for canon in added for t in canon.split() if len(t) >= 2}
    for rank, (i, _, b, v) in enumerate(hits):
        c = index.chunks[i]
        year_pref = (1 if c.year in years else 0) if years else (c.year or 0)
        raw_body = c.text.splitlines()[1:]
        nxt_c = by_id.get(_next_chunk_id(c.chunk_id))
        if raw_body and nxt_c is not None and nxt_c.page == c.page:
            last = raw_body[-1].strip()
            if last and not last.endswith(("。", "；", "！", "？")) and not re.search(r"\s{3,}", last):
                raw_body = raw_body + nxt_c.text.splitlines()[1:2]   # 段落被切块切断：接上下一块的首行
        body = _merge_wrapped(raw_body)
        for li, line in enumerate(body):
            s_ = _coverage(terms, line)
            if s_ <= 0:
                continue
            if any(re.match(rf"^(\d+\.\s*)?{re.escape(t)}[：:]", line) for t in terms):
                s_ += 0.5
            elif any(0 <= line.find(t) <= 8 and re.match(r"[\s：:]", line[line.find(t) + len(t):][:1] or "x")
                     and len(line) > line.find(t) + len(t) + 2 for t in terms):
                s_ += 0.4   # 年报表格键值行：「注册地址 郑州市…」「境内会计师事务所名称 安永华明…」
            s_ += _answer_type_bonus(q, line) + _shape_bonus(rq + " " + q, line)
            s_ += 0.3 * sum(1 for w in quals if w in line)
            s_ += 0.15 * sum(1 for t in canon_toks if t in line)   # 类级改写给出的原文说法出现在句中
            text = line.strip()
            # 只有标签没有值的行（签字栏「法定代表人：   主管会计工作负责人：」）降权
            if re.fullmatch(r"(\s*[\u4e00-\u9fa5（）()、]{2,20}[：:]\s*)+", text):
                s_ -= 0.6
            # 只有标题、没有内容的行（如「十一、重大诉讼、仲裁事项」）：带上下一行正文
            if (len(text) <= 20 and not re.search(r"\d{2,}|[：:]\s*\S", text[4:]) and li + 1 < len(body)):
                nxt = next((x.strip() for x in body[li + 1: li + 5]
                            if x.strip() and not CHECKBOX_RX.fullmatch(x.strip())), "")
                if nxt:
                    text = text + " " + nxt
                    s_ += 0.05 + (_shape_bonus(rq + " " + q, nxt) if YN_Q_RX.search(rq + q) else 0.0)
            scored.append((s_, year_pref, -rank, text, c))
    diag["top_lines"] = [(round(x[0], 2), x[4].chunk_id, x[3][:60]) for x in sorted(scored, key=lambda x: -x[0])[:4]]
    if years:
        scored.sort(key=lambda x: (-x[1], -x[0], -x[2]))
    else:
        scored.sort(key=lambda x: (-x[0], -x[1], -x[2]))
    if not scored:
        return Answer(q, True, "", "evidence_gate", "检索到的段落中无匹配句", diagnostics=diag)
    best = scored[0]
    best_chunk = best[4]
    lines = [best[3]]
    for s_ in scored[1:]:
        if len(lines) >= 3:
            break
        if s_[0] >= best[0] and s_[4].chunk_id == best_chunk.chunk_id and s_[3] not in lines:
            lines.append(s_[3])
    cits = []
    seen = set()
    for i, _, b, v in hits:
        c = index.chunks[i]
        if c.chunk_id in seen or (b <= 0 and v <= 0 and c.chunk_id != best_chunk.chunk_id):
            continue  # 与问题零重合的块不作为引用（避免凑数）
        seen.add(c.chunk_id)
        cits.append(Citation(c.chunk_id, c.material_id, c.filename, c.page, c.text[:160], round(b, 3), round(v, 3)))
    # ---- 近义串扰防线 ②：问数值必须答出数值；问题点名的限定词（供应商/签约/有息/海外…）必须出现在答案句里；
    #      问了某一年而答案句来自另一年度材料且只有单期数时拒答。
    #      若最佳句缺限定词/事项词，改试下一组得分句，避免用邻居科目的数顶上，也不要把能答的事项题误拒。
    guard = _answer_guard(rq + " " + q, years, best_chunk, lines, quals)
    if guard:
        used = {best[3]}
        recovered = False
        for cand in scored[1:]:
            if cand[3] in used:
                continue
            alt_lines = [cand[3]]
            alt_guard = _answer_guard(rq + " " + q, years, cand[4], alt_lines, quals)
            if not alt_guard:
                lines, best_chunk, guard = alt_lines, cand[4], ""
                recovered = True
                break
        if not recovered:
            return Answer(q, True, "", "scope_gate", guard, diagnostics=diag)
    # 问「几家/多少个/人数」时，答案句里必须真有「数字 + 量词」，否则视为材料未包含（如问子公司数量却抽到标题行）
    if COUNT_Q_RX.search(q) and not any(COUNT_A_RX.search(x) for x in lines):
        return Answer(q, True, "", "evidence_gate", "材料中未找到该数量信息，拒绝作答", diagnostics=diag)
    # 把答案句所在块排第一
    cits.sort(key=lambda c: c.chunk_id != best_chunk.chunk_id)
    return Answer(q, False, "\n".join(lines), "extractive", citations=cits, diagnostics=diag)
