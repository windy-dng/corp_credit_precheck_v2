# Week 4 盲测代码与提示词冻结清单（`eval-freeze-v2`）

- 冻结时间：2026-11-29T18:00:28+08:00
- 核心代码提交 SHA：`35b5c33179a33c9bb8f95feb3f5c4bdd06006b93`（此后至 `BLIND_EVAL_V2.md` 出炉前，严禁修改 `src/` 与 `config/` 任何文件）
- 运行环境：Python `3.13.9` / `Windows-11-10.0.26200-SP0`
- 提示词版本：`v2.0-controlled`（定义于 `src/config.py`、`src/rag/llm_qa.py`、`src/rag/review_brief.py`）
- 冻结前验收：Track A 40 题消融 `llm_controlled` 28/28 (100.0%)、拒答 12/12、引用@1 0.964；pytest 215/215 通过。

## 预注册盲测协议（`blind_eval_v2`，写于拉取任何新公司年报之前）

- **选股原则**：严格避开 `data/real/SOURCES.md` 已有 20 家公司与历史留出集，挑选 6 家全新非金融 A 股龙头企业（覆盖 6 个实体行业，符合对公授信非金融借款人场景）：
  1. `byd_002594` 比亚迪（汽车制造）
  2. `naura_002371` 北方华创（半导体设备）
  3. `zijin_601899` 紫金矿业（有色金属采选冶）
  4. `shenhua_601088` 中国神华（煤炭与综合能源）
  5. `zte_000063` 中兴通讯（通信设备制造）
  6. `wuliangye_000858` 五粮液（食品饮料/白酒）
- **题量配额**：每家 10 题，共 **60 题**（可答 **42 题 / 70%** + 应拒 **18 题 / 30%**）：
  - 可答 7 类/家：标准主表科目、简称/扣非/每股指标、同比或差额计算、会计勾稽平衡、非报表事实抽取 ×2、单位/跨页细节；
  - 应拒 3 类/家：他司串扰、越界历史年份、政策/授信越界或节选未披露细节。
- **执行纪律**：题集写完先生成 `data/eval/qa_blind_v2.sha256`，然后**单次运行** `deterministic` vs `llm_controlled` 对照，原始机打分与人工复核分双口径写入 `artifacts/BLIND_EVAL_V2.md`，**绝不回改代码重跑**。

## 冻结文件 SHA-256 校验表（`src/**/*.py` + `config/**/*.json`）

| 文件 | SHA-256 | 字节数 |
|---|---|---|
| `config/checklist.json` | `81349c9948d5bcd40e8e8f919068e0171aa5bd96cd724a3b4567fcd4731806ef` | 1136 |
| `config/rules.json` | `b86c15afc569ba5a236aee2aee2182010a7322f5dcb677cc8abbf65898bf349e` | 406 |
| `src/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/analytics.py` | `e29e8a0b6fcd456d3c8910271a4141755eee16616add4f94cb3aaa3746a5287e` | 4131 |
| `src/api/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/api/main.py` | `f72e5a07bea26a46c74e758d13be2e7d815c3f8ac9514a9ac4c6f98b8b1d4544` | 17471 |
| `src/config.py` | `92601f94fe074c1fb4d0d1113ee5c943894c82e71f5cf9abd6a9ce1b85305e9a` | 3714 |
| `src/db/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/db/database.py` | `4ee5013c8c842cd21a0decdf57292be8004c9d81d01c2b3fb69431891bc76253` | 7056 |
| `src/eval_runner.py` | `223884791fbd032337fb476dbe493b42b46b786a413613a10d9907d8a85916a8` | 34862 |
| `src/llm/__init__.py` | `778abafcfba22161774ac24b14c15ae7952c7de5006ec475cb35939ae75ac3d7` | 359 |
| `src/llm/client.py` | `9d742206a400f7094956fda572c3aa9628a6439f6d979607c9b25ad1adddabda` | 5627 |
| `src/llm/gateway.py` | `1d61e5cfb7e3ff7f93424a708c7bd07cbb60df91f33d18bbba8760d0a8b8ee3a` | 4773 |
| `src/materials/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/materials/checklist.py` | `c0af04d9182a2bb0cce633c9aecbae49906aa1ffe985bc4c853c66546e1e14c1` | 4910 |
| `src/materials/dates.py` | `72940b615d4fd259369c1114233513cf5e715c54bc40231e1348fbe5d001b551` | 607 |
| `src/materials/parser.py` | `b5e763f636a129027a814056f7941c52b966d00d612c434361543a2607144dcc` | 23685 |
| `src/rag/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/rag/deterministic.py` | `0a4dcc7a6e214eace4c2a62ab4439fc75cb1cb3be95b321fc4c0c923071b0259` | 78790 |
| `src/rag/gates.py` | `b633a58dd4d9d1fba73c70e648a41be746254581eb7a7619b8ace613602b892d` | 23651 |
| `src/rag/llm_qa.py` | `d93328d227206349a7f1b48e69b25b901044683700c6bcfebeccccbd6dfe60a1` | 14971 |
| `src/rag/qa.py` | `0b86147b021ac49a80584a45bd57473b7f5313caa898e9f6bc1c77c7fb19ecda` | 1610 |
| `src/rag/retriever.py` | `490956ffb2831219e34efa95585dc323e857fd3c0c54ca943082c45a9ef26809` | 9760 |
| `src/rag/review_brief.py` | `54e44da21e5181fdcb6ac44554fd8ef4b735995699e120220f231ae260de9c4b` | 23503 |
| `src/rag/tools.py` | `e2b5b4901b65c51777d702253e4fed8c5c7f33c0b66d6740d6eae7a6403c3b6e` | 19305 |
| `src/rag/types.py` | `8b7db9921e4ef55ba8ab560c61174683c7be233c9b18d04050b6d599453feaa5` | 582 |
| `src/rag/verifier.py` | `4f11911da3190df5ae9242ebe99dbc499a54cb07dcab43c6873ca39f2654b1fa` | 8542 |
| `src/rules/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/rules/engine.py` | `cc98ddfa05c25b3642f985a1623061f483796be0f56b5cb62f33781cc60cd7d5` | 30442 |
| `src/security/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/security/auth.py` | `90d9fda1e5f86b1fa8995f834a0d26e9d448cd108fffb25938384dc8a72149be` | 4738 |
| `src/security/masking.py` | `dd88cc04b070ad135d7bcc8bff9377b04f073f28e624fec5f5a4486915517868` | 3433 |
| `src/workflow/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | 0 |
| `src/workflow/service.py` | `a3eec0198380f8bd5a47de5558557028ab6edbf9c297fb608c0fa398794fd64f` | 35327 |
| `src/workflow/state_machine.py` | `d100ddf560ef8b99ddcef404221d41b9e69028cc1d7529dbd91ddf425744533e` | 2670 |
