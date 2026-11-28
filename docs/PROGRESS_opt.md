# 优化进度笔记（重启时从这里接）

更新时间：2026-11-12 00:30 (UTC+8)

## Git 节点
- c35c367 baseline（原始项目）
- 05eb228 真实年报 + 解析 + FIN-008..011 + 篡改集；冻结 qa_real_holdout（sha256 0b7bdb6c…，54 可答/24 应拒）
- 18b4818 QA 第 1 轮；写好并冻结 qa_real_holdout2（sha256 8a230c20…，42/18）和 dev2
- 之后一次 commit：QA 第 2、3 轮（最终版本）
- 未提交：角色/权限、脱敏、SQL 统计、RISK 边界测试、真实年报测试、eval_runner ⑥ 节

## 已完成
- 真实年报：6 家，均为 2024 年报（cninfo）；PDF 未篡改原文 FIN 误报 0/60；篡改检出 77/82（93.9%）；对照组 16/16
- QA：3 轮调优已结束（达到上限）。最终 hybrid：holdout2 32/42=76.2%，P 16/20=0.80，R 16/18=0.889；holdout1（看过逐题错例）38/54=70.4%，P 23/32，R 23/24。**未达标**（准确率 <85%）
- 各阶段数值：data/eval/qa_real_baselines.json；日志：artifacts/qa_tuning_log/
- 角色：src/security/auth.py；service 层 + API 都返回 403，审计里有 actor + actor_role，tests/test_roles_masking.py 通过
- 脱敏：src/security/masking.py（API 响应、审计落库前、logging filter 三处）
- SQL：src/analytics.py、GET /api/analytics、scripts/sql_analytics.py → docs/SQL_ANALYTICS.md
- pytest：91 passed（加角色/QA 测试之后）

## 待办
- [x] eval_report 已重新生成（2026-11-12 00:13）
- [x] Docker：--no-cache 构建 27.5s，状态 healthy，冒烟中 403/200 符合预期；docs/DEPLOY.md
- [x] README / DESIGN / FAILURE_CASES（F-17..F-30）/ RESUME_POINTS
- [x] pytest 91 passed（BGE）；RAG_EMBED=tfidf 时问答 / 真实年报 / 回归相关的 20 个测试也通过
- [x] commit + zip（见最终报告）
- QA 未达标：3 轮已用完，按约定停止，不再调参

## 第 4 轮（2026-11-12，按错误类做通用修复；只在 dev3 上调参）
- 新留出集 data/eval/qa_real_holdout4_lightwindy.json（sha256 c791a566…bdf6，独立同事编写）：**本流程未打开、未 grep、未运行**；
  已写进 .git/info/exclude（连同 .sha256 旁注），不进任何 glob，不进全量 eval_runner 报告
- 改动：src/rag/qa.py（is_rule_question 结构识别勾稽问法；RULE_KEYS；match_field 完整名→简称表→模糊匹配；
  「现金流」规范化；残余词阻断收窄 + 地区/分部限定词；越权词表扩充；数量题须有「数字+量词」否则拒答）
- src/eval_runner.py：`--qa <文件> [--sha256 HEX] [--mode hybrid] [--show-errors]` 单集评测，先校验 sha256（缺省读同名 .sha256），不一致退出码 2
- 数字（hybrid）：dev3 修前 8/22、P 9/17、R 9/10 → 修后 22/22、P 10/10、R 10/10；
  holdout2（自本轮起算已看过）42/42、P 18/18、R 18/18；holdout1（已看过）40/54、P 24/32、R 24/24；dev 24/24、dev2 24/24；qa_gold 34/34；qa_holdout 16/17
- 规则：未篡改 FIN 误报 0/60；篡改检出 77/82 = 93.9%（不变）
- pytest 108 passed
- 待做：由父任务/同事执行 `PYTHONPATH=. python -m src.eval_runner --qa data/eval/qa_real_holdout4_lightwindy.json`（本流程不跑）

## 第四轮独立留出集测分与失败分析（2026-11-12，Asia/Shanghai）

- 官方只测一次（hybrid）：`artifacts/qa_single_qa_real_holdout4_lightwindy.json`；金标 sha256 仍为 `c791a566e5e5c62ef2ea81e0f8b293ba352cf10c49631345bccda437f89cbdf6`
- 结果：可答题 11/28 = 39.3%，拒答 P 6/12 = 0.50、R 6/12 = 0.50，三项都未达标，也低于已看过的 holdout2 32/42
- 失败分析（只读，未改代码/金标/测试）：见 `docs/FAILURE_HOLDOUT4.md`
  - 17 道可答题错题中，A 判分过严 4、B 真错 13、待定 0；6 道误拒和 6 道漏拒全部是 B
  - 4 道 A 都是勾稽规则选对且原文恒等式成立，但答案只写「勾稽通过」、未带合计数
  - 「无重大诉讼」措辞过严这一种，本集没有实际发生
  - 若只把 A 视为答对（未改分数）：15/28 = 53.6%，拒答 P/R 仍为 0.50。这不是新的官方成绩
- 本集已打开逐题错例，已烧毁；此后若修代码，必须另出一套新留出集只测一次，不能再拿这 40 题当官方分

## 第 5 轮（2026-11-12，用户同意「先修、再在新独立留出集上只测一次」）
- 开发集：dev3 + dev4（新写 34 题，先于改代码 commit）+ holdout4（已烧毁，标为已看过）；内部迭代 3 次（上限），日志 artifacts/qa_tuning_log/round5_*.txt
- 改动（src/rag/qa.py）：勾稽答案带数；现金流路由同义词 + 无分组不倒全部规则 + 「利润表」不触发净利润规则；跨表核对 `_cross_answer`；差额 `_diff_answer`；类级口语改写 + 改写命中放行证据门控；`_merge_wrapped` 折行/单元格重建 + 跨块续行；`_shape_bonus` 选句；`_answer_guard` 近义串扰/单期年份/无数值拒答
- src/eval_runner.py：全量报告加入 dev4 与 holdout4（已看过）；holdout5 不进任何 glob
- scripts/qa_dev.py：开发评测工具，拒绝加载 holdout5；scripts/build_dev4.py：dev4 生成脚本
- 数字见 FAILURE_CASES 第 5 轮小结；规则 0/60、77/82、16/16 不变；pytest 119 passed（新增 tests/test_qa_round5.py 11 个）
- 待做：独立同事写的 data/eval/qa_real_holdout5_lightwindy.json（本流程未打开）由父任务用 `PYTHONPATH=. .venv/bin/python -m src.eval_runner --qa data/eval/qa_real_holdout5_lightwindy.json --sha256 e7ff2571…` 测一次

## 第五轮独立留出集测分 + 第 6 轮（2026-11-12，UTC+8）
- holdout5 官方只测一次（BGE hybrid）：23/28、P 10/11、R 10/12，结果在 artifacts/qa_single_qa_real_holdout5_lightwindy.json。sha256 e7ff2571…beeaec 已核对一致；失败分析见 docs/FAILURE_HOLDOUT5.md（0 A / 7 B），**已烧毁**
- 先写好并提交 dev5（scripts/build_dev5.py，29 题，含减法、三项勾稽），之后才改代码；迭代 3 次（上限），之后补了 2 处只收紧的拒答守卫
- 改动：src/rag/retriever.py（表格碎片不算标题；表头写进块的上下文）；src/rag/qa.py（限定词 `_qualifiers` + 守卫；`_rows_with_labels`/`_keydata_answer` 取扣非；`_table_answer` 产销量表按列取数；`_deposit_answer` 按恒等式取存款数；ROLE_WORDS 区分相邻角色；SUBJECT_ONLY_TERMS 反向主体守卫；FIN-010/011 勾稽答案多列少数股东权益、三项净额；类级改写）
- src/eval_runner.py：全量报告加入 dev5 和 holdout5（已看过）；holdout6 不进任何 glob；scripts/qa_dev.py 拒绝加载 holdout6
- tests/test_qa_round6.py（16 个）：dev5/holdout5 防退化下限按向量后端（bge / tfidf）分档
- pytest：BGE 135 passed；`RAG_EMBED=tfidf` 135 passed
- 规则 0/60、77/82、16/16 不变
- 待做：父任务用 `PYTHONPATH=. .venv/bin/python -m src.eval_runner --qa data/eval/qa_real_holdout6_lightwindy.json --sha256 6711e5b3df18f8eeb80fe3636be92b0ed657d338af8ad1835cd2925c473d9605` 测一次（本流程未打开 holdout6）


## 第 7 轮（2026-11-12，UTC+8）：4 家新公司只入库 + 已看过集按类修复

- Part A（单独提交 `5f8bf986a5a184e429987fd84ce071562c89c764`）：从巨潮入库恒瑞医药 600276、伊利股份 600887、海康威视 002415、长江电力 600900 的 2024 年报节选，`role=holdout_pool`。只做存在性/页数/切块数冒烟，不跑问答、不跑规则、不按新正文改代码。勾稽评测仍只跑 dev/validation 原 6 家。
- Part B：按 holdout1 / qa_holdout / dev4 tfidf / qa_gold tfidf 的剩余错题归类修复（F-48..F-52），题面测试不复用金标原文。未打开、未重跑 holdout6。
- 改动：`src/rag/qa.py`（存量现金 vs 流量科目、`_yoy_answer` Decimal 同比、主要会计数据第三年列、分地区营业收入列、类级改写与抽取守卫）；`tests/test_qa_round7.py`
- 数字见 FAILURE_CASES 第 7 轮小结。规则 0/60、77/82、16/16 不变。pytest 147 passed（BGE / tfidf）


## 第 8 轮（2026-11-12，UTC+8）：holdout7 拒答召回未达标后的通用修复

- holdout7 官方只测一次（BGE hybrid，冻结 13:46，运行 13:47 UTC+8，代码 `9f37e81`）：26/28、P 9/10、R 9/12，结果在 artifacts/qa_single_qa_real_holdout7_lightwindy.json。sha256 1c9882d1…319a47 已核对一致；失败分析见 docs/FAILURE_HOLDOUT7.md，**已烧毁**。官方数字不得用本轮已看过分数替换。
- 先写好并提交 dev6（scripts/build_dev6.py，24 题，仅原 6 家；他司名如 华东医药 / 某某药业 / 宁波银行 / 美的集团 / 青岛啤酒股份 / 股票代码 600519 均不出现在任何 meta.json；并含本申请简称、代码、本公司、事务所名在句中等负例），之后才改代码。
- 改动：`src/rag/qa.py`（通用公司主体守卫、缺失科目/事项词守卫、EPS 同义词与元/股、改聘/现聘作答、政策「股票」不再误伤「股票代码」、年份守卫忽略表格序号）；`src/workflow/service.py`（`_app_identity` 只读本条申请自己的 meta，把简称和代码传给 `rag_answer`）。
- `src/eval_runner.py`：全量报告加入 dev6 和 holdout7（已看过）；holdout6 仍不进任何 glob；`scripts/qa_dev.py` 继续拒绝加载 holdout6。
- `tests/test_qa_round8.py`：通用抽取/身份别名（名单外公司名）、负例、政策、EPS、缺失科目、年份序号、改聘；dev6 / holdout7 防退化下限按向量后端分档。
- 数字见 FAILURE_CASES 第 8 轮小结。规则 0/60、77/82、16/16 不变。pytest：**159 passed**（BGE 与 `RAG_EMBED=tfidf` 均全绿；新增 tests/test_qa_round8.py 12 个，147+12=159）。
- 公司主体守卫是通用抽取（句首 2–4 字+组织/行业后缀，或专名后接「的 / 20xx年 / 本年 / 报告期 / 现在」），只与**本条申请**的全称/简称/代码比较，不用十家已知公司名单。句首「手头还剩 / 产品主要卖给 / 分地区的」不抽；「三一挣的 / 格力年报的 / 万科账上的」只保留简称。
- 待做：下一次正式测试需要再补一批未见过的公司年报，另出新题，只测一次。本流程不编写、不运行该新集；也不打开或重跑 holdout6。
