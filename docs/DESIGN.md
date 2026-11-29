# 设计文档：对公信贷材料智能预审平台（模拟）

> 边界：这是一个**教学/作品集用的模拟系统**。全部材料都是脱敏样例，每页带「样例材料 sample」水印。系统**没有对接**任何银行核心系统、征信系统或工商接口，输出也**不是**授信意见。

## 1. 要解决的问题

客户经理收齐对公贷款材料后、提交审批之前，需要做一轮机械但容易出错的「预审」：

| 预审动作 | 本系统模块 | 关键词 |
|---|---|---|
| 材料齐不齐、有没有过期 | 要件清单 `src/materials/checklist.py` + `config/checklist.json` | 可配置 |
| 报表平不平、前后年接不接得上 | 勾稽规则 FIN-xxx `src/rules/engine.py` | 可勾稽 |
| 各份材料里的名称/代码/金额是否一致 | 一致性规则 CON-xxx | 可勾稽 |
| 有哪些需要人工关注的风险信号 | 预警规则 RISK-xxx | 可解释 |
| 想快速找到某个事实在第几页 | 材料问答 `src/rag/` | 可检索、可拒答 |
| 谁、在什么时候、对哪笔申请做了什么 | 审计日志 `audit_log` 表 | 可审计 |
| 流程不能跳步 | 状态机 `src/workflow/state_machine.py` | 可控 |

## 2. 架构

```
浏览器 UI (src/ui, 原生 JS，无 CDN)
        │  HTTP/JSON，POST /api/auth/login 换取 JWT（Authorization: Bearer <jwt>）
FastAPI (src/api/main.py)  ── 错误映射：NotFound→404，Conflict/IllegalTransition/VersionConflict→409，Forbidden→403，校验→422
        │
PrecheckService (src/workflow/service.py)   ← 唯一的业务入口：行级 IDOR 校验 + 乐观锁 CAS + 同事务审计
   ├─ state_machine      迁移表 + 触发方(system/user)校验
   ├─ materials/parser   PDF/TXT → 分页文本 → 文档分类 → 字段/报表抽取（Decimal）
   ├─ materials/checklist 要件清单（条件必需、时效、签章）
   ├─ rules/engine       24 条规则，每条输出 rule_id / severity / evidence / calc
   ├─ llm/gateway+client 出站 PII 脱敏网关 + httpx OpenAI 兼容客户端（DeepSeek/Qwen/Ollama，默认 off）
   ├─ rag/4-layer        gates(前置门控) → tools(Decimal工具) → llm_qa(受控编排)/deterministic(离线基线) → verifier(硬校验) + review_brief(可溯源复核简报)
   └─ db/database        SQLite（WAL 模式，7 张表）
```

## 3. 状态机

```mermaid
stateDiagram-v2
    [*] --> received: 创建申请(user)
    received --> auto_precheck: 发起预审(user/system)
    auto_precheck --> need_supplement: 有阻断项(system)
    auto_precheck --> pending_review: 无阻断项(system)
    need_supplement --> auto_precheck: 补件后再预审(user/system)
    pending_review --> confirmed: 人工确认，必须填意见(user)
    pending_review --> rejected: 人工退回，必须填意见(user)
    pending_review --> need_supplement: 人工要求补件(user)
    need_supplement --> rejected: 人工退回(user)
    confirmed --> [*]
    rejected --> [*]
```

- 只有表里列出的 `(from, to)` 才合法。不在表里的迁移，或者触发方不对（比如 system 去 confirm、user 去写预审结论），一律抛 `IllegalTransition`，API 返回 409，并告诉调用方当前允许去哪些状态。
- 只有 `received` 和 `need_supplement` 两个状态下能改申请要素、增删材料。其余状态改动返回 409。
- 申请只能在 `received` 时删除。一旦进入流程，就只能退回，不能删，以保证审计链完整。
- **结论规则**：要件 missing/invalid，或 FIN/CON 类规则出现 high 命中 → `need_supplement`。其余情况（包括只有 RISK 命中）→ `pending_review`。RISK 规则只做提示，不阻断，最终判断留给人。

## 4. 数据模型（SQLite，WAL 模式）

| 表 | 用途 | 要点 |
|---|---|---|
| applications | 申请单 | `amount_wan` 用字符串存 Decimal，避免浮点误差；`app_no` 唯一；`version` 乐观锁字段 |
| materials | 材料登记 | 存 sha256 去重；记录 `doc_type_source` 是 auto 还是 manual；同类型同年度重复上传默认拒绝，`replace=true` 时才替换，并写 `replace_material` 审计 |
| material_pages | 分页文本 | 证据回看、问答切块都从这里取；`layout` 列存版面保持文本 |
| precheck_runs | 每次预审 | 记录 `rules_version`、`checklist_version`，配置改了也能回溯当时用的是哪一版 |
| rule_results | 每条规则的结果 | evidence/calc 以 JSON 存 |
| audit_log | 审计 | ts / actor / actor_role / app_id / action / detail_json（落库前脱敏） |
| users | 用户表 | `username / display_name / role / password_hash`（PBKDF2-HMAC-SHA256 加盐哈希；`user:eval_bot` 为 NULL 不可 API 登录） |

审计动作：`create_application`, `update_application`, `delete_application`, `upload_material`, `replace_material`, `delete_material`, `state_transition`, `rule_hit`, `checklist_issue`, `precheck_completed`, `view_precheck`, `view_evidence`, `ask_material`, `llm_call`, `generate_review_brief`, `reveal_sensitive`, `transition_rejected`, `permission_denied`, `version_conflict`, `login_success`, `login_failed`（失败/冲突/越权动作通过独立事务落库，确保主事务回滚后仍完整留痕；`llm_call` 同时记录 `requested_model` 与上游实际 `served_model`）。
`Database.audit()` 与业务写入共用同一个事务：业务成功而审计丢失的情况不会出现。并发控制采用连接级 `RLock` + SQLite WAL + `busy_timeout=5000` + `applications.version` CAS 递增（传入 `expected_version` 不一致时返回 409 `version_conflict`）。

## 5. 材料解析

- PDF 用 pypdf 抽取。样例 PDF 用 Noto Sans CJK 的 TTC 字体生成，抽出来的文本字间夹着 `\x00`，所以先清洗（见 FAILURE_CASES F-01）。
- 文档分类按关键词进行（`DOC_TYPES`），上传时也可以手工指定 `doc_type`。
- 报表行用 `| 科目 | 本期 | 上期 |` 的正则抽取，再经过别名表（如「所有者权益（或股东权益）合计」）归一化。括号金额按负数处理，全程使用 `Decimal`。
- 每个字段都带 `material_id / page / line` 出处，规则引擎的 evidence 直接引用这些出处。
- PDF 与 TXT 两条链路的字段一致率由评测 ④ 守护（586 个字段，100%）。

## 6. 规则引擎

- 每条规则是一个 `RuleDef(rule_id, name, category, severity, description, fn)`，统一返回 `RuleResult(status=hit|pass|skipped, scope, message, evidence[], calc{})`。
- `calc` 里保留完整的算式和差额（如 `{"lhs":"12,450.00","rhs":"12,330.00","diff":"120.00"}`），便于人工复核。
- 金额比较容差为 0.01 万元（`config.AMOUNT_TOLERANCE`）。阈值放在 `config/rules.json`，可以通过 `disabled` 列表停用某条规则。
- 单条规则抛出的异常会被隔离，记为 `skipped`，并写明异常类型，不会拖垮整次预审（有测试覆盖）。
- 数据不足时规则输出 `skipped` 而不是 `pass`，例如缺少上年报表时 FIN-007 无法判断。

规则清单（24 条）：

| rule_id | 类别 | 严重度 | 内容 |
|---|---|---|---|
| FIN-001 | 勾稽 | high | 资产总计 = 负债合计 + 所有者权益合计 |
| FIN-002 | 勾稽 | high | 资产总计 = 流动资产合计 + 非流动资产合计 |
| FIN-003 | 勾稽 | high | 负债合计 = 流动负债合计 + 非流动负债合计 |
| FIN-004 | 勾稽 | high | 净利润 = 利润总额 − 所得税费用 |
| FIN-005 | 勾稽 | medium | 利润总额 = 营业利润 + 营业外收入 − 营业外支出 |
| FIN-006 | 勾稽 | high | 关键科目缺失 |
| FIN-007 | 勾稽 | medium | 本年报表上年列 = 上年报表本期列（跨期衔接） |
| FIN-008 | 勾稽 | high | 流动资产/非流动资产明细加总 = 合计 |
| FIN-009 | 勾稽 | high | 流动负债/非流动负债明细加总 = 合计 |
| FIN-010 | 勾稽 | high | 所有者权益明细加总 = 合计（含归母/少数股东及减项处理） |
| FIN-011 | 勾稽 | high | 现金流量表小计、净额（流入 − 流出）、净增加额及期末 = 期初 + 净增加 |
| RISK-001 | 预警 | medium/high | 营业收入同比下降 >30% / >50% |
| RISK-002 | 预警 | medium/high | 资产负债率 >70% / >85% |
| RISK-003 | 预警 | medium/high | 由盈转亏 / 连续亏损 |
| RISK-004 | 预警 | medium | 经营现金流连续两年为负 |
| RISK-005 | 预警 | high | 担保额 / 保证人净资产 > 50% |
| RISK-006 | 预警 | high | (保证人对外担保余额 + 本次) / 净资产 > 100% |
| RISK-007 | 预警 | medium | 申请额 / 最新年营收 > 30% |
| CON-001 | 一致性 | high | 企业名称在各材料中一致 |
| CON-002 | 一致性 | high | 统一社会信用代码一致 |
| CON-003 | 一致性 | high | 担保函被担保人是申请人，且担保金额 ≥ 申请额 |
| CON-004 | 一致性 | medium | 营业期限覆盖贷款到期日 |
| CON-005 | 一致性 | high | 申请单 / 申请书 / 股东会决议中的金额一致 |
| CON-006 | 一致性 | medium | 申请单与申请书的担保方式一致 |

要件清单（`config/checklist.json`，版本 2026.11-v1）：DOC-APP 借款申请书；DOC-LIC 营业执照，要求未过期；DOC-FS-近两年审计报告；DOC-GUA 保证担保函，仅担保方式为「保证」时必需；DOC-CRA 征信授权书，要求签章，且授权日不早于申请日 90 天、不晚于预审基准日；DOC-BRD 股东会决议，申请额 ≥1000 万元时必需，要求签章。

## 7. 材料问答（RAG，无 LLM）

问答只在**当前申请自己的材料**内检索，不会跨申请串数据。

1. **切块**：按页切，单块 ≤220 字，识别小节标题，块上记录所属报表年度 `year`。
2. **检索**：jieba 分词（含领域词典）做 BM25；另做字符二元 TF-IDF 余弦作为「向量」通道（纯 Python 实现，不下载模型）；两路结果用 RRF（k=60）融合。`mode=bm25|vector|hybrid` 可切换做消融。
3. **门控**，按顺序执行：
   - **policy gate**：要求给授信结论、投资建议、或询问征信报告内容的问题 → 拒答。系统不做决策，也不持有征信数据。
   - **year gate**：问到的年份不在「报表年度 ∪ 比较期年度 ∪ 申请年度」中 → 拒答，不拿别的年份凑答案。
   - **evidence gate**：最高 BM25 分 <1.0，或问题关键词覆盖率 <0.5 → 拒答。
4. **结构化直取**：问的是报表科目数值，且问题除科目名、年份、疑问词外没有其他实词时，直接读解析出来的 Decimal 字段并引用原行。当年报表缺失时，回退到下一年报表的「上期」列，并在答案中注明。
5. **抽取式作答**：在最优块中给每一行打分：关键词覆盖 + 「词：值」行加分 + 答案类型加分（问谁偏好含机构名的行，问多少偏好含数字的行，问日期偏好含日期的行）。取前 3 行，并附 `文件 / 页 / snippet` 引用。没有指定年份时优先取最新年度。

为什么 v1 先用纯抽取，而 v2 改为四层受控 LLM？预审场景首先要求「说的每句话都能指到原文」，不能容忍通用聊天式自由生成；但在未见公司上纯手写正则遇到了泛化天花板。因此 v2 保留 `deterministic` 纯离线基线，并新增 `llm_controlled` 四层架构：
1. **前置确定性门控（`src/rag/gates.py`）**：政策越界（授信结论/评级/征信）、他司查询、年份缺失直接零外发短路拒答。
2. **确定性 Decimal 工具层（`src/rag/tools.py`）**：`get_statement_field` / `run_accounting_rule` / `calc_yoy_or_diff` / `search_evidence`，所有金额算术、同比计算与勾稽判定由确定性代码执行，严禁模型心算。
3. **出站脱敏网关与兼容客户端（`src/llm/gateway.py`, `src/llm/client.py`）**：请求外发前对统一社会信用代码、身份证号、手机号与非公开申请人全称脱敏占位（敏感证件永不回填）；兼容 DeepSeek / 通义千问 / Ollama，默认 `LLM_MODE=off`；审计双字段记录 `requested_model`（配置请求别名）与 `served_model`（上游响应实际模型名）。
4. **五道后置硬核验（`src/rag/verifier.py`, Fail-Closed）**：校验 `chunk_id` 白名单、原文引用子串、数字保真（禁止未依据数字与擅自单位心算）、量级单位一致性与合规输出禁词；任一不通过即拦截拒答。
5. **可溯源人工复核简报草稿（`src/rag/review_brief.py`, `POST /api/applications/{id}/review-brief`）**：基于最新一次预审运行的确定性规则命中与要件缺陷，组织「阻断项汇总 / 待补件清单 / 风险预警提示」结构化草稿（无异常时跳过 LLM 省 Token）。所有条目必须硬绑定本次预审真实存在的 `rule_id`/`doc_code` 锚点并回挂原文页码证据；若 LLM 编造锚点、篡改数字或输出授信审批建议，核验器自动剪除/降级为确定性草稿并附固定合规免责声明。

## 8. 评测设计

| 评测 | 数据 | 防作弊措施 |
|---|---|---|
| ① 样例端到端 | 4 家企业 + 1 次补件后再预审，走 PDF 链路 | 金标 `gold_samples.json` 冻结 |
| ② 变异测试 | 176 个用例，对干净样例 A 做文本级篡改，期望命中由会计恒等式手工推出 | 包含 26 个对照组（合法修改，期望零命中）用于测误报；覆盖容差边界（差 0.01 不命中、差 0.02 命中） |
| ③ 问答 | 开发集 48 题（可答 34 / 应拒 14）+ 留出集 24 题（可答 17 / 应拒 7） | 留出集在开发集调参**之后**编写，只跑不改 |
| ④ 解析一致性 | 同一份材料的 PDF 与 TXT 抽取字段逐一比对 | — |

预审基准日在评测中固定为 2026-11-03（`AS_OF`），保证结果可复现。

## 9. 已知局限与演进路线

- 样例只有 4 家企业，由作者本人编写，规则和金标同源，因此 ①② 的 100% 只能说明「实现与规格一致」，**不能**说明在真实材料上的泛化能力。
- 真实年报扫描已覆及 20 家 A 股公司，其中 15 家标准双列年报零误报（0/150）；其余 5 家（含普华永道四列「合并及公司」并排表的顺丰控股，以及存在多行科目拆行/子表头的 4 家）记为版式解析局限（`FAILURE_CASES` F-61）。
- 不做 OCR。扫描件 PDF 抽不出文本，需要人工录入或另接 OCR。
- 单机 SQLite（已启用 WAL + 连接锁 + `applications.version` 乐观锁）适合单实例演示；高并发多实例需切 PostgreSQL 与异步任务队列。
- `Dockerfile` 与 `docker-compose.yml` 已在 v1 期完成构建健康检查实测（27.5s，healthy，`docs/DEPLOY.md`）；v2 完整体系已完成 **219 个 pytest（`RAG_EMBED=tfidf`）** 与实机 DeepSeek 全链路验证。
- 轨道 A 消融（`artifacts/TRACK_A_COMPARISON.md`，`holdout7` 40 题）：四层受控 LLM 达 **28/28 (100.0%)、拒答 12/12、引用@1 0.964**；关闭 Decimal 工具跌至 **23/28 (82.1%)**。
- Week 4 全新 6 家未见 A 股公司 60 题冻结盲测（`eval-freeze-v2`，35/35 SHA-256 验真，`artifacts/BLIND_EVAL_V2.md`）：四层受控 LLM 机打可答 **41/42 (97.6%)** / 严格单位人工复核 **38/42 (90.5%)**，拒答召回 **18/18 (100.0%)**，引用@1 **0.976**，全面优于同期离线纯规则基线（机打 36/42 = 85.7% / 人工 34/42 = 81.0%，拒答召回 16/18 = 88.9%）。人工复核发现的 2 处单位解析/跨页单位盲区已记录于 `FAILURE_CASES.md`（F-68 / F-69），规划于 v2.1 演进修复。

---

## 2026-11-11 优化：真实年报、问答鲁棒性、角色权限、脱敏、SQL 统计

### 真实年报接入（公开年报不是贷款申请材料）
- `scripts/fetch_real_reports.py` 从巨潮资讯网下载 A 股 2024 年报：格力、三一、万科、宇通为开发用（`role=dev`）；海螺、中联为验证用（`role=validation`）；恒瑞、伊利、海康、长江电力、中国中免、万华化学、宁德时代、顺丰控股，以及第 9 轮第三批海天味业、中国中车、隆基绿能、牧原股份、立讯精密、迈瑞医疗只入库（`role=holdout_pool`，不调参、不跑勾稽/问答评测）。自动挑出信息页、诉讼/担保页、审计报告页和三张合并报表页，生成节选 PDF（页码标签 = 原年报页码）和 TXT，原文 sha256 写入 `data/real/SOURCES.md`。
- 解析：pypdf layout 模式按数字右边界划分「本期 / 上期」两列；同时做单位换算（元 / 千元 → 万元），并把舍入精度 `precision_wan` 用于勾稽容差：`max(0.01, precision × 项数 / 2)`。
- 新规则：FIN-008/009/010 明细加总，FIN-011 现金流量表勾稽。

### 问答（`src/rag/qa.py`）
路由顺序：越权 / 评级 / 预测门控 → 年份门控 → 口语改写 → 勾稽类问题走规则引擎（`rule_check`，答「勾稽通过 / 不符」并附规则说明与报表页引用）→ 点名科目时走结构化直取（同时给万元和原表数字）→ 抽取式。
- 向量：BGE-small-zh-v1.5（不可用时退回 tfidf，并在 diagnostics 中标明）；两路检索各自的第 1 名必须进入 top-k；证据门控 = 同一块满足「BM25 + 覆盖率」，或满足「BGE 相似度 ≥0.60 + 覆盖率 ≥0.34」。
- 问题中的客户简称不计入关键词。
- 调优纪律：只看开发集，最多 3 轮。结果和偏差见 FAILURE_CASES F-27..F-30。

### 角色、JWT 与水平越权隔离（`src/security/auth.py`、`src/workflow/service.py`）
- **认证**：`users` 表以 PBKDF2-HMAC-SHA256 存口令哈希；`POST /api/auth/login` 签发短期 HS256 JWT，请求头使用 `Authorization: Bearer <token>`。旧版 `X-Actor` 与静态 `X-Token` 一律 401。
- **纵向 RBAC**：API 用 `PERMISSIONS` 判断；审批类迁移（`pending_review→confirmed/rejected/need_supplement`，`need_supplement→rejected`）在 service 层再校验一次（先判状态合法性 409，再判角色 403 `role_forbidden`）。
- **横向 IDOR 隔离**：`PrecheckService.check_access` 校验申请单归属，客户经理仅能读写/修改/预审自己创建的申请单（`created_by == actor`），跨单访问其他客户经理的单据在 API 与 service 层均返回 403（`reason=owner_mismatch`）并审计 `permission_denied`；审批岗可见全行待审单。
- `audit_log.actor_role`：落库时按 users 表补写角色（system → 系统，未登记 → 未登记）。

### 脱敏（`src/security/masking.py`）
- 生效位置：API 响应（默认脱敏，`reveal=1` 返回明文并写 `reveal_sensitive` 审计）、审计 detail 落库前、logging filter。
- 规则：信用代码保留前 4 位和后 4 位；身份证号保留前 6 位和校验位；手机号显示为 3****4；企业名保留前 2 字和组织形式后缀，个人名只保留姓。
- 金额带千分位，正则要求前后都不是字母数字，因此不会被误脱敏（有单测）。
- 已知局限：材料原文里的人名（如法定代表人）不做脱敏；评测走 service 层，不经过脱敏。

### SQL 统计（`src/analytics.py`）
8 条 SQL，用到 GROUP BY、ROW_NUMBER / LEAD / SUM() OVER()、json_extract 和 julianday；接口 `GET /api/analytics` 只对审批岗开放；`scripts/sql_analytics.py` 会生成带实跑结果的 `docs/SQL_ANALYTICS.md`。
