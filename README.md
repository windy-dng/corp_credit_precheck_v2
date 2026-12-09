# 对公信贷材料预审（模拟）

[![CI](https://github.com/windy-dng/corp_credit_precheck_v2/actions/workflows/ci.yml/badge.svg)](https://github.com/windy-dng/corp_credit_precheck_v2/actions/workflows/ci.yml)

一笔对公申请送到复核岗之前，要先查材料是否齐全，再核对不同文件里的名称和金额，复算报表中的勾稽关系。这个项目把检查结果列成清单，每条规则命中都能回到原文的页和行，供人工复核。

贷款申请和补件材料是带水印的自编样例。用于检验解析和问答的年报来自巨潮资讯网公开披露，与样例贷款申请分开保存。演示没有接入银行核心、征信或工商系统，输出只用于复核练习。[样例材料](data/samples/) · [年报来源与校验值](data/real/SOURCES.md) · [盲测年报来源](data/real_blind_v2/SOURCES.md)

## 材料如何核验

解析器按 PDF 坐标区分本期和上期，保留原文位置。其中 11 条规则查报表勾稽，6 条查跨材料一致性，7 条给出风险提示，共 24 条。命中记录带有规则编号、算式和证据。缺件、阻断项和风险提示分别进入复核简报。[规则与阈值](config/rules.json) · [材料要件](config/checklist.json)

材料问答默认离线运行。启用模型后，先检查问题是否属于当前企业、期间和材料范围，再用检索或 `Decimal` 工具取数。发送给外部模型前会脱敏，返回的数值和引用需要再次核验。客户经理与复核岗有不同操作权限，补件、退回和确认均留有记录。[系统设计](docs/DESIGN.md) · [部署说明](docs/DEPLOY.md)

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
RAG_EMBED=tfidf python -m pytest -q                   # Windows PowerShell: $env:RAG_EMBED="tfidf"; python -m pytest -q
uvicorn src.api.main:app --host 127.0.0.1 --port 8000
python -m src.eval_runner                             # 运行评测并生成 artifacts/eval_report.md
```


> 本地不安装 `torch` / `sentence-transformers` 时，通过 `RAG_EMBED=tfidf` 使用纯离线字符二元 TF-IDF 向量（CI 默认模式）；装有 `requirements-bge.txt` 且缓存了 `BAAI/bge-small-zh-v1.5` 时默认使用 BGE。

### 方式三：Docker Compose

```bash
docker compose up --build      # 端口 8000，SQLite 与上传文件存放在 precheck_runtime 卷
```

部署参数和本地演示记录见 [部署说明](docs/DEPLOY.md)。


## 从一个补件案例看结果

打开 [演示页面](http://127.0.0.1:8000/)，载入「江岚新材料」样例，点击「运行自动预审」。这笔申请缺保证担保函和征信授权书。财报中的资产合计为 8,800 万元，负债与权益合计为 8,920 万元。点开 `FIN-001` 可看到 120 万元的差额来自哪一页。载入补件包后再跑一次，观察待补件清单和申请状态如何变化。

### 界面预览

以下为 v1 界面。v2 增加了账号切换和复核简报面板。

| 自动预审与勾稽原文高亮（`need_supplement`） | 受控材料问答与页级原文引用 |
| :---: | :---: |
| ![自动预审结果与原文高亮](docs/screenshots/2_precheck_need_supplement.png) | ![受控问答与页级引用](docs/screenshots/4_qa_citation.png) |

<details>
<summary>展开查看其余界面截图（样例收单与全链路审计日志）</summary>

| 样例收单与自动分类（`received`） | 全链路审计日志回放 |
| :---: | :---: |
| ![样例收单](docs/screenshots/1_received.png) | ![全链路审计日志](docs/screenshots/5_audit_log.png) |

</details>

## 换一批公司后，问答还能答对多少

冻结代码和提示词后，用 6 家此前未见公司的 2024 年报节选测了 60 道题。其中 42 道有材料可答，18 道应拒答。对照组使用离线规则，两组使用相同题目。模型组的请求别名为 `deepseek-chat`，评测时上游返回 `deepseek-flash`。[冻结清单](artifacts/FREEZE_MANIFEST.md) · [完整报告与逐题记录](artifacts/BLIND_EVAL_V2.md)

| 计分方式 | 离线规则 | 受控模型 |
| --- | ---: | ---: |
| 可答题答对，人工复核金额单位 | 34/42 | 38/42 |
| 可答题答对，自动评分 | 36/42 | 41/42 |
| 该拒答的题中，实际拒答 | 16/18 | 18/18 |
| 所有拒答中，确实应该拒答 | 16/18 | 18/19 |

三道模型答案在自动评分时判对，人工复核时因单位错误扣分。例如在中兴通讯的节选中，第 11 页写着「单位：百万元」，第 12 页的续表没有重复表头。系统找到了资产总额 `207,323.2`，回答时却写成「亿元」。另外，模型组有一道可答题被核验器拦下，所以 18 道应拒答题全部拒答的同时，也出现了一次误拒。[单位错误 F-68、F-69](docs/FAILURE_CASES.md) · [盲测报告](artifacts/BLIND_EVAL_V2.md)

## 复现与对照

在已安装依赖的环境运行。`RAG_EMBED=tfidf` 使用离线检索，可在 `.env` 中设置，或设置同名环境变量。默认 `LLM_MODE=off`。

```bash
python -m pytest -q
python -m src.eval_runner
python scripts/eval_blind_v2.py --only-rules
python scripts/eval_blind_v2.py --configs deterministic
```

如需复现受控模型组，按 [配置模板](.env.example) 设置 `LLM_MODE=openai_compat`、接口地址、模型和密钥，再运行 `python scripts/eval_blind_v2.py`。脚本会校验冻结文件和题集的哈希。外部服务可能更新，比较结果时请同时记录它实际返回的模型名。

- [冻结题集](data/eval/qa_blind_v2.json) 和 [校验值](data/eval/qa_blind_v2.sha256)
- [样例、变异测试和年报规则评测](artifacts/eval_report.md)
- [关闭计算工具等组件的消融对照](artifacts/TRACK_A_COMPARISON.md) 和 [运行脚本](scripts/eval_track_a.py)
- [已知失败案例](docs/FAILURE_CASES.md) 和 [项目总览](PROJECT_SUMMARY.md)

## 规则清单（24 条，阈值见 [config/rules.json](config/rules.json)）

| 类别 | 规则 |
|---|---|
| **勾稽 FIN**（high 命中会阻断） | FIN-001 资产 = 负债 + 权益；FIN-002 资产 = 流动 + 非流动；FIN-003 负债 = 流动 + 非流动；FIN-004 净利润 = 利润总额 − 所得税；FIN-005 利润总额 = 营业利润 + 营业外收支（medium）；FIN-006 关键科目缺失；FIN-007 跨期衔接（medium）；FIN-008/009/010 资产/负债/权益明细加总 = 合计；FIN-011 现金流量表（小计、净额 = 流入 − 流出、净增加额、期末 = 期初 + 净增加） |
| **一致性 CON**（high 命中会阻断） | CON-001 企业名称；CON-002 统一社会信用代码；CON-003 担保函被担保人及金额；CON-004 营业期限覆盖贷款到期日（medium）；CON-005 申请金额三处一致；CON-006 担保方式一致（medium） |
| **预警 RISK**（只提示） | RISK-001 营收同比下降；RISK-002 资产负债率；RISK-003 盈利恶化；RISK-004 经营现金流连续为负；RISK-005 担保额 / 保证人净资产；RISK-006 保证人总敞口；RISK-007 申请额 / 营收 |

要件清单（[config/checklist.json](config/checklist.json)）：借款申请书、营业执照（未过期）、近两年审计报告、保证担保函（担保方式为保证时必需）、征信授权书（≤90 天且签章）、股东会决议（≥1000 万时必需）。


## 开源协议

本项目采用 [MIT License](LICENSE) 开源。
