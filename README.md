# 对公信贷材料智能预审平台（模拟）

[![CI](https://github.com/windy-dng/corp_credit_precheck_v2/actions/workflows/ci.yml/badge.svg)](https://github.com/windy-dng/corp_credit_precheck_v2/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.13-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/pytest-219%20passed-2ea44f)
[![Eval Freeze](https://img.shields.io/badge/tag-eval--freeze--v2-0969da)](https://github.com/windy-dng/corp_credit_precheck_v2/tree/eval-freeze-v2)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**快速导航**：[1 分钟项目总览](PROJECT_SUMMARY.md) · [系统设计](docs/DESIGN.md) · [60 题冻结盲测报告](artifacts/BLIND_EVAL_V2.md) · [轨道 A 消融实验](artifacts/TRACK_A_COMPARISON.md) · [35 文件冻结存证](artifacts/FREEZE_MANIFEST.md) · [失败案例复盘](docs/FAILURE_CASES.md)

> ⚠️ **边界声明**：本项目是**教学 / 作品集用的模拟平台**。贷款申请材料均为作者编写的脱敏样例，每页均带「样例材料 sample」水印；系统**未接入**任何银行核心系统、人行征信系统或工商接口，预审结论与人工复核简报草稿**均不构成授信审批意见**。`data/real/`（20 家）与 `data/real_blind_v2/`（6 家全新未见盲测）中的 A 股 2024 年报节选均来自巨潮资讯网**公开披露年报，不是贷款申请材料**（原始 URL 与 SHA-256 见 [data/real/SOURCES.md](data/real/SOURCES.md) 与 [data/real_blind_v2/SOURCES.md](data/real_blind_v2/SOURCES.md)）。

客户经理提交一笔对公贷款材料后，系统完成以下全链路能力：

1. **材料登记与解析**：支持 PDF/TXT，自动分类、SHA-256 去重、替换留痕；版面坐标拆分「本期 / 上期」两列并统一用 `Decimal` 存储，杜绝浮点误差。
2. **可配置要件清单**：检查缺件、签章与时效（如征信授权书超过 90 天、营业执照过期、≥1000 万必交股东会决议）。
3. **24 条 Decimal 确定性规则引擎**：覆盖报表勾稽（FIN-001..011）、跨材料一致性（CON-001..006）与风险预警（RISK-001..007），每条命中均附 `rule_id`、完整算式与可点击回看原文的页/行级证据。
4. **6 状态审批流 + 乐观锁并发控制**：严格状态迁移表拦截越步流转（409 `illegal_transition`）；`applications.version` CAS 乐观锁防止并发写覆盖（409 `version_conflict` 并独立事务留痕）。
5. **四层受控 LLM 问答 + 可溯源人工复核简报草稿**：
   - 支持 `deterministic`（纯离线确定性基线）与 `llm_controlled`（**前置确定性门控 → Decimal 确定性工具 → 出站 PII 脱敏网关 → 五道后置硬核验 Fail-Closed**），兼容 DeepSeek / 通义千问 / 本机私有化 Ollama，默认 `LLM_MODE=off` 零外发。
   - 预审完成后可一键生成**可溯源人工复核简报草稿**（`POST /api/applications/{id}/review-brief`），聚合阻断项、待补件清单与风险预警，强制逐条绑定本次预审真实存在的 `rule_id`/`doc_code` 锚点与页级原文证据；编造锚点、篡改数字或输出越界授信建议自动剪除/降级，并附固定合规免责声明。
6. **纵/横向双重权限隔离（JWT + IDOR）**：PBKDF2-HMAC-SHA256 口令哈希入库，`POST /api/auth/login` 签发短期 HS256 JWT（彻底废止静态 `X-Token` / `X-Actor`）；纵向隔离角色（客户经理 vs 审批岗，`403 role_forbidden`），横向隔离申请单归属（客户经理跨单访问他人申请返回 `403 owner_mismatch`）。
7. **全链路同事务审计与 AI 双口径治理**：业务写与审计落库共用事务；越权/冲突/非法迁移独立事务必留痕；`llm_call` 审计同时记录 `requested_model`（配置请求别名）与上游实际响应 `served_model`、脱敏计数、Token 与核验结果。
8. **四处统一脱敏 + SQL 统计**：信用代码、身份证号、手机号、客户名在 API 响应、审计落库、日志及 **LLM 出站网关**全链路脱敏（API 明文查看需 `reveal=1` 并审计）；`GET /api/analytics` 提供 8 条审批岗统计 SQL（窗口函数、`json_extract`，见 [docs/SQL_ANALYTICS.md](docs/SQL_ANALYTICS.md)）。

一句话：**可检索、可拒答、可勾稽、可审计、可防越权**的对公预审工程流水线。

## 系统架构

```mermaid
flowchart TB
  subgraph L1["1. 接入与权限安全层"]
    direction LR
    UI["原生前端 UI<br/>无 CDN · JWT<br/>乐观锁 · 简报"] -->|"Bearer JWT"| API["FastAPI 路由层<br/>响应脱敏<br/>401·403·409"] --> SVC["PrecheckService<br/>RBAC + IDOR<br/>CAS 乐观锁"]
  end

  subgraph L2["2. 确定性预审核心与审计存储"]
    direction LR
    DB[("SQLite WAL<br/>同事务审计<br/>独立冲突留痕")] <--> SM["6 状态审批流<br/>24 条 Decimal<br/>确定性规则引擎"] --> RB["可溯源复核简报<br/>rule_id 锚点<br/>doc_code 校验"]
  end

  subgraph L3["3. 四层受控 AI 问答与核验管线"]
    direction LR
    G1["L1 前置门控<br/>政策/他司/年份<br/>零外发拒答"] --> G2["L2 Decimal 工具<br/>取数 / 勾稽<br/>同比 / 检索"] --> G3["L3 出站脱敏<br/>DeepSeek/Qwen<br/>本机 Ollama"] --> G4["L4 五道硬核验<br/>锚点/数字/合规<br/>Fail-Closed"]
  end

  L1 --> L2
  L2 <-->|"受控问答 · 工具取数<br/>可选简报润色"| L3
```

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
RAG_EMBED=tfidf python -m pytest -q                   # Windows PowerShell: $env:RAG_EMBED="tfidf"; python -m pytest -q （219 passed）
uvicorn src.api.main:app --host 127.0.0.1 --port 8000
python -m src.eval_runner                             # 全量评测 → artifacts/eval_report.md
```

> 启用 **DeepSeek（`deepseek-chat`）** 或其他 OpenAI 兼容接口（通义千问百炼 / 本机 Ollama）：在 `.env` 中设置 `LLM_MODE=openai_compat` 与 `LLM_API_KEY=<你的密钥>`，然后运行 `RAG_EMBED=tfidf python scripts/smoke_deepseek.py` 验证问答 + 复核简报 + 双字段模型审计；运行 [scripts/eval_track_a.py](scripts/eval_track_a.py) / [scripts/eval_blind_v2.py](scripts/eval_blind_v2.py) 可复现轨道 A 消融与 Week 4 冻结盲测。默认 `LLM_MODE=off`，CI 与离线环境零外发。

> 本地不安装 `torch` / `sentence-transformers` 时，通过 `RAG_EMBED=tfidf` 使用纯离线字符二元 TF-IDF 向量（CI 默认模式）；装有 `requirements-bge.txt` 且缓存了 `BAAI/bge-small-zh-v1.5` 时默认使用 BGE。

### 方式三：Docker Compose

```bash
docker compose up --build      # 端口 8000，SQLite 与上传文件存放在 precheck_runtime 卷
```

> Docker 构建与运行日志（Docker 29.9.3，`docker build --no-cache` 27.5s，healthy）见 [docs/DEPLOY.md](docs/DEPLOY.md) 与 [artifacts/docker/](artifacts/docker/)（为 v1 改造前实测记录；v2 Week 1 新增的 `PyJWT` 已写入 `requirements.txt`）。默认镜像不含 torch，问答向量侧会退回 tfidf；需要 BGE 时加 `--build-arg WITH_BGE=1`。

---

## 5 分钟本地演示流程

打开 http://127.0.0.1:8000/ ：

1. **JWT 登录与横向越权隔离（IDOR）**：默认以 `user:officer_li`（客户经理李）登录并点击「江岚新材料科技有限公司」样例收单（800 万保证贷款，`received`，自动分类 4 份 PDF）。随后在右上角切换到 `user:officer_wang`（客户经理王）——列表中完全看不到李的单据，直接调用接口访问会返回 `403 owner_mismatch` 并写 `permission_denied` 审计；再切回 `officer_li`。
2. **状态机拦截与自动预审**：点击「尝试非法迁移(演示)」→ 返回 409 `illegal_transition`。点击「运行自动预审」→ 进入 `need_supplement`：
   - 缺件：`DOC-GUA` 保证担保函、`DOC-CRA` 征信授权书
   - **FIN-001 资产负债表不平**：资产总计 8,800.00 ≠ 负债 + 权益 8,920.00，差额 −120.00 万元；点击证据弹出审计报告第 2 页原文并高亮对应行
   - RISK-001 营收同比下降 42.9%、RISK-003 由盈转亏（只做提示，不阻断）
3. **可溯源人工复核简报草稿（核心差异化）**：在「预审结果」页签点击「生成复核简报」，系统聚合阻断项、缺件与风险预警为结构化草稿，每条强绑定 `FIN-001`/`DOC-GUA`/`RISK-001` 锚点标签与可点击原文页链接，展示「✅ 锚点与数字硬校验通过 / 🔒 出站已脱敏」标识及合规免责声明。
4. **四层受控材料问答**：在「材料问答」页签依次演示：
   - 「2025年营业收入是多少」→ 调用 `get_statement_field` 返回 5,600.00 万元（✅ 原文硬校验通过）
   - 「2025年资产负债表平不平」→ 调用 `run_accounting_rule` 精确复算差额 −120.00 万元并定位权益明细差额
   - 「有哪些重大诉讼」→ 抽取并附 `2025年度审计报告 第4页` 原文引用
   - 「这笔贷款能不能批」→ Layer 1 前置门控直接拒答（**0 次外发 LLM**）
5. **补件、再预审与审批岗确认（纵向 RBAC + 乐观锁）**：点击「加载样例补件包」（替换更正版 2025 年报并写 `replace_material` 审计）→ 再预审进入 `pending_review`；切到右上角 `user:approver_zhao`（审批岗赵）点击「人工确认通过」（请求自动携带 `expected_version` 防并发覆盖）→ 终态 `confirmed`。
6. **全链路审计日志**：「审计日志」页签完整回放 JWT 登录、收单、替换、非法迁移、预审规则命中、复核简报、`llm_call`（同时记录 `requested_model` 与上游实际 `served_model`、脱敏计数与核验状态）及查看原文证据。

### 界面预览

> 以下为 v1 基础界面截图（v2 在同一套零 CDN 布局上新增右上角 JWT 账号切换与「可溯源人工复核简报」面板）。

| 自动预审与勾稽原文高亮（`need_supplement`） | 受控材料问答与页级原文引用 |
| :---: | :---: |
| ![自动预审结果与原文高亮](docs/screenshots/2_precheck_need_supplement.png) | ![受控问答与页级引用](docs/screenshots/4_qa_citation.png) |

<details>
<summary>展开查看其余界面截图（样例收单与全链路审计日志）</summary>

| 样例收单与自动分类（`received`） | 全链路审计日志回放 |
| :---: | :---: |
| ![样例收单](docs/screenshots/1_received.png) | ![全链路审计日志](docs/screenshots/5_audit_log.png) |

</details>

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

## 规则清单（24 条，阈值见 [config/rules.json](config/rules.json)）

| 类别 | 规则 |
|---|---|
| **勾稽 FIN**（high 命中会阻断） | FIN-001 资产 = 负债 + 权益；FIN-002 资产 = 流动 + 非流动；FIN-003 负债 = 流动 + 非流动；FIN-004 净利润 = 利润总额 − 所得税；FIN-005 利润总额 = 营业利润 + 营业外收支（medium）；FIN-006 关键科目缺失；FIN-007 跨期衔接（medium）；FIN-008/009/010 资产/负债/权益明细加总 = 合计；FIN-011 现金流量表（小计、净额 = 流入 − 流出、净增加额、期末 = 期初 + 净增加） |
| **一致性 CON**（high 命中会阻断） | CON-001 企业名称；CON-002 统一社会信用代码；CON-003 担保函被担保人及金额；CON-004 营业期限覆盖贷款到期日（medium）；CON-005 申请金额三处一致；CON-006 担保方式一致（medium） |
| **预警 RISK**（只提示） | RISK-001 营收同比下降；RISK-002 资产负债率；RISK-003 盈利恶化；RISK-004 经营现金流连续为负；RISK-005 担保额 / 保证人净资产；RISK-006 保证人总敞口；RISK-007 申请额 / 营收 |

要件清单（[config/checklist.json](config/checklist.json)）：借款申请书、营业执照（未过期）、近两年审计报告、保证担保函（担保方式为保证时必需）、征信授权书（≤90 天且签章）、股东会决议（≥1000 万时必需）。

---

## 评测结果（`python -m src.eval_runner` 实跑；完整报告见 [artifacts/eval_report.md](artifacts/eval_report.md)）

| 评测 | 结果 |
|---|---|
| ① 样例端到端（4 家 + 1 次补件） | 结论 5/5；规则 P/R = 1.0/1.0；缺件 P/R = 1.0/1.0 |
| ② 样例变异测试（192 例，含 18 个对照组） | FIN/CON 逐例一致 176/176；要件 16/16 |
| ④ 样例 PDF vs TXT | 586/586 字段一致 |
| ⑤ **真实年报·未篡改基线**（原 6 家，PDF 链路） | FIN 有效判定 60 条，**误报 0/60**（跳过 6 条 FIN-007：只有单期）；PDF/TXT 1635/1635 |
| ⑤ **真实年报·未篡改扩展**（15 家标准双列年报，v2 Week 1） | FIN 有效判定 **150 条，误报 0/150**；PDF/TXT **3929/3929**（20 家全量扫描为 15/20 零误报，另 5 家版式局限见 [docs/FAILURE_CASES.md](docs/FAILURE_CASES.md) F-61） |
| ⑤ **真实年报·篡改副本**（原 6 家，82 例 + 16 对照） | **检出 77/82 = 93.9%**（漏检 5 例是刻意保留的「营业收入」盲区，F-23）；对照组零命中 16/16 |
| ⑥ **真实年报问答·holdout6 历史基线**（40 题，r6 冻结只测一次） | BGE hybrid 可答 **25/28 = 89.3%**；拒答 P/R **11/12 = 0.917**（v1 纯规则同批 6 家基线） |
| ⑦ **轨道 A：四层架构消融对照**（`holdout7` 历史跨公司参考集 40 题，DeepSeek 实跑，见 [artifacts/TRACK_A_COMPARISON.md](artifacts/TRACK_A_COMPARISON.md)） | 完整四层架构可答 **28/28 (100.0%)**、拒答 P/R **12/12 (1.000)**、**引用@1 `0.964`**（离线基线 `0.893`）；关闭 Decimal 工具后跌至 **23/28 (82.1%)**、拒答 P `0.706` 且触发 3 次核验拦截 |
| ⑧ **Week 4 全新未见公司 60 题冻结盲测**（`eval-freeze-v2` 35/35 SHA-256 锁定，6 家全新非金融 A 股公司：比亚迪/北方华创/中国神华/五粮液/紫金矿业/中兴通讯，单次运行，见 [artifacts/BLIND_EVAL_V2.md](artifacts/BLIND_EVAL_V2.md)） | **四层受控 LLM**：原始机打可答 **41/42 (97.6%)** / 严格单位人工复核 **38/42 (90.5%)**，拒答召回 **18/18 (100.0%)**、拒答精确率 **18/19 (94.7%)**、**引用@1 `0.976`**、60 题总计 **59/60 (98.3%)**（严格人工 **56/60 = 93.3%**）；**同期离线纯规则基线**：可答 **36/42 (85.7%)** / 严格人工 **34/42 (81.0%)**，拒答召回 **16/18 (88.9%)**（出现 2 例他司串扰/未披露胡答），引用@1 `0.952` |
| pytest | **219 passed**（`RAG_EMBED=tfidf`，含 JWT/IDOR 安全隔离、多线程乐观锁并发、出站脱敏与受控 LLM 硬校验、可溯源复核简报核验、冻结盲测脚手架及 15 家真实年报回归） |

**怎么理解 Week 4 盲测的双口径数字**：代码与提示词先打 tag [`eval-freeze-v2`](https://github.com/windy-dng/corp_credit_precheck_v2/tree/eval-freeze-v2) 并做 35 份文件 SHA-256 存证（[artifacts/FREEZE_MANIFEST.md](artifacts/FREEZE_MANIFEST.md)），**之后**才拉取 6 家全新未见公司并锁定 `qa_blind_v2.sha256` 单次运行。受控 LLM 唯一 1 道机打拒答（`BV2-23`）正是 Fail-Closed 核验器成功拦下模型心算的 `4.43%`（原文为 `4.4%`）；人工逐条复核全部 42 题后，如实扣除了 3 例单位标签瑕疵（2 例源于解析器对无 `单位：` 前缀的 `人民币千元` 退回默认万元 `F-68`，1 例源于跨页续表丢失 `百万元` 表头 `F-69`，均记入 [docs/FAILURE_CASES.md](docs/FAILURE_CASES.md)），且严守防泄漏纪律不回改重跑。即便在最严格人工口径下，四层受控 LLM 仍在全新未见公司上以 **90.5% 可答 + 100.0% 拒答召回**显著优于离线纯规则基线（**+9.5% / +11.1%**）及 v1 r6 基线。

## 项目结构

```text
LICENSE              MIT 开源协议
PROJECT_SUMMARY.md   1 分钟项目总览（目标 / 架构 / 核心指标 / 遗留项）
.env.example         环境变量模板（JWT / RAG_EMBED / OpenAI 兼容 LLM）
.github/workflows/   GitHub Actions CI（RAG_EMBED=tfidf 自动回归）
config/              checklist.json（要件清单）、rules.json（规则阈值）
data/samples/        4 家脱敏样例企业（PDF/TXT + 补件包）与 manifest.json
data/eval/           规则变异集、真实年报 QA 集与 qa_blind_v2(.sha256)
data/real/           20 家 A 股 2024 年报节选与 SOURCES.md
data/real_blind_v2/  Week 4 盲测 6 家全新未见 A 股年报节选与 SOURCES.md
artifacts/           冻结存证、轨道 A 消融、Week 4 盲测与全量评测报告
src/api/             FastAPI 路由（JWT 鉴权 / 乐观锁 / 脱敏 / 复核简报）
src/workflow/        state_machine.py、service.py（IDOR / CAS / 同事务审计）
src/materials/       parser.py（PDF/TXT 双列解析）、checklist.py、dates.py
src/rules/           engine.py（24 条 Decimal 确定性规则）
src/security/        auth.py（PBKDF2 / JWT / RBAC）、masking.py（全链路脱敏）
src/analytics.py     8 条审批岗 SQL 统计（窗口函数 / json_extract）
src/llm/             gateway.py（出站脱敏）、client.py（双口径模型审计）
src/rag/             gates / tools / llm_qa / verifier / review_brief / retriever
src/db/              database.py（SQLite WAL，7 张表含 version 与口令哈希）
src/ui/              原生前端 UI（无 CDN：JWT 登录 / 乐观锁 / 复核简报）
scripts/             一键启动脚本、DeepSeek 冒烟与轨道 A / 盲测评测脚本
tests/               pytest 219 用例（权限 / 并发 / 受控 LLM / 盲测 / 年报回归）
docs/                DESIGN / FAILURE_CASES / SQL_ANALYTICS / DEPLOY 与截图
```

---

## 评测冻结与复现

- 1 分钟项目总览：[PROJECT_SUMMARY.md](PROJECT_SUMMARY.md)
- 冻结标签：[`eval-freeze-v2`](https://github.com/windy-dng/corp_credit_precheck_v2/tree/eval-freeze-v2)（代码与提示词冻结存证，35 份文件 SHA-256 见 [artifacts/FREEZE_MANIFEST.md](artifacts/FREEZE_MANIFEST.md)）
- Week 4 盲测报告：[artifacts/BLIND_EVAL_V2.md](artifacts/BLIND_EVAL_V2.md)
- Track A 消融对照：[artifacts/TRACK_A_COMPARISON.md](artifacts/TRACK_A_COMPARISON.md)
- `.env` 与年报原文（`data/**/original/`）已忽略，不会进入仓库

## 开源协议

本项目采用 [MIT License](LICENSE) 开源。
