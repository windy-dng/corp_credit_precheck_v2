"""轨道 A 对照与消融评测脚本：在同一批既有跨公司独立出题集上对比不同架构配置。

对比维度（默认运行 4 组，可用 --configs 精简）：
1. deterministic   : 零 LLM 离线纯规则/抽取基线
2. llm_no_tools    : 消融变体——关闭确定性 Decimal 工具层（仅预检索切片 + 受控 LLM + 后置硬核验）
3. llm_no_verifier : 消融变体——关闭后置硬核验（统计被硬核验拦住的幻觉/越界/单位错误数量）
4. llm_controlled  : 完整四层架构（前置门控 + 确定性 Decimal 工具 + 脱敏受控 LLM + 五道后置硬核验）

重要口径声明：
- 默认题集 data/eval/qa_real_holdout7_lightwindy.json（4 家新公司 40 题）在第 8 轮已看过错例，
  本脚本结果仅用于「架构对比与机制消融」，不替代 Week 4 全新未见公司的冻结盲测分。

用法：
  $env:RAG_EMBED="tfidf"; .\\.venv\\Scripts\\python.exe scripts\\eval_track_a.py --limit 8
  $env:RAG_EMBED="tfidf"; .\\.venv\\Scripts\\python.exe scripts\\eval_track_a.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.db.database import Database  # noqa: E402
from src.eval_runner import AS_OF, SCORING_VERSION, _load_gold, _prf, answer_matches  # noqa: E402
from src.workflow.service import PrecheckService  # noqa: E402

CONFIGS = {
    "deterministic": ("离线纯规则基线（无 LLM）", {"strategy": "deterministic", "enable_tools": False, "enable_verifier": False}),
    "llm_no_tools": ("消融：受控 LLM（关闭 Decimal 工具）", {"strategy": "llm_controlled", "enable_tools": False, "enable_verifier": True}),
    "llm_no_verifier": ("消融：受控 LLM（关闭后置硬核验）", {"strategy": "llm_controlled", "enable_tools": True, "enable_verifier": False}),
    "llm_controlled": ("完整四层架构（门控+工具+脱敏LLM+硬核验）", {"strategy": "llm_controlled", "enable_tools": True, "enable_verifier": True}),
}


def run_config(gold: list[dict], cfg_key: str, mode: str = "hybrid") -> dict:
    label, params = CONFIGS[cfg_key]
    with tempfile.TemporaryDirectory(prefix=f"tracka_{cfg_key}_") as t:
        svc = PrecheckService(Database(Path(t) / "eval.db"), Path(t) / "up", as_of=AS_OF)
        try:
            app_ids = {}
            for it in gold:
                if it["sample"] not in app_ids:
                    if it["sample"].startswith("real:"):
                        app_ids[it["sample"]] = svc.create_from_real(it["sample"][5:], "user:eval_bot")["id"]
                    else:
                        app_ids[it["sample"]] = svc.create_from_sample(it["sample"], "user:eval_bot")["id"]

            tp = fp = fn = ans_ok = ans_ok_v1 = cit1 = n_ans = verifier_blocked = 0
            bad_json = 0
            lats, rows = [], []
            for idx_i, it in enumerate(gold, 1):
                t0 = time.perf_counter()
                a = svc.ask(app_ids[it["sample"]], it["q"], "user:eval_bot", mode=mode, **params)
                ms = round((time.perf_counter() - t0) * 1000, 1)
                lats.append(ms)
                should_refuse = not it["answerable"]
                if a["refused"] and should_refuse:
                    tp += 1
                elif a["refused"] and not should_refuse:
                    fp += 1
                elif not a["refused"] and should_refuse:
                    fn += 1
                route = a["route"]
                if route in {
                    "llm_unverified_quote", "llm_number_mismatch", "llm_unit_mismatch",
                    "llm_invalid_chunk", "llm_policy_blocked", "llm_missing_citation",
                }:
                    verifier_blocked += 1
                elif route == "llm_bad_json":
                    bad_json += 1

                row = {
                    "id": it["id"], "q": it["q"], "answerable": it["answerable"],
                    "refused": a["refused"], "route": a["route"], "answer": a["answer"][:140], "ms": ms,
                }
                if it["answerable"]:
                    n_ans += 1
                    alts = it.get("expect_answer_any") or [it["expect_answer"]]
                    ok = (not a["refused"]) and answer_matches(a["answer"], alts)
                    ok_v1 = (not a["refused"]) and answer_matches(a["answer"], alts, "v1")
                    ep = it.get("expect_page", [])
                    pages = ep if isinstance(ep, list) else [ep]
                    files = it.get("expect_file") or []
                    files = files if isinstance(files, list) else [files]
                    c1 = bool(a["citations"]) and any(f in a["citations"][0]["filename"] for f in files) and a["citations"][0]["page"] in pages
                    ans_ok += ok
                    ans_ok_v1 += ok_v1
                    cit1 += c1
                    row.update({"ok": ok, "ok_v1": ok_v1, "cit1": c1})
                else:
                    row["ok"] = a["refused"]
                rows.append(row)
                print(f"  [{cfg_key}] {idx_i}/{len(gold)} {it['id']} route={a['route']} ok={row['ok']} ({ms}ms)", flush=True)

            # 统计本配置所有 llm_call 审计的 token 与核验拦截情况
            llm_rows = svc.db.query("SELECT detail_json FROM audit_log WHERE action='llm_call'")
            details = [json.loads(r["detail_json"]) for r in llm_rows]
            total_tokens = sum(int(d.get("total_tokens") or 0) for d in details)
            unverified_calls = sum(1 for d in details if d.get("verified") is False)
            served_models = sorted({str(d.get("served_model")) for d in details if d.get("served_model")})
        finally:
            svc.db.conn.close()

    lats.sort()
    prf = _prf(tp, fp, fn)
    return {
        "config": cfg_key,
        "label": label,
        "n": len(gold),
        "n_answerable": n_ans,
        "n_should_refuse": len(gold) - n_ans,
        "answer_ok": ans_ok,
        "answer_ok_v1": ans_ok_v1,
        "answer_accuracy": round(ans_ok / max(n_ans, 1), 4),
        "refuse_tp": tp,
        "refuse_fp": fp,
        "refuse_fn": fn,
        "refusal": prf,
        "citation_hit@1": round(cit1 / max(n_ans, 1), 4),
        "verifier_blocked": verifier_blocked,
        "bad_json": bad_json,
        "unverified_calls": unverified_calls,
        "llm_calls": len(details),
        "total_tokens": total_tokens,
        "served_models": served_models,
        "latency_p50_ms": lats[len(lats) // 2] if lats else 0,
        "rows": rows,
    }


def to_markdown(qa_file: Path, sha: str, mode: str, results: list[dict]) -> str:
    s = config.llm_settings()
    served_all = sorted({m for r in results for m in r.get("served_models", [])})
    served_str = f"，上游实际响应：`{','.join(served_all)}`" if served_all else ""
    lines = [
        "# 轨道 A：架构对比与消融实验报告",
        "",
        f"- 生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"- 题集：`{qa_file.name}`（sha256 `{sha[:16]}…`，本次实跑 {results[0]['n']} 题：可答 {results[0]['n_answerable']} / 应拒 {results[0]['n_should_refuse']}）",
        f"- 检索模式：`{mode}`（`RAG_EMBED={config.RAG_EMBED}`）；模型请求：`{s['model']}`{served_str}（`{s['prompt_version']}`）；打分口径：`{SCORING_VERSION}`",
        "- **口径说明**：本集为历史跨公司参考集（用于架构对比与组件消融），**不替代** Week 4 全新未见公司冻结盲测分。",
        "",
        "| 配置 | 可答题答对 | 拒答精确率 P | 拒答召回率 R | 引用@1 | 核验拦截/未通过 | LLM调用 / Token | P50 耗时 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        tp, fp, fn = r["refuse_tp"], r["refuse_fp"], r["refuse_fn"]
        acc = f"{r['answer_ok']}/{r['n_answerable']} ({r['answer_accuracy']*100:.1f}%)"
        p_s = f"{tp}/{tp+fp} ({r['refusal']['precision']:.3f})" if (tp + fp) else "n/a"
        r_s = f"{tp}/{tp+fn} ({r['refusal']['recall']:.3f})" if (tp + fn) else "n/a"
        lines.append(
            f"| {r['label']} | {acc} | {p_s} | {r_s} | {r['citation_hit@1']:.3f} | "
            f"{r['verifier_blocked']} / {r['unverified_calls']} | {r['llm_calls']} / {r['total_tokens']} | {r['latency_p50_ms']:.0f}ms |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="轨道 A 架构对比与消融实验")
    ap.add_argument("--qa", default=str(config.EVAL_DIR / "qa_real_holdout7_lightwindy.json"))
    ap.add_argument("--mode", default="hybrid", choices=["hybrid", "bm25", "vector"])
    ap.add_argument("--configs", default="deterministic,llm_no_tools,llm_no_verifier,llm_controlled")
    ap.add_argument("--limit", type=int, default=0, help="仅跑前 N 题做快速抽样（0=全量）")
    ap.add_argument("--out", default=str(config.ARTIFACTS_DIR / "TRACK_A_COMPARISON.md"))
    args = ap.parse_args()

    qa_path = Path(args.qa)
    sha = hashlib.sha256(qa_path.read_bytes()).hexdigest()
    side = qa_path.with_suffix(".sha256")
    if side.exists():
        expect = side.read_text(encoding="utf-8").split()[0].lower()
        if sha != expect:
            print(f"[sha256] 校验失败：期望 {expect} 实际 {sha}")
            return 2

    chosen = [x.strip() for x in args.configs.split(",") if x.strip()]
    for k in chosen:
        if k not in CONFIGS:
            print(f"未知配置：{k}，可选：{list(CONFIGS)}")
            return 2
    if any(k != "deterministic" for k in chosen) and not config.llm_settings()["configured"]:
        print("检测到包含 LLM 配置但未在 .env 配置 LLM_MODE=openai_compat 与 LLM_API_KEY。")
        return 2

    gold = _load_gold(qa_path)
    if args.limit > 0:
        gold = gold[:args.limit]

    results = [run_config(gold, k, mode=args.mode) for k in chosen]
    md = to_markdown(qa_path, sha, args.mode, results)
    out_md = Path(args.out)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md, encoding="utf-8")
    out_json = out_md.with_suffix(".json")
    out_json.write_text(json.dumps({"file": qa_path.name, "sha256": sha, "results": results}, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print("\n" + md)
    print(f"已写入 {out_md} 与 {out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
