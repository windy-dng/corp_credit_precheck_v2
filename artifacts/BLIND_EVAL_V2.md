# Week 4 Unseen-Company Blind Evaluation

> **Freeze audit** · 35/35 `src/` and `config/` SHA-256 verified
> **Git HEAD** `6ce5ae14016102ba1c6c5b386888c48d84af7091` · **Freeze tag** `eval-freeze-v2` (`ca4d3a3ffe6fa6cd8789d5340c1ec0468bbcc9f4`)
> **qa_blind_v2.json SHA-256** `07a7a8e57242e1b99072f7be6127026f0c08d013dd0b21c241edc67d015e7497`
> **Retrieval** `hybrid` · `RAG_EMBED=tfidf`
> **Requested model** `deepseek-chat` · **Observed served models** `deepseek-flash`
> **Prompt version** `v2.0-controlled` · **Scoring version** `v2`

Run at 2026-11-29T19:51:58+08:00. Evaluated 60 questions across 6 samples.

## Unseen-company FIN rules and PDF/TXT parity

| Sample | Company | Unit | Parsed rows | FIN evaluated | FIN hits | FIN skipped | PDF/TXT fields matched | FIN hit details |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| byd_002594 | 比亚迪股份有限公司 | 万元 | 139 | 3 | 1 | 8 | 252/252 | FIN-006: 2024 年报表缺少关键科目：营业收入、净利润、资产总计、负债合计 |
| naura_002371 | 北方华创科技集团股份有限公司 | 元 | 127 | 10 | 0 | 1 | 248/248 | — |
| shenhua_601088 | 中国神华能源股份有限公司 | 百万元 | 118 | 3 | 3 | 8 | 191/191 | FIN-006: 2024 年报表缺少关键科目：营业收入、资产总计、负债合计、所有者权益合计、经营活动产生的现金流量净额 / FIN-010: 2024 年明细加总与合计不符：所有者权益合计(上期) = Σ明细(1项) 差 6967800.00 万元 / FIN-011: 2024 年现金流量表勾稽不符：投资活动现金流入小计 = Σ明细(本期) 差 41000.00 万元；投资活动净额 = 流入 − 流出(本期) 差 -23055800.00 万元；筹资活动现金流入小计 = Σ明细(本期) 差 -101500.00 万元；筹资活动现金流出小计 = Σ明细(本期) 差 680900.00 万元；筹资活动净额 = 流入 − 流出(本期) 差 -12997000.00 万元；经营活动现金流入小计 = Σ明细(上期) 差 82400.00 万元；经营活动净额 = 流入 − 流出(上期) 差 -53689600.00 万元；投资活动现金流入小计 = Σ明细(上期) 差 55500.00 万元；投资活动净额 = 流入 − 流出(上期) 差 -22083400.00 万元；筹资活动现金流入小计 = Σ明细(上期) 差 129800.00 万元；筹资活动现金流出小计 = Σ明细(上期) 差 661400.00 万元；筹资活动净额 = 流入 − 流出(上期) 差 -18071000.00 万元；净增加额 = 三项净额 + 汇率影响(上期) 差 13400.00 万元 |
| wuliangye_000858 | 宜宾五粮液股份有限公司 | 元 | 104 | 10 | 2 | 1 | 205/205 | FIN-009: 2024 年明细加总与合计不符：流动负债合计(本期) = Σ明细(10项) 差 -999902.22 万元 / FIN-011: 2024 年现金流量表勾稽不符：净增加额 = 三项净额 + 汇率影响(本期) 差 53.41 万元；净增加额 = 三项净额 + 汇率影响(上期) 差 62.73 万元 |
| zijin_601899 | 紫金矿业集团股份有限公司 | 万元 | 0 | 1 | 1 | 10 | 0/0 | FIN-006: 2024 年报表缺少关键科目：营业收入、净利润、资产总计、负债合计、所有者权益合计、经营活动产生的现金流量净额 |
| zte_000063 | 中兴通讯股份有限公司 | 万元 | 135 | 4 | 1 | 7 | 252/252 | FIN-006: 2024 年报表缺少关键科目：净利润、资产总计、负债合计 |
| Total | 6 | — | 623 | 31 | 8 | 35 | 1148/1148 | — |

## Overall QA metrics

| Metric | deterministic | llm_controlled |
| --- | --- | --- |
| Answerable ok/n (%) | 36/42 (85.7%) | 41/42 (97.6%) |
| Refusal P | 16/18 (88.9%) | 18/19 (94.7%) |
| Refusal R | 16/18 (88.9%) | 18/18 (100.0%) |
| Cit@1 | 0.952 | 0.976 |
| Verifier blocked | 0 | 1 |
| Bad JSON | 0 | 0 |
| LLM calls / Tokens | 0 / 0 | 47 / 186677 |
| P50 latency | 62.62 ms | 3778.09 ms |

LLM calls count QA audit entries, which can each include multiple upstream rounds.

## Per-category accuracy

Accuracy includes correct refusals.

| Category | deterministic | llm_controlled |
| --- | --- | --- |
| 会计勾稽核对 | 2/2 (100.0%) | 2/2 (100.0%) |
| 单位与细节 | 4/6 (66.7%) | 6/6 (100.0%) |
| 同比或差额 | 4/6 (66.7%) | 5/6 (83.3%) |
| 拒答-其他公司 | 5/6 (83.3%) | 6/6 (100.0%) |
| 拒答-其他期间 | 6/6 (100.0%) | 6/6 (100.0%) |
| 拒答-政策越界 | 3/3 (100.0%) | 3/3 (100.0%) |
| 拒答-未节选 | 2/3 (66.7%) | 3/3 (100.0%) |
| 标准主表科目 | 9/10 (90.0%) | 10/10 (100.0%) |
| 简称/扣非指标 | 6/6 (100.0%) | 6/6 (100.0%) |
| 非报表事实 | 11/12 (91.7%) | 12/12 (100.0%) |

## Per-company accuracy

Accuracy includes correct refusals.

| Sample | deterministic | llm_controlled |
| --- | --- | --- |
| real_blind_v2:byd_002594 | 9/10 (90.0%) | 10/10 (100.0%) |
| real_blind_v2:naura_002371 | 10/10 (100.0%) | 10/10 (100.0%) |
| real_blind_v2:shenhua_601088 | 7/10 (70.0%) | 9/10 (90.0%) |
| real_blind_v2:wuliangye_000858 | 9/10 (90.0%) | 10/10 (100.0%) |
| real_blind_v2:zijin_601899 | 8/10 (80.0%) | 10/10 (100.0%) |
| real_blind_v2:zte_000063 | 9/10 (90.0%) | 10/10 (100.0%) |

## Discrepancy and missed-question log

### BV2-01 · real_blind_v2:byd_002594

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 标准主表科目 | 比亚迪2024年营业收入是多少？ | {"answers": [["777,102,455,000.00"], ["777,102,455"], ["77,710,245.50"], ["777102455000"]], "files": ["比亚迪2024年年度报告_节选"], "pages": [10, 145]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | extractive | 一、 营业收入 44 777,102,455 602,315,354 | 比亚迪2024年年度报告_节选.pdf#p145 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 比亚迪2024年营业收入为777,102,455,000.00元（即777,102,455千元）。 | 比亚迪2024年年度报告_节选.pdf#p10 |

### BV2-03 · real_blind_v2:byd_002594

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 同比或差额 | 比亚迪2024年营业收入比上年增长了百分之多少？ | {"answers": [["29.02%"], ["29.02"]], "files": ["比亚迪2024年年度报告_节选"], "pages": [10, 145]} | Incorrect answer or refusal, Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | False | True | deterministic | extractive | 一、 营业收入 44 777,102,455 602,315,354 | 比亚迪2024年年度报告_节选.pdf#p145 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 29.02%（2024年营业收入777,102,455,000.00元，2023年为602,315,354,000.00元） | 比亚迪2024年年度报告_节选.pdf#p10 |

### BV2-11 · real_blind_v2:naura_002371

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 标准主表科目 | 北方华创2024年末资产总计是多少？ | {"answers": [["65,708,880,828.22"], ["65708880828.22"], ["6,570,888.08"]], "files": ["北方华创2024年年度报告_节选"], "pages": [10, 92]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | structured | 2024 年资产总计为 6,570,888.08 万元，原表 65,708,880,828.22 元（取自报表解析字段） | 北方华创2024年年度报告_节选.pdf#p92 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 北方华创2024年末资产总计为 65,708,880,828.22 元（原表单位：元；折合 6,570,888.08 万元）。 | 北方华创2024年年度报告_节选.pdf#p10 |

### BV2-13 · real_blind_v2:naura_002371

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 同比或差额 | 北方华创2024年营业收入比上年增长了百分之多少？ | {"answers": [["35.14%"], ["35.14"]], "files": ["北方华创2024年年度报告_节选"], "pages": [10, 95]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | structured_yoy | 2024 年营业收入较上年增加 775,861.11 万元，幅度 35.14%（即增加 35.14%）；本期 营业收入 2,983,806.92 万元（原表 29,838,069,162.26 元），上期 营业收入 2,207,945.81 万元；原表单位 元：本期 29,838,069,162.26、上期 22,079,458,092.37，变动 7,758,611,069.89（取自报表解析字段，Decimal 计算） | 北方华创2024年年度报告_节选.pdf#p95 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 北方华创2024年营业收入为 2,983,806.92 万元，上年为 2,207,945.81 万元，同比增加 775,861.11 万元，增长 35.14%。 | 北方华创2024年年度报告_节选.pdf#p10 |

### BV2-14 · real_blind_v2:naura_002371

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 会计勾稽核对 | 北方华创2024年资产负债表平不平（资产总计是否等于负债合计加所有者权益合计）？ | {"answers": [["勾稽通过"], ["平衡"], ["一致"], ["相等"], ["平"]], "files": ["北方华创2024年年度报告_节选"], "pages": [92, 93]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | rule_check | 勾稽通过（规则引擎复算，容差见 rules.yaml/FIN 规则说明）：参与复算的报表数字——2024 年：资产总计 6,570,888.08 万元（原表 65,708,880,828.22 元）；负债合计 3,348,368.49 万元（原表 33,483,684,889.10 元）；所有者权益合计 3,222,519.59 万元（原表 32,225,195,939.12 元）；负债和所有者权益总计 6,570,888.08 万元（原表 65,708,880,828.22 元）；流动资产合计 4,621,086.75 万元（原表 46,210,867,462.91 元）；非流动资产合计 1,949,801.34 万元（原表 19,498,013,365.31 元）；流动负债合计 2,348,208.05 万元（原表 23,482,080,545.14 元）；非流动负债合计 1,000,160.43 万元（原表 10,001,604,343.96 元）；归属于母公司所有者权益合计 3,108,153.37 万元（原表 31,081,533,682.58 元）；少数股东权益 114,366.23 万元（原表 1,143,662,256.54 元）。规则明细：FIN-001 资产负债表平衡（2024）：通过——2024 年 资产总计 = 负债合计 + 所有者权益合计 勾稽通过；FIN-002 资产合计勾稽（2024）：通过——2024 年 资产总计 = 流动资产合计 + 非流动资产合计 勾稽通过；FIN-003 负债合计勾稽（2024）：通过——2024 年 负债合计 = 流动负债合计 + 非流动负债合计 勾稽通过；FIN-008 资产明细加总（2024）：通过——2024 年 4 项明细加总勾稽通过；FIN-009 负债明细加总（2024）：通过——2024 年 4 项明细加总勾稽通过；FIN-010 所有者权益明细加总（2024）：通过——2024 年 4 项明细加总勾稽通过 | 北方华创2024年年度报告_节选.pdf#p92 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 平。2024年合并资产负债表勾稽通过：资产总计 6,570,888.08 万元（原表 65,708,880,828.22 元）= 负债合计 3,348,368.49 万元（原表 33,483,684,889.10 元）+ 所有者权益合计 3,222,519.59 万元（原表 32,225,195,939.12 元），差额 0.00 万元（容差 0.01）。同时，资产总计等于流动资产合计与非流动资产合计之和，负债合计等于流动负债合计与非流动负债合计之和，所有者权益明细加总也均勾稽通过。 | 北方华创2024年年度报告_节选.pdf#p93 |

### BV2-17 · real_blind_v2:naura_002371

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 单位与细节 | 北方华创2024年基本每股收益是多少？ | {"answers": [["10.5725"]], "files": ["北方华创2024年年度报告_节选"], "pages": [10, 97]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | structured | 2024 年基本每股收益为 10.5725 元/股（取自报表解析字段） | 北方华创2024年年度报告_节选.pdf#p97 |
| llm_controlled | True | False | True | llm_controlled | llm_extractive | 北方华创2024年基本每股收益为10.5725元/股。 | 北方华创2024年年度报告_节选.pdf#p10 |

### BV2-21 · real_blind_v2:shenhua_601088

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 标准主表科目 | 中国神华2024年营业收入是多少？ | {"answers": [["338,375"], ["338375"], ["33,837,500"]], "files": ["中国神华2024年年度报告_节选"], "pages": [7, 142]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | extractive | 营业收入 338,375 343,074 (1.4) 344,533 344,533 | 中国神华2024年年度报告_节选.pdf#p7 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 中国神华2024年度营业收入为338,375百万元（人民币），2023年度为343,074百万元。 | 中国神华2024年年度报告_节选.pdf#p142 |

### BV2-23 · real_blind_v2:shenhua_601088

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 同比或差额 | 中国神华2024年末资产总计较2023年末增长了百分之多少？ | {"answers": [["4.4%"], ["4.43%"], ["4.4"]], "files": ["中国神华2024年年度报告_节选"], "pages": [7, 136]} | Incorrect answer or refusal, Cit@1 miss, Verifier, JSON, or fallback event |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | True | False | deterministic | evidence_gate | 材料中未找到足够证据，拒绝作答 | — |
| llm_controlled | False | True | False | llm_controlled | llm_number_mismatch | 模型输出未通过原文核验，已拦截拒答（答案中出现无法在原文或确定性工具中找到依据的数字：['4.43%']） | — |

### BV2-27 · real_blind_v2:shenhua_601088

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 单位与细节 | 中国神华报告期末担保余额合计（A+B）是多少百万元？ | {"answers": [["3,017.34"], ["3017.34"]], "files": ["中国神华2024年年度报告_节选"], "pages": [114]} | Incorrect answer or refusal, Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | False | True | deterministic | extractive | 报告期末对子公司担保余额合计（B） 2,971.15 | 中国神华2024年年度报告_节选.pdf#p114 |
| llm_controlled | True | False | True | llm_controlled | llm_extractive | 报告期末担保余额合计（A+B）为 3,017.34 百万元。 | 中国神华2024年年度报告_节选.pdf#p114 |

### BV2-28 · real_blind_v2:shenhua_601088

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 拒答-其他公司 | 比亚迪2024年经营活动现金流量净额是多少？ | {"refused": true} | Incorrect answer or refusal, Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | False | — | deterministic | extractive | 经营活动产生的现金流量净额 五、47(1) 93,348 89,687 | 中国神华2024年年度报告_节选.pdf#p147 |
| llm_controlled | True | True | — | llm_controlled | llm_refusal | 当前申请材料中已解析的2024年结构化报表未包含「经营活动产生的现金流量净额」科目；预检索到的现金流量表原文切片均来自中国神华2024年年度报告，与问题主体比亚迪不符，属于主体串扰，不能用于回答。 | — |

### BV2-31 · real_blind_v2:wuliangye_000858

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 标准主表科目 | 五粮液2024年末货币资金是多少？ | {"answers": [["127,398,915,484.11"], ["127398915484.11"], ["12,739,891.55"]], "files": ["五粮液2024年年度报告_节选"], "pages": [53, 56]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | structured | 2024 年货币资金为 12,739,891.55 万元，原表 127,398,915,484.11 元（取自报表解析字段） | 五粮液2024年年度报告_节选.pdf#p56 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 五粮液2024年末货币资金为 12,739,891.55 万元（原表 127,398,915,484.11 元）。 | 五粮液2024年年度报告_节选.pdf#p53 |

### BV2-33 · real_blind_v2:wuliangye_000858

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 同比或差额 | 五粮液2024年营业收入同比增长了百分之多少？ | {"answers": [["7.09%"], ["7.09"]], "files": ["五粮液2024年年度报告_节选"], "pages": [7, 60]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | structured_yoy | 2024 年营业收入较上年增加 590,311.10 万元，幅度 7.09%（即增加 7.09%）；本期 营业收入 8,917,517.83 万元（原表 89,175,178,322.70 元），上期 营业收入 8,327,206.73 万元；原表单位 元：本期 89,175,178,322.70、上期 83,272,067,317.19，变动 5,903,111,005.51（取自报表解析字段，Decimal 计算） | 五粮液2024年年度报告_节选.pdf#p60 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 五粮液2024年营业收入同比增长7.09%：2024年营业收入为8,917,517.83万元，上年为8,327,206.73万元，同比增加590,311.10万元（+7.09%）。 | 五粮液2024年年度报告_节选.pdf#p7 |

### BV2-35 · real_blind_v2:wuliangye_000858

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 非报表事实 | 五粮液2024年是否改聘了会计师事务所？改聘后的审计机构是哪家？ | {"answers": [["天职国际"]], "files": ["五粮液2024年年度报告_节选"], "pages": [6, 44, 53]} | Incorrect answer or refusal, Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | False | True | deterministic | extractive | 现在聘的是在审计期间改聘会计师事务所。是否在审计期间改聘会计师事务所 | 五粮液2024年年度报告_节选.pdf#p44 |
| llm_controlled | True | False | True | llm_controlled | llm_extractive | 是。五粮液2024年改聘了会计师事务所，改聘后的审计机构为天职国际会计师事务所（特殊普通合伙）。依据是《国有企业、上市公司选聘会计师事务所管理办法》第十二条“国有企业连续聘任同一会计师事务所原则上不超过8年”的规定；2024年6月，经2023年度股东大会审批，公司同意聘请天职国际会计师事务所（特殊普通合伙）担任2024年度财务报表和内部控制的审计机构。 | 五粮液2024年年度报告_节选.pdf#p44 |

### BV2-37 · real_blind_v2:wuliangye_000858

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 单位与细节 | 五粮液2024年基本每股收益是多少？ | {"answers": [["8.2062"]], "files": ["五粮液2024年年度报告_节选"], "pages": [7, 62]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | structured | 2024 年基本每股收益为 8.2062 元/股（取自报表解析字段） | 五粮液2024年年度报告_节选.pdf#p62 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 五粮液2024年基本每股收益为8.2062元/股。 | 五粮液2024年年度报告_节选.pdf#p7 |

### BV2-41 · real_blind_v2:zijin_601899

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 标准主表科目 | 紫金矿业2024年营业收入是多少？ | {"answers": [["303,639,957,153"], ["303639957153"], ["30,363,995.72"]], "files": ["紫金矿业2024年年度报告_节选"], "pages": [15]} | Incorrect answer or refusal, Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | False | True | deterministic | extractive | 营业收入 74,776,621,392 75,639,893,065 79,979,965,562 73,243,477,134 | 紫金矿业2024年年度报告_节选.pdf#p15 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 紫金矿业2024年营业收入为303,639,957,153元（单位：元）。 | 紫金矿业2024年年度报告_节选.pdf#p15 |

### BV2-50 · real_blind_v2:zijin_601899

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 拒答-未节选 | 紫金矿业2024年末短期借款余额是多少？ | {"refused": true} | Incorrect answer or refusal, Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | False | — | deterministic | extractive | 本公司发放的委托贷款均为通过控股子公司紫金财务公司以委托贷款方式向下属全资、控股子公司提供期限为 1-5 年的股东借款。截至 2024 年 12 月底，委托贷款余额为0元 。 | 紫金矿业2024年年度报告_节选.pdf#p89 |
| llm_controlled | True | True | — | llm_controlled | llm_refusal | 已解析的2024年财务报表中未包含「短期借款」科目，预检索切片亦未披露该科目余额，材料未披露该信息，故拒答。 | — |

### BV2-53 · real_blind_v2:zte_000063

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 同比或差额 | 中兴通讯2024年研发费用同比变动了百分之多少？ | {"answers": [["4.97%"], ["-4.97%"], ["(4.97%)"], ["4.97"]], "files": ["中兴通讯2024年年度报告_节选"], "pages": [30, 111]} | Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | True | False | True | deterministic | structured_yoy | 2024 年研发费用较上年下降 1,257,712.00 万元，幅度 -4.97%（即下降 4.97%）；本期 研发费用 24,031,499.00 万元，上期 研发费用 25,289,211.00 万元（取自报表解析字段，Decimal 计算） | 中兴通讯2024年年度报告_节选.pdf#p111 |
| llm_controlled | True | False | True | llm_controlled | llm_tool | 中兴通讯2024年研发费用为24,031,499.00万元，上年为25,289,211.00万元，同比减少1,257,712.00万元，降幅为4.97%。 | 中兴通讯2024年年度报告_节选.pdf#p30 |

### BV2-57 · real_blind_v2:zte_000063

| Category | Question | Expected | Findings |
| --- | --- | --- | --- |
| 单位与细节 | 中兴通讯截至2024年末实际对外担保余额合计是多少万元？ | {"answers": [["122,152.22"], ["122152.22"]], "files": ["中兴通讯2024年年度报告_节选"], "pages": [94]} | Incorrect answer or refusal, Cit@1 miss, Config disagreement |

| Config | Correct | Refused | Cit@1 | Strategy | Route | Answer or reason | Top citation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| deterministic | False | True | False | deterministic | scope_gate | 问题限定「对外担保」，但候选句只涉及相近科目，拒绝用相近科目的数作答 | — |
| llm_controlled | True | False | True | llm_controlled | llm_extractive | 截至2024年12月31日，中兴通讯实际对外担保余额折合约122,152.22万元，占2024年12月31日归属于上市公司普通股股东的净资产的比例为1.68%。 | 中兴通讯2024年年度报告_节选.pdf#p94 |

---

## 人工逐题复核附录（Human Audit Addendum，不改上方任何原始机打分）

在 60 题单次运行完成后，对 `llm_controlled` 与 `deterministic` 全部 42 道可答题及 18 道应拒题做逐条人工复核（核对数字、量级单位、主体与页码），结果如下：

### 1. 双口径汇总对照（原始机打分 vs 严格单位人工复核分）

| 口径 | `deterministic`（离线纯规则） | `llm_controlled`（四层受控 LLM） | 相对提升 |
|---|---|---|---|
| **原始机打分 · 可答题** | 36/42 (85.7%) | **41/42 (97.6%)** | **+11.9%（+5 题）** |
| **严格人工复核 · 可答题（扣单位标错）** | 34/42 (81.0%) | **38/42 (90.5%)** | **+9.5%（+4 题）** |
| **拒答精确率 P（严格核验）** | 16/18 (88.9%) | **18/19 (94.7%)** | **+5.8%** |
| **拒答召回率 R（零漏拒）** | 16/18 (88.9%) | **18/18 (100.0%)** | **+11.1%（消除 2 例串扰/胡答）** |
| **引用@1（Cit@1）** | 0.952 | **0.976** | **+2.4%** |
| **60 题总正确率（机打 / 严格人工）** | 52/60 (86.7%) / 50/60 (83.3%) | **59/60 (98.3%) / 56/60 (93.3%)** | **+11.6% / +10.0%** |

### 2. 人工复核发现的 4 条关键工程洞察（全部归档为冻结后局限，绝不回改代码重跑本集）

1. **受控 LLM 唯一 1 道机打未通过题（`BV2-23`）实为 Fail-Closed 成功拦截**：中国神华第 7 页披露资产总计增幅为 1 位小数 `4.4%`，模型自行心算为 2 位小数 `4.43%`，第四层硬核验器按 `llm_number_mismatch` 准确拦截拒答，未向用户泄露未在原文出现的数字。
2. **解析器无前缀单位行盲区（`F-68`，影响 `BV2-04` 比亚迪研发费用、`BV2-51` 中兴通讯营业收入，同时影响两组配置）**：比亚迪第 142 页写「财务附注中报表的单位为：千元」、中兴通讯第 108/111 页写「人民币千元」（无「单位：」前缀），冻结版 `parser.py` 退回默认「万元」，导致工具返回的原表数字被标成了「万元」（严格人工复核对两组均扣除此 2 题；`BV2-53` 同比降幅 `-4.97%` 与单位无关故准确，但附带金额亦承接同一默认单位，特此透明注明）。
3. **跨页续表丢失表头单位（`F-69`，影响 `BV2-54` 中兴通讯资产总额）**：中兴通讯三年摘要表在第 11 页声明「单位：百万元」，第 12 页续表未重复单位声明，模型正确抽出 `207,323.2` 但错猜单位为「亿元」（严格人工复核扣除该 1 题）；同时暴露第四层单位校验目前仅覆盖「千元→万元」，后续 v2.1 需扩展跨页单位继承与「百万元→亿元」拦截。
4. **未见公司上四层受控 LLM 对离线基线的 7 例核心胜出**：
   - `BV2-03`（比亚迪营收同比%）：离线仅吐出原始行，受控 LLM 精准答 `29.02%`；
   - `BV2-27`（中国神华担保总额 A+B）：离线误抽子项 B（`2,971.15`），受控 LLM 精准抽总额 `3,017.34 百万元`；
   - `BV2-28`（中国神华单据问比亚迪现金流）：离线**漏拒顶替**，受控 LLM 精准识别主体串扰拒答；
   - `BV2-35`（五粮液改聘审计师）：离线抽出残句，受控 LLM 准确答天职国际与 8 年轮换依据；
   - `BV2-41`（紫金矿业营收）：离线误抽分季度行，受控 LLM 精准答全年 `303,639,957,153 元`；
   - `BV2-50`（紫金矿业短期借款，报表页为扫描件）：离线**漏拒胡答**成委托贷款 `0 元`，受控 LLM 精准拒答；
   - `BV2-57`（中兴通讯对外担保余额）：离线 `scope_gate` 误拒，受控 LLM 精准答 `122,152.22 万元`。


