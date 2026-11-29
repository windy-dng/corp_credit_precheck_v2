# 对公信贷材料智能预审平台（模拟）

> ⚠️ **边界声明**：本项目是**教学 / 作品集用的模拟平台**。申请材料均为作者编写的脱敏样例，每页都带「样例材料 sample」水印。系统**未接入**任何银行核心系统、征信系统或工商接口，预审结果**不构成授信意见**。`data/real/` 中的 20 份 A 股 2024 年报节选是**公开年报，不是贷款申请材料**（来源与 sha256 见 `data/real/SOURCES.md`）；其中 6 家用于原版勾稽评测，v2 Week 1 扩展了 15 家标准双列年报零误报校验，剩余公司保留给后续未见公司盲测。

客户经理把一笔对公贷款的材料交上来之后，系统完成以下几件事：

1. **登记材料**：支持 PDF/TXT，自动分类，sha256 去重，同类材料替换时留痕。
2. **按可配置的要件清单查缺件、查时效**：例如征信授权书超过 90 天、营业执照过期。
3. **用 24 条 Decimal 规则做报表勾稽、跨材料一致性检查和风险预警**：每条命中都给出 `rule_id`、严重度、算式，以及可以点开看原文的证据（文件 / 页 / 行）。
4. **由状态机给出「待补件」或「待人工复核」**：`applications.version` 乐观锁防止并发写覆盖（版本落后返回 409 `version_conflict`），非法流转一律拒绝。
5. **在本申请材料内做带引用的四层受控问答与可溯源复核简报草稿**：支持 `deterministic`（纯离线确定性基线）与 `llm_controlled`（**前置门控 → 确定性 Decimal 工具 → 出站脱敏受控 LLM → 原文引用/数字/单位硬核验 Fail-Closed**），兼容 DeepSeek / 通义千问 / 本机私有化 Ollama，默认 `LLM_MODE=off` 零外发；预审完成后可一键生成**可溯源人工复核简报草稿**（`POST /api/applications/{id}/review-brief`），逐条硬绑定 `rule_id`/`doc_code` 锚点与证据原文页码，编造锚点、篡改数字或越界授信建议自动剪除/降级。
6. **全程写审计日志**：谁（用户名 + 角色）、在什么时候、对哪笔申请、做了什么（与业务写同事务；受控 LLM 调用写入 `llm_call` 审计，双字段记录 `requested_model` 与上游实际 `served_model`，同步留痕 `generate_review_brief`）。
7. **纵/横向双重权限隔离（JWT）**：通过 `POST /api/auth/login` 签发短期 JWT（PBKDF2 口令哈希入库）；纵向校验角色（客户经理负责收单、上传、预审，审批岗负责确认、退回），横向校验归属（客户经理只能访问自己创建的申请单，越权操作他人申请单返回 403 `owner_mismatch`），所有越权尝试写入 `permission_denied` 审计。
8. **脱敏**：信用代码、证件号、手机号、客户名在 API 响应、审计落库和应用日志中都做脱敏；查看明文需要 `reveal=1`，并写审计。
9. **SQL 统计**：`GET /api/analytics`（审批岗），见 `docs/SQL_ANALYTICS.md`。

一句话：**可检索、可拒答、可勾稽、可审计**的对公预审流水线。

---

## 快速开始

### 方式一：一键脚本（推荐）

```bash
# Linux / macOS
bash scripts/run_demo.sh
# Windows：双击 scripts\run_demo.bat，或在命令行执行
scripts\run_demo.bat
```

脚本会依次创建 `.venv`、安装依赖、跑一遍 pytest，然后启动服务：

- **页面 UI**：http://127.0.0.1:8000/
- **API 文档（Swagger）**：http://127.0.0.1:8000/docs
- 健康检查：http://127.0.0.1:8000/health

运行要求：Python ≥ 3.11（已在 3.11 和 3.13 上跑通全部测试）。不需要联网下载模型，也没有任何 CDN 依赖。

### 方式二：手动

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # 按需修改 JWT 密钥、关闭演示登录或填入 DeepSeek API Key
RAG_EMBED=tfidf python -m pytest -q                   # Windows PowerShell: $env:RAG_EMBED="tfidf"; python -m pytest -q （215 passed）
uvicorn src.api.main:app --host 127.0.0.1 --port 8000
python -m src.eval_runner                             # 全量评测 → artifacts/eval_report.md
```

> 启用 **DeepSeek（`deepseek-chat`）** 或其他 OpenAI 兼容接口（通义千问百炼 / 本机 Ollama）：在 `.env` 中设置 `LLM_MODE=openai_compat` 与 `LLM_API_KEY=<你的密钥>`，然后运行 `RAG_EMBED=tfidf python scripts/smoke_deepseek.py` 验证问答 + 复核简报 + 双字段模型审计，或运行 `RAG_EMBED=tfidf python scripts/eval_track_a.py` 输出轨道 A 架构消融对比报告（`artifacts/TRACK_A_COMPARISON.md`）。默认 `LLM_MODE=off`，CI 与离线环境零外发。

> 本地不安装 `torch` / `sentence-transformers` 时，通过 `RAG_EMBED=tfidf` 使用纯离线字符二元 TF-IDF 向量（CI 默认模式）；装有 `requirements-bge.txt` 且缓存了 `BAAI/bge-small-zh-v1.5` 时默认使用 BGE。

### 方式三：Docker Compose

```bash
docker compose up --build      # 端口 8000，SQLite 与上传文件存放在 precheck_runtime 卷
```

> Docker 构建与运行日志（Docker 29.9.3，`docker build --no-cache` 27.5s，healthy）见 `docs/DEPLOY.md` 与 `artifacts/docker/`（为 v1 改造前实测记录；v2 Week 1 新增的 `PyJWT` 已写入 `requirements.txt`）。默认镜像不含 torch，问答向量侧会退回 tfidf；需要 BGE 时加 `--build-arg WITH_BGE=1`。

---

## 5 分钟演示脚本（面试时照着点）

打开 http://127.0.0.1:8000/ ：

1. **收单**：点击左侧「江岚新材料科技有限公司」样例按钮，生成一笔 800 万的保证贷款申请，状态为 `received`。「材料」页签里有 4 份 PDF，每份都有自动分类结果。
2. **非法迁移**：点击「尝试非法迁移(演示)」，系统会选一个当前不允许的目标状态（此时为 `confirmed`）发起迁移 → 返回 409，提示当前只允许进入 `auto_precheck`。
3. **自动预审**：点击「运行自动预审」→ 状态变为 `need_supplement`。「预审结果」页签显示：
   - 缺件：`DOC-GUA` 保证担保函、`DOC-CRA` 征信授权书
   - **FIN-001 资产负债表不平**：资产总计 8,800.00 ≠ 负债 + 权益 8,920.00，差额 −120.00 万元。点击证据可以弹出审计报告第 2 页原文，并高亮对应行。
   - RISK-001 营收同比下降 42.9%，RISK-003 由盈转亏（只做提示，不阻断）
   - **可溯源复核简报草稿**：在「预审结果」页签底部点击「生成复核简报草稿」，自动按「阻断项 / 待补件清单 / 风险预警」输出结构化草稿，每条附 `FIN-001`/`DOC-GUA`/`RISK-001` 锚点与原文页链接，并标注核验状态与免责声明。
4. **材料问答**：在「材料问答」页签提问
   - 「有哪些重大诉讼」→ 答案附 `2025年度审计报告 第4页` 的引用
   - 「2025年营业收入是多少」→ 结构化直取 5,600.00 万元
   - 「这笔贷款能不能批」→ 拒答（系统不出审批结论）
   - 「2019年营业收入」→ 拒答（材料中没有该年度）
5. **补件**：点击「加载样例补件包」，补充担保函、授权书和更正版 2025 审计报告。更正版会替换原报告，并写入 `replace_material` 审计。
6. **再预审**：再次点击「运行自动预审」→ 状态变为 `pending_review`。阻断项清零，只剩两条 RISK 提示。
7. **人工确认**：点击「人工确认通过」，在弹窗中填写意见（意见清空会被 API 以 409 拒绝）；确认后，状态变为 `confirmed`（终态，之后不可再改材料）。
8. **审计日志**：「审计日志」页签按时间列出整个过程：创建、上传、替换、5 次状态迁移（含 system 和 user）、被拒的非法迁移、每条规则命中、查看证据、问答。

截图（`docs/screenshots/`，v1 UI 实操截图）：`1_received.png` 收单、`2_precheck_need_supplement.png` 预审结果、`4_qa_citation.png` 带引用的问答、`5_audit_log.png` 审计日志。

其他样例：

- **瑞丰商贸（C）**：营业执照上的名称多了「（杭州）」→ CON-001；2025 报表的上年权益与 2024 报表对不上 → FIN-007；保证人担保 3000 万，而其净资产只有 4200 万、已有对外担保 5600 万 → RISK-005/006。
- **嘉禾农业（D）**：征信授权书超过 90 天 → DOC-CRA invalid；净利润 ≠ 利润总额 − 所得税 → FIN-004；营业期限早于贷款到期日 → CON-004；缺 2024 年报表。
- **华衡精密（A）**：干净样例，直接进入 `pending_review`，用作对照组。

API 用法示例（先登录换取 JWT，后续携带 `Authorization: Bearer <token>`）：

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"user:officer_li","password":"officer123"}' | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -X POST localhost:8000/api/applications/from-sample -H 'Content-Type: application/json' -H "Authorization: Bearer $TOKEN" -d '{"sample":"B_jianglan"}'
curl -X POST localhost:8000/api/applications/1/precheck -H 'Content-Type: application/json' -H "Authorization: Bearer $TOKEN" -d '{"expected_version":5}'
curl -X POST localhost:8000/api/applications/1/review-brief -H 'Content-Type: application/json' -H "Authorization: Bearer $TOKEN" -d '{"strategy":"auto"}'
curl -X POST localhost:8000/api/applications/1/ask -H 'Content-Type: application/json' -H "Authorization: Bearer $TOKEN" -d '{"question":"有哪些重大诉讼","mode":"hybrid"}'
curl -H "Authorization: Bearer $TOKEN" localhost:8000/api/applications/1/audit
```

---

## 演示账号（JWT 登录，请求头 `Authorization: Bearer <jwt>`）

| 账号 | 角色 | 本地演示口令 | 权限范围 |
|---|---|---|---|
| `user:officer_li` / `user:officer_wang` | 客户经理 | `officer123` | 仅可查看与操作自己名下的申请单（越权访问他人单据返回 403 `owner_mismatch`） |
| `user:approver_zhao` | 审批岗 | `approver123` | 可查看全行待审单并执行确认/退回；不可新建/上传/触发预审（403） |

UI 右上角切换账号时会自动调用 `/api/auth/login` 重新签发 JWT 并刷新列表（可直观演示客户经理间水平隔离）。生产部署设置 `DEMO_AUTH_ENABLED=0` 即可关闭 `/api/demo-users`；旧版 `X-Actor` 与静态 `X-Token` 一律返回 `401`。

## 规则清单（24 条，阈值见 `config/rules.json`）

| 类别 | 规则 |
|---|---|
| **勾稽 FIN**（high 命中会阻断） | FIN-001 资产 = 负债 + 权益；FIN-002 资产 = 流动 + 非流动；FIN-003 负债 = 流动 + 非流动；FIN-004 净利润 = 利润总额 − 所得税；FIN-005 利润总额 = 营业利润 + 营业外收支（medium）；FIN-006 关键科目缺失；FIN-007 跨期衔接（medium）；FIN-008/009/010 资产/负债/权益明细加总 = 合计；FIN-011 现金流量表（小计、净额 = 流入 − 流出、净增加额、期末 = 期初 + 净增加） |
| **一致性 CON**（high 命中会阻断） | CON-001 企业名称；CON-002 统一社会信用代码；CON-003 担保函被担保人及金额；CON-004 营业期限覆盖贷款到期日（medium）；CON-005 申请金额三处一致；CON-006 担保方式一致（medium） |
| **预警 RISK**（只提示） | RISK-001 营收同比下降；RISK-002 资产负债率；RISK-003 盈利恶化；RISK-004 经营现金流连续为负；RISK-005 担保额 / 保证人净资产；RISK-006 保证人总敞口；RISK-007 申请额 / 营收 |

要件清单（`config/checklist.json`）：借款申请书、营业执照（未过期）、近两年审计报告、保证担保函（担保方式为保证时必需）、征信授权书（≤90 天且签章）、股东会决议（≥1000 万时必需）。

---

## 评测结果（`python -m src.eval_runner` 实跑；完整报告见 `artifacts/eval_report.md`）

| 评测 | 结果 |
|---|---|
| ① 样例端到端（4 家 + 1 次补件） | 结论 5/5；规则 P/R = 1.0/1.0；缺件 P/R = 1.0/1.0 |
| ② 样例变异测试（192 例，含 18 个对照组） | FIN/CON 逐例一致 176/176；要件 16/16 |
| ④ 样例 PDF vs TXT | 586/586 字段一致 |
| ⑤ **真实年报·未篡改基线**（原 6 家，PDF 链路） | FIN 有效判定 60 条，**误报 0/60**（跳过 6 条 FIN-007：只有单期）；PDF/TXT 1635/1635 |
| ⑤ **真实年报·未篡改扩展**（15 家标准双列年报，v2 Week 1） | FIN 有效判定 **150 条，误报 0/150**；PDF/TXT **3929/3929**（20 家全量扫描为 15/20 零误报，另 5 家版式局限见 `FAILURE_CASES` F-61） |
| ⑤ **真实年报·篡改副本**（原 6 家，82 例 + 16 对照） | **检出 77/82 = 93.9%**（漏检 5 例是刻意保留的「营业收入」盲区，F-23）；对照组零命中 16/16 |
| ⑥ **真实年报问答·holdout6 官方基线**（40 题，r6 冻结只测一次） | BGE hybrid 可答 **25/28 = 89.3%**；拒答 P/R **11/12 = 0.917**（r6 冻结对外基线；Week 4 全新未见公司盲测完成后再决定是否更新对外口径） |
| ⑥ 真实年报问答·历史留出集 2（60 题，r1–r3 调优后只测一次） | BGE hybrid 答案 **32/42 = 76.2%**；拒答 P **16/20 = 0.80**，R **16/18 = 0.889**（调优前：24/42、13/17、13/18） |
| ⑦ **轨道 A：四层架构消融对照**（`holdout7` 历史跨公司参考集 40 题，DeepSeek 实跑，见 `artifacts/TRACK_A_COMPARISON.md`） | 完整四层架构（门控+Decimal工具+脱敏LLM+硬核验）可答 **28/28 (100.0%)**、拒答 P/R **12/12 (1.000)**、**引用@1 `0.964`**（离线基线 `0.893`）；关闭 Decimal 工具后可答跌至 **23/28 (82.1%)**、拒答 P 跌至 `0.706` 且触发 3 次核验拦截（**注**：本集为历史参考消融，不替代 Week 4 全新未见公司冻结盲测） |
| pytest | **215 passed**（`RAG_EMBED=tfidf`，含 JWT/IDOR 安全隔离、多线程乐观锁并发、出站脱敏与受控 LLM 硬校验、可溯源复核简报核验及 15 家真实年报回归） |

**怎么理解这些数字**：holdout6 的 **25/28（89.3%）/ 11/12** 是基于同批 6 家公司新出题的 r6 正式基线；轨道 A 消融实验证明确定性 Decimal 工具层可将受控 LLM 准确率从 82.1% 提升至 100.0%、引用@1 提升至 0.964，同时保持 12/12 拒答召回；接下来以 `eval-freeze-v2` 冻结代码与提示词，在全新抽样的 6 家未见 A 股公司上执行一次性盲测检验真实泛化能力。

## 项目结构

```
.env.example       环境变量模板（JWT 密钥 / DEMO_AUTH_ENABLED / RAG_EMBED / Week 2 LLM 预留）
.github/workflows/ GitHub Actions CI（RAG_EMBED=tfidf 自动回归）
config/            checklist.json（要件清单）  rules.json（阈值 / 停用）
data/samples/      4 家脱敏样例企业（txt + pdf + 补件包），manifest.json
data/eval/         gold_samples.json  rule_mutations.json  real_mutations.json  qa_gold.json  qa_holdout.json
                   qa_real_holdout*.json  qa_real_dev*.json
data/real/         20 家 A 股 2024 年报节选（PDF + TXT + meta.json）、SOURCES.md；原始全文不随包，用 scripts/fetch_real_reports.py 下载
src/api/           FastAPI 路由（JWT 登录 / 鉴权 / 乐观锁参数 / 响应脱敏）
src/workflow/      state_machine.py  service.py（业务 + 行级 IDOR + 乐观锁 + 同事务审计）
src/materials/     parser.py（PDF/TXT 版面解析）  checklist.py  dates.py
src/rules/         engine.py（24 条规则）
src/security/      auth.py（PBKDF2 口令哈希 / JWT / 角色权限）  masking.py（脱敏）
src/analytics.py   SQL 统计
src/llm/           gateway.py（出站 PII 脱敏网关）  client.py（httpx OpenAI 兼容客户端，支持 DeepSeek/Qwen/Ollama）
src/rag/           retriever.py（BM25+向量+RRF）  types.py  gates.py（前置门控）  tools.py（Decimal 工具）
                   llm_qa.py（受控编排）  verifier.py（原文/数字/单位硬校验）  review_brief.py（可溯源复核简报）  deterministic.py（离线基线）  qa.py（兼容门面）
src/db/            database.py（SQLite WAL，7 张表：含 applications.version 与 users.password_hash）
src/ui/            index.html  app.js  style.css（原生 JS，内存态 JWT + 乐观锁版本 + 策略切换/核验标识 + 复核简报面板）
src/eval_runner.py 全量评测（支持 `--strategy deterministic|llm_controlled` 对照）
scripts/           run_demo.sh/.bat  run_eval.sh/.bat  smoke_deepseek.py  eval_track_a.py  sql_analytics.py  gen_samples.py  build_mutations.py
tests/             pytest（215 用例：状态机 / 解析 / 规则 / JWT+IDOR / 乐观锁并发 / 受控 LLM 脱敏与核验 / 可溯源复核简报 / 真实年报 / 问答回归）
docs/              DESIGN.md  FAILURE_CASES.md  SQL_ANALYTICS.md  DEPLOY.md  RESUME_POINTS.md
```

重新生成样例和变异用例：`python scripts/gen_samples.py && python scripts/build_mutations.py`。

---

## 同步到 Windows「文档」

压缩包：`corp_credit_precheck.zip`，不含 .venv 和运行期数据。解压到 `C:\Users\<你的用户名>\Documents\corp_credit_precheck\`，然后双击 `scripts\run_demo.bat`。

---

## 简历要点

见 `docs/RESUME_POINTS.md`。
