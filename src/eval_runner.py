"""冻结金标评测：① 样例级端到端（PDF 链路）② 规则/要件变异测试 ③ 材料问答（门控+溯源，三种检索模式消融）④ PDF/TXT 解析一致性。

运行：python -m src.eval_runner  → artifacts/eval_report.json + artifacts/eval_report.md
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import tempfile
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

from src import config
from src.db.database import Database
from src.materials.checklist import run_checklist
from src.materials.parser import extract, pages_from_text, parse_file
from src.rules.engine import run_rules
from src.workflow.service import PrecheckService


AS_OF = date(2026, 11, 3)  # 冻结预审基准日


def _prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4), "tp": tp, "fp": fp, "fn": fn}


def _issues(chk):
    return sorted(f"{c.item_id}:{c.status}" for c in chk if c.status in ("missing", "invalid"))


def _hits(results, cats=("FIN", "CON", "RISK")):
    return sorted(f"{r.rule_id}@{r.scope}" for r in results if r.status == "hit" and r.category in cats)


# ------------------------------------------------------------------ ① 样例级
def eval_samples(svc: PrecheckService) -> dict:
    gold = json.loads((config.EVAL_DIR / "gold_samples.json").read_text(encoding="utf-8"))
    rows, tp, fp, fn, ctp, cfp, cfn, out_ok = [], 0, 0, 0, 0, 0, 0, 0
    for key, g in gold.items():
        if key.startswith("_"):
            continue
        base = key.split("+")[0]
        app = svc.create_from_sample(base, "user:eval_bot")
        if key.endswith("+supplement"):
            svc.run_precheck(app["id"], "user:eval_bot")
            svc.add_sample_supplement(app["id"], base, "user:eval_bot")
        pc = svc.run_precheck(app["id"], "user:eval_bot")
        pred_hits = sorted(f"{r['rule_id']}@{r['scope']}" for r in pc["rules"] if r["status"] == "hit")
        pred_chk = sorted(f"{c['item_id']}:{c['status']}" for c in pc["checklist"] if c["status"] in ("missing", "invalid"))
        gh, gc = set(g["rule_hits"]), set(g["checklist_issues"])
        tp += len(gh & set(pred_hits)); fp += len(set(pred_hits) - gh); fn += len(gh - set(pred_hits))
        ctp += len(gc & set(pred_chk)); cfp += len(set(pred_chk) - gc); cfn += len(gc - set(pred_chk))
        out_ok += pc["outcome"] == g["outcome"]
        rows.append({"sample": key, "outcome": pc["outcome"], "gold_outcome": g["outcome"], "pred_hits": pred_hits,
                     "gold_hits": sorted(gh), "pred_checklist": pred_chk, "gold_checklist": sorted(gc),
                     "rules_evaluated": len(pc["rules"])})
    n = len(rows)
    return {"n_samples": n, "outcome_accuracy": round(out_ok / n, 4), "rule_hits": _prf(tp, fp, fn),
            "checklist": _prf(ctp, cfp, cfn), "rows": rows}


# ------------------------------------------------------------------ ② 变异测试
def _base_docs():
    base = config.SAMPLES_DIR / "A_huaheng" / "txt"
    return {p.stem: p.read_text(encoding="utf-8") for p in sorted(base.glob("*.txt"))}


def eval_mutations() -> dict:
    spec = json.loads((config.EVAL_DIR / "rule_mutations.json").read_text(encoding="utf-8"))
    man = json.loads((config.SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))["A_huaheng"]
    base_texts = _base_docs()
    stats = {"rule": defaultdict(int), "checklist": defaultdict(int)}
    per_rule = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    failures, exact = [], {"rule": [0, 0], "checklist": [0, 0]}
    for case in spec["cases"]:
        texts = dict(base_texts)
        for stem in case.get("drop", []):
            texts.pop(stem)
        for stem, a, b in case.get("edits", []):
            assert a in texts[stem], f"{case['id']}: 变异锚点不存在 {a!r}"
            texts[stem] = texts[stem].replace(a, b, 1)
        docs = [(i, extract(stem + ".txt", pages_from_text(t))) for i, (stem, t) in enumerate(sorted(texts.items()))]
        app = dict(man, **case.get("app_patch", {}))
        kind = case["kind"]
        if kind == "rule":
            pred = set(_hits(run_rules(app, docs), ("FIN", "CON")))
        else:
            pred = set(_issues(run_checklist(app, docs, as_of=AS_OF)))
        gold = set(case["expect"])
        s = stats[kind]
        s["tp"] += len(pred & gold); s["fp"] += len(pred - gold); s["fn"] += len(gold - pred)
        exact[kind][0] += pred == gold; exact[kind][1] += 1
        for x in pred | gold:
            rid = x.split("@")[0].split(":")[0]
            per_rule[rid]["tp" if x in pred and x in gold else "fp" if x in pred else "fn"] += 1
        if pred != gold:
            failures.append({"id": case["id"], "expect": sorted(gold), "pred": sorted(pred)})
    n_ctrl = sum(1 for c in spec["cases"] if not c["expect"])
    return {
        "n_cases": len(spec["cases"]), "n_control_cases": n_ctrl,
        "rules": {**_prf(stats["rule"]["tp"], stats["rule"]["fp"], stats["rule"]["fn"]),
                  "exact_match": f"{exact['rule'][0]}/{exact['rule'][1]}"},
        "checklist": {**_prf(stats["checklist"]["tp"], stats["checklist"]["fp"], stats["checklist"]["fn"]),
                      "exact_match": f"{exact['checklist'][0]}/{exact['checklist'][1]}"},
        "per_rule": {k: _prf(**v) for k, v in sorted(per_rule.items())},
        "failures": failures,
    }


# ------------------------------------------------------------------ ⑤ 真实公开年报：未篡改误报 + 篡改检出
REAL_APP = {"company_name": "", "credit_code": "", "amount_wan": "100000.00", "apply_date": "2025-10-15",
            "term_months": 12, "guarantee_type": "信用"}


def _real_metas() -> dict:
    out = {}
    if config.REAL_DIR.exists():
        for d in sorted(config.REAL_DIR.iterdir()):
            if (d / "meta.json").exists():
                out[d.name] = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    return out


# 勾稽评测只跑 dev / validation（已用于简历数字的 6 家）。
# holdout_pool 只入库，不跑规则、不读节选正文，避免提前变成开发集。
EVAL_REAL_ROLES = {"dev", "validation"}


def _eval_real_metas(roles: set[str] | None = EVAL_REAL_ROLES, slugs: set[str] | None = None) -> dict:
    """默认只返回 dev/validation 的原 6 家（简历口径）；roles=None 返回全部入库公司；slugs 再按目录名过滤。"""
    return {s: m for s, m in _real_metas().items()
            if (roles is None or m.get("role") in roles) and (slugs is None or s in slugs)}


def eval_real_untampered(roles: set[str] | None = EVAL_REAL_ROLES, slugs: set[str] | None = None) -> dict:
    """真实年报原样跑 FIN 规则：任何 FIN 命中都是误报（年报经审计、已公开，勾稽应当成立）。走 PDF 链路。
    默认参数 = 原 6 家（简历口径，不变）；roles=None 可扩到全部入库公司。"""
    rows, fin_eval, fin_hit, skipped = [], 0, 0, 0
    parity_total = parity_same = 0
    for slug, m in _eval_real_metas(roles, slugs).items():
        doc = parse_file(config.REAL_DIR / slug / m["excerpt_pdf"])
        res = run_rules(dict(REAL_APP, company_name=m["name"]), [(1, doc)])
        fin = [r for r in res if r.category == "FIN"]
        ev = [r for r in fin if r.status in ("hit", "pass")]
        hits = [r for r in fin if r.status == "hit"]
        n_checks = sum(len(r.calc.get("checks", [])) or 1 for r in ev)
        fin_eval += len(ev); fin_hit += len(hits); skipped += sum(r.status == "skipped" for r in fin)
        risk = [f"{r.rule_id}:{r.message}" for r in res if r.category == "RISK" and r.status == "hit"]
        txt = parse_file(config.REAL_DIR / slug / m["excerpt_txt"])
        fa = {f"{c}.{k}": str(v.value) for c in ("cur", "prev") for k, v in doc.statement.get(c, {}).items()}
        fb = {f"{c}.{k}": str(v.value) for c in ("cur", "prev") for k, v in txt.statement.get(c, {}).items()}
        keys = set(fa) | set(fb)
        parity_total += len(keys); parity_same += sum(fa.get(k) == fb.get(k) for k in keys)
        rows.append({"company": slug, "name": m["name"], "role": m["role"], "unit": doc.unit, "rows_parsed": len(doc.rows),
                     "fin_evaluated": len(ev), "fin_hits": [f"{r.rule_id}:{r.message}" for r in hits],
                     "fin_skipped": [f"{r.rule_id}:{r.message}" for r in fin if r.status == "skipped"],
                     "identity_checks": n_checks, "risk_hits": risk, "fields": len(fa)})
    return {"companies": len(rows), "fin_rule_results_evaluated": fin_eval, "fin_false_positives": fin_hit,
            "fin_skipped": skipped, "pdf_txt_parity": f"{parity_same}/{parity_total}", "rows": rows}


def eval_real_mutations() -> dict:
    spec = json.loads((config.EVAL_DIR / "real_mutations.json").read_text(encoding="utf-8"))
    metas = _eval_real_metas()
    base = {slug: (config.REAL_DIR / slug / m["excerpt_txt"]).read_text(encoding="utf-8") for slug, m in metas.items()}
    det = det_nb = n_nb = exact = ctrl_ok = n_t = n_c = 0
    failures, per_rule = [], defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    for case in spec["cases"]:
        text = base[case["company"]]
        a, b = case["edit"]
        assert a in text, f"{case['id']}: 锚点不存在"
        doc = extract(metas[case["company"]]["excerpt_txt"], pages_from_text(text.replace(a, b, 1)))
        pred = set(_hits(run_rules(dict(REAL_APP, company_name=metas[case["company"]]["name"]), [(1, doc)]), ("FIN",)))
        gold = set(case["expect"])
        for x in pred | gold:
            per_rule[x.split("@")[0]]["tp" if x in pred and x in gold else "fp" if x in pred else "fn"] += 1
        if case["kind"] == "tamper":
            n_t += 1
            hit_any = bool(pred)
            det += hit_any
            if not case.get("blind_spot"):
                n_nb += 1
                det_nb += gold <= pred
            exact += pred == gold
            if pred != gold:
                failures.append({"id": case["id"], "expect": sorted(gold), "pred": sorted(pred), "why": case["why"]})
        else:
            n_c += 1
            ctrl_ok += not pred
            if pred:
                failures.append({"id": case["id"], "expect": [], "pred": sorted(pred), "why": case["why"]})
    return {"n_tamper": n_t, "n_control": n_c,
            "detected_any_fin": f"{det}/{n_t}", "detection_rate": round(det / n_t, 4) if n_t else None,
            "derivable_detected_all_expected": f"{det_nb}/{n_nb}",
            "exact_match": f"{exact}/{n_t}", "controls_clean": f"{ctrl_ok}/{n_c}",
            "per_rule": {k: _prf(**v) for k, v in sorted(per_rule.items())}, "failures": failures}


# ------------------------------------------------------------------ ③ 问答
# 打分规则版本（写进结果文件）：
#   v1 = 原样子串匹配（holdout4–8 官方分均为 v1，不回头重算）
#   v2 = 匹配前对「答案」和「期望答案」做同样的归一化：去掉全部空白（含全角空格 U+3000）、
#        全角→半角（NFKC）、「亿元→亿」「万元→万」「千元→千」。只用于第 9 轮起的测试。
SCORING_VERSION = "v2"
_UNIT_NORMALIZE = (("亿元", "亿"), ("万元", "万"), ("千元", "千"))


def normalize_for_match(s: str) -> str:
    t = unicodedata.normalize("NFKC", s or "")
    t = re.sub(r"\s+", "", t)
    for a, b in _UNIT_NORMALIZE:
        t = t.replace(a, b)
    return t


def answer_matches(answer: str, alts, version: str = SCORING_VERSION) -> bool:
    """任一期望组的全部字符串都出现在答案里即算对；v2 先归一化两侧。"""
    if version == "v1":
        return any(all(x in answer for x in alt) for alt in alts)
    na = normalize_for_match(answer)
    return any(all(normalize_for_match(x) in na for x in alt) for alt in alts)


def _load_gold(path: Path) -> list[dict]:
    d = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(d, dict):
        d = d.get("items") or d.get("questions") or []
    return d


def eval_qa(svc: PrecheckService, modes=("hybrid", "bm25", "vector"), gold_file: str = "qa_gold.json",
            gold_path: Path | None = None, strategy: str = "deterministic") -> dict:
    gold = _load_gold(gold_path or (config.EVAL_DIR / gold_file))
    app_ids = {}
    for it in gold:
        if it["sample"] not in app_ids:
            if it["sample"].startswith("real:"):
                app_ids[it["sample"]] = svc.create_from_real(it["sample"][5:], "user:eval_bot")["id"]
            else:
                app_ids[it["sample"]] = svc.create_from_sample(it["sample"], "user:eval_bot")["id"]
    out = {}
    for mode in modes:
        refuse_tp = refuse_fp = refuse_fn = 0
        ans_ok = ans_ok_v1 = cit1 = cit3 = n_ans = ret1 = ret3 = 0
        rows, lat = [], []
        for it in gold:
            t0 = time.perf_counter()
            a = svc.ask(app_ids[it["sample"]], it["q"], "user:eval_bot", mode=mode, strategy=strategy)
            lat.append((time.perf_counter() - t0) * 1000)
            should_refuse = not it["answerable"]
            if a["refused"] and should_refuse:
                refuse_tp += 1
            elif a["refused"] and not should_refuse:
                refuse_fp += 1
            elif not a["refused"] and should_refuse:
                refuse_fn += 1
            row = {"id": it["id"], "q": it["q"], "cat": it.get("cat", ""), "refused": a["refused"], "route": a["route"],
                   "answer": a["answer"][:120], "reason": a["reason"]}
            if it["answerable"]:
                n_ans += 1
                alts = it.get("expect_answer_any") or [it["expect_answer"]]
                ok = (not a["refused"]) and answer_matches(a["answer"], alts)
                ok_v1 = (not a["refused"]) and answer_matches(a["answer"], alts, "v1")
                ans_ok_v1 += ok_v1
                ep = it.get("expect_page", [])
                pages = ep if isinstance(ep, list) else [ep]
                files = it.get("expect_file") or []
                files = files if isinstance(files, list) else [files]
                def match(c):
                    return any(f in c["filename"] for f in files) and c["page"] in pages
                c1 = bool(a["citations"]) and match(a["citations"][0])
                c3 = any(match(c) for c in a["citations"][:3])
                idx, _ = svc._index(app_ids[it["sample"]])
                raw = [idx.chunks[i] for i, *_ in idx.search(it["q"], k=3, mode=mode)]
                r1 = bool(raw) and match({"filename": raw[0].filename, "page": raw[0].page})
                r3 = any(match({"filename": c.filename, "page": c.page}) for c in raw)
                ret1 += r1; ret3 += r3
                ans_ok += ok; cit1 += c1; cit3 += c3
                row.update({"answer_ok": ok, "answer_ok_v1": ok_v1, "cite@1": c1, "cite@3": c3,
                            "top_cite": f"{a['citations'][0]['filename']}#p{a['citations'][0]['page']}" if a["citations"] else None})
            else:
                row["refuse_ok"] = a["refused"]
            rows.append(row)
        n_ref = sum(1 for it in gold if not it["answerable"])
        lat.sort()
        out[mode] = {
            "n": len(gold), "n_answerable": n_ans, "n_should_refuse": n_ref,
            "scoring_version": SCORING_VERSION, "answer_ok_v1": ans_ok_v1,
            "answer_ok": ans_ok, "refuse_tp": refuse_tp, "refuse_fp": refuse_fp, "refuse_fn": refuse_fn,
            "answer_accuracy": round(ans_ok / max(n_ans, 1), 4), "citation_hit@1": round(cit1 / max(n_ans, 1), 4),
            "citation_hit@3": round(cit3 / max(n_ans, 1), 4),
            "retrieval_hit@1": round(ret1 / max(n_ans, 1), 4), "retrieval_hit@3": round(ret3 / max(n_ans, 1), 4),
            "refusal": {**_prf(refuse_tp, refuse_fp, refuse_fn),
                        "note": "以「应拒答」为正类：precision=拒答中正确拒答比例，recall=应拒答被拒比例；fp=误拒可答题"},
            "latency_ms_p50": round(lat[len(lat) // 2], 2), "latency_ms_p95": round(lat[int(len(lat) * 0.95) - 1], 2),
            "rows": rows,
        }
    return out


# ------------------------------------------------------------------ ④ PDF/TXT 解析一致性
def eval_parse_parity() -> dict:
    total = same = 0
    diffs = []
    for co in sorted(p for p in config.SAMPLES_DIR.iterdir() if p.is_dir()):
        for sub in [co, co / "supplement"]:
            if not (sub / "pdf").exists():
                continue
            for pdf in sorted((sub / "pdf").glob("*.pdf")):
                a, b = parse_file(pdf), parse_file(sub / "txt" / (pdf.stem + ".txt"))
                fa = {k: str(v.value) for k, v in a.fields.items()}
                fb = {k: str(v.value) for k, v in b.fields.items()}
                for col in ("cur", "prev"):
                    fa.update({f"{col}.{k}": str(v.value) for k, v in a.statement.get(col, {}).items()})
                    fb.update({f"{col}.{k}": str(v.value) for k, v in b.statement.get(col, {}).items()})
                fa["doc_type"], fb["doc_type"] = a.doc_type, b.doc_type
                for k in set(fa) | set(fb):
                    total += 1
                    if fa.get(k) == fb.get(k):
                        same += 1
                    else:
                        diffs.append({"file": f"{co.name}/{pdf.name}", "field": k, "pdf": fa.get(k), "txt": fb.get(k)})
    return {"fields_compared": total, "parity": round(same / total, 4) if total else None, "diffs": diffs[:20]}


REAL_QA_SETS = [("qa_real_holdout2", "qa_real_holdout2.json"), ("qa_real_holdout", "qa_real_holdout.json"),
                ("qa_real_dev", "qa_real_dev.json"), ("qa_real_dev2", "qa_real_dev2.json"),
                ("qa_real_dev3", "qa_real_dev3.json"), ("qa_real_dev4", "qa_real_dev4.json"),
                ("qa_real_holdout4_lightwindy", "qa_real_holdout4_lightwindy.json"),
                ("qa_real_dev5", "qa_real_dev5.json"),
                ("qa_real_holdout5_lightwindy", "qa_real_holdout5_lightwindy.json"),
                ("qa_real_dev6", "qa_real_dev6.json"),
                ("qa_real_holdout7_lightwindy", "qa_real_holdout7_lightwindy.json")]
# 注意：qa_real_holdout4_lightwindy 第 4 轮测过一次后做了失败分析，已烧毁，第 5 轮当开发集用，只作「已看过」回归。
# qa_real_holdout5_lightwindy 第 5 轮后官方测过一次（23/28、P 10/11、R 10/12），之后做了失败分析并用于第 6 轮调参，已烧毁，只作「已看过」回归。
# qa_real_holdout7_lightwindy 第 7 轮后官方只测一次（26/28、P 9/10、R 9/12），之后做了失败分析并用于第 8 轮调参，已烧毁，只作「已看过」回归。官方数字不得用本轮已看过分数替换。
# qa_real_holdout6* 不进全量报告、不进任何 glob；本流程从未打开或重跑。
REAL_QA_NOTES = {
    "qa_real_holdout2": "留出集 2：第 2/3 轮的干净主指标；第 3 轮后其逐题错例被用于归纳第 4 轮错误类，自第 4 轮起算「已看过」，仅作回归。",
    "qa_real_holdout": "留出集 1：调优前冻结；但第 1 轮后评测脚本打印过其逐题错例，之后不能再算「未见」，仅作参考。",
    "qa_real_dev": "开发集 1（调优用）", "qa_real_dev2": "开发集 2（第 2/3 轮调优用）",
    "qa_real_dev3": "开发集 3（第 4/5 轮调优用，口语化）",
    "qa_real_dev4": "开发集 4（第 5 轮调优用，自写，会被拟合）",
    "qa_real_dev5": "开发集 5（第 6 轮调参前写好并提交，换说法覆盖 holdout5 错误类 + 减法/三项勾稽；会被拟合）",
    "qa_real_holdout5_lightwindy": "原独立留出集 5：第 5 轮后唯一一次官方测分 23/28、P 10/11、R 10/12；之后已打开逐题错例做失败分析并用于第 6 轮调参，已烧毁，**已看过，不代表泛化**。",
    "qa_real_holdout4_lightwindy": "原独立留出集 4：第 4 轮唯一一次官方测分 11/28、P 6/12、R 6/12；之后已打开逐题错例做失败分析并用于第 5 轮调参，已烧毁，**已看过，不代表泛化**。",
    "qa_real_dev6": "开发集 6（第 8 轮调参前写好并提交，换说法覆盖 holdout7 错误类；他司名不出现在任何 meta.json，并含本申请简称/代码负例；会被拟合）",
    "qa_real_holdout7_lightwindy": "原独立留出集 7：第 7 轮后唯一一次官方测分 26/28、P 9/10、R 9/12（拒答召回未达标）；之后已打开逐题错例做失败分析并用于第 8 轮调参，已烧毁，**已看过，不代表泛化**。官方数字不得用本轮已看过分数替换。",
}


def _nd(rate, n):
    return f"{round(rate * n)}/{n}"


def run_all(write: bool = True) -> dict:
    with tempfile.TemporaryDirectory() as t:
        svc = PrecheckService(Database(Path(t) / "eval.db"), Path(t) / "up", as_of=AS_OF)
        t0 = time.time()
        rep = {
            "samples_e2e_pdf": eval_samples(svc),
            "mutations": eval_mutations(),
            "qa": eval_qa(svc),
            "qa_holdout": eval_qa(svc, gold_file="qa_holdout.json"),
            "parse_parity": eval_parse_parity(),
            "real_untampered": eval_real_untampered(),
            "real_mutations": eval_real_mutations(),
        }
        for key, f in REAL_QA_SETS:
            rep[key] = eval_qa(svc, gold_file=f)
            rep[key]["_meta"] = {"file": f, "sha256": hashlib.sha256((config.EVAL_DIR / f).read_bytes()).hexdigest()}
        rep["elapsed_s"] = round(time.time() - t0, 2)
    if write:
        config.ARTIFACTS_DIR.mkdir(exist_ok=True)
        (config.ARTIFACTS_DIR / "eval_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        (config.ARTIFACTS_DIR / "eval_report.md").write_text(to_markdown(rep), encoding="utf-8")
    return rep


def to_markdown(rep: dict) -> str:
    s, m, qa, pp = rep["samples_e2e_pdf"], rep["mutations"], rep["qa"], rep["parse_parity"]
    L = ["# 评测报告（冻结金标，自动生成）", "",
         "> 数据均为脱敏模拟 sample；结论只对本金标成立，不外推到真实银行材料。", "",
         "## ① 样例级端到端（PDF 解析链路）", "",
         f"- 样例 {s['n_samples']} 组（含 1 组补件后再预审），预审结论准确率 **{s['outcome_accuracy']:.0%}**",
         f"- 规则命中 P/R/F1 = {s['rule_hits']['precision']} / {s['rule_hits']['recall']} / {s['rule_hits']['f1']}（tp={s['rule_hits']['tp']} fp={s['rule_hits']['fp']} fn={s['rule_hits']['fn']}）",
         f"- 缺件/无效要件 P/R = {s['checklist']['precision']} / {s['checklist']['recall']}", "",
         "| 样例 | 结论 | 命中规则 | 要件问题 |", "|---|---|---|---|"]
    for r in s["rows"]:
        L.append(f"| {r['sample']} | {r['outcome']} | {', '.join(r['pred_hits']) or '—'} | {', '.join(r['pred_checklist']) or '—'} |")
    L += ["", "## ② 规则/要件变异测试", "",
          f"- 用例 {m['n_cases']} 个（其中对照组 {m['n_control_cases']} 个，期望零命中，用于测误报）",
          f"- 勾稽/一致性规则：P={m['rules']['precision']} R={m['rules']['recall']} F1={m['rules']['f1']}，逐用例完全一致 {m['rules']['exact_match']}",
          f"- 要件清单：P={m['checklist']['precision']} R={m['checklist']['recall']}，逐用例完全一致 {m['checklist']['exact_match']}", "",
          "| rule | P | R | tp | fp | fn |", "|---|---|---|---|---|---|"]
    for k, v in m["per_rule"].items():
        L.append(f"| {k} | {v['precision']} | {v['recall']} | {v['tp']} | {v['fp']} | {v['fn']} |")
    if m["failures"]:
        L += ["", "未通过用例：", ""] + [f"- `{f['id']}` 期望 {f['expect']} 实际 {f['pred']}" for f in m["failures"]]
    L += ["", "## ③ 材料问答（门控拒答 + 溯源）", "",
          "| 模式 | 答案准确 | 引用@1 | 引用@3 | 纯检索@1 | 纯检索@3 | 拒答P | 拒答R | 误拒 | 漏拒 | p50 ms |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for mode, v in qa.items():
        rf = v["refusal"]
        L.append(f"| {mode} | {v['answer_accuracy']:.1%} | {v['citation_hit@1']:.1%} | {v['citation_hit@3']:.1%} | {v['retrieval_hit@1']:.1%} | {v['retrieval_hit@3']:.1%} | {rf['precision']} | {rf['recall']} | {rf['fp']} | {rf['fn']} | {v['latency_ms_p50']} |")
    h = qa["hybrid"]
    L += ["", f"题量 {h['n']}（可答 {h['n_answerable']} / 应拒 {h['n_should_refuse']}）。hybrid 模式错题：", ""]
    for r in h["rows"]:
        if r.get("answer_ok") is False or r.get("cite@1") is False or r.get("refuse_ok") is False:
            L.append(f"- `{r['id']}` {r['q']} → refused={r['refused']} route={r['route']} top={r.get('top_cite')} ans={r['answer'][:50]!r}")
    L += ["", "### 留出集（调参后才编写，只跑不改）", "",
          "| 模式 | 答案准确 | 引用@1 | 引用@3 | 纯检索@1 | 拒答P | 拒答R | 误拒 | 漏拒 |", "|---|---|---|---|---|---|---|---|---|"]
    for mode, v in rep["qa_holdout"].items():
        rf = v["refusal"]
        L.append(f"| {mode} | {v['answer_accuracy']:.1%} | {v['citation_hit@1']:.1%} | {v['citation_hit@3']:.1%} | {v['retrieval_hit@1']:.1%} | {rf['precision']} | {rf['recall']} | {rf['fp']} | {rf['fn']} |")
    ho = rep["qa_holdout"]["hybrid"]
    L += ["", f"题量 {ho['n']}（可答 {ho['n_answerable']} / 应拒 {ho['n_should_refuse']}）。hybrid 错题：", ""]
    for r in ho["rows"]:
        if r.get("answer_ok") is False or r.get("cite@1") is False or r.get("refuse_ok") is False:
            L.append(f"- `{r['id']}` {r['q']} → refused={r['refused']} route={r['route']} top={r.get('top_cite')} ans={r['answer'][:60]!r} {r['reason']}")
    L += ["", "## ④ PDF vs TXT 解析一致性", "",
          f"- 比对字段 {pp['fields_compared']} 个，一致率 **{pp['parity']:.2%}**", ""]
    for d in pp["diffs"]:
        L.append(f"- {d['file']} `{d['field']}` pdf={d['pdf']} txt={d['txt']}")
    ru, rm = rep.get("real_untampered"), rep.get("real_mutations")
    if ru:
        L += ["", "## ⑤ 真实公开年报（巨潮资讯网 2024 年报节选，见 data/real/SOURCES.md）", "",
              "> 公开年报不是贷款申请材料；这里只验证报表解析与勾稽规则在真实版式上的表现。", "",
              f"- 未篡改原文（PDF 链路）：{ru['companies']} 家公司，FIN 规则有效判定 {ru['fin_rule_results_evaluated']} 条，"
              f"**误报 {ru['fin_false_positives']}/{ru['fin_rule_results_evaluated']}**；跳过 {ru['fin_skipped']} 条（均为 FIN-007：只有一期年报，无法跨期衔接）",
              f"- 真实年报 PDF vs TXT 字段一致：{ru['pdf_txt_parity']}", "",
              "| 公司 | role | 单位 | 解析行 | FIN 判定 | 恒等式检查数 | FIN 误报 | RISK 提示（真实信号，非误报） |", "|---|---|---|---|---|---|---|---|"]
        for r in ru["rows"]:
            L.append(f"| {r['name']} | {r['role']} | {r['unit']} | {r['rows_parsed']} | {r['fin_evaluated']} | {r['identity_checks']} | {len(r['fin_hits'])} | {'；'.join(r['risk_hits']) or '—'} |")
    if rm:
        L += ["", "### 真实年报篡改检出（data/eval/real_mutations.json）", "",
              f"- 篡改用例 {rm['n_tamper']} 个：**至少一条 FIN 规则报警 {rm['detected_any_fin']}（{rm['detection_rate']:.1%}）**；"
              f"可由恒等式推导的用例中期望规则全部命中 {rm['derivable_detected_all_expected']}；与期望集合完全一致 {rm['exact_match']}",
              f"- 对照组 {rm['n_control']} 个：零命中 {rm['controls_clean']}", "",
              "| rule | P | R | tp | fp | fn |", "|---|---|---|---|---|---|"]
        for k, v in rm["per_rule"].items():
            L.append(f"| {k} | {v['precision']} | {v['recall']} | {v['tp']} | {v['fp']} | {v['fn']} |")
        if rm["failures"]:
            L += ["", "未检出 / 不一致用例：", ""] + [f"- `{f['id']}` 期望 {f['expect']} 实际 {f['pred']}（{f['why']}）" for f in rm["failures"]]
    if rep.get("qa_real_holdout2"):
        L += ["", "## ⑥ 真实年报材料问答（6 家公司 2024 年报节选；数字均为 分子/分母）", "",
              "> 题目全部来自 data/real 节选原文；金标人工逐条对照原文填写。第 1–3 轮在 dev/dev2 上调参；第 4 轮按 holdout2 归纳出的错误类做通用修复、只在 dev3 上调参，"
              "因此自第 4 轮起 holdout2 也算「已看过」。holdout4（独立同事编写）第 4 轮官方只测一次（11/28、P 6/12、R 6/12），之后做了失败分析并在第 5 轮当开发集，"
              "**已烧毁**。holdout5 第 5 轮后官方只测一次（23/28、P 10/11、R 10/12），之后做了失败分析并在第 6 轮当开发集，**同样已烧毁**；第 6 轮另写 dev5（调参前提交）。"
              "holdout6 第 6 轮后官方只测一次（25/28、拒答 11/12），本流程从未打开或重跑，不进本报告。"
              "holdout7 第 7 轮后官方只测一次（26/28、P 9/10、R 9/12，拒答召回未达标），之后做了失败分析并在第 8 轮当开发集，**已烧毁**；第 8 轮另写 dev6（调参前提交）。"
              "本流程若再跑 holdout7，分数只是已看过回归，不得替换官方 26/28、9/10、9/12。"
              "下一次正式分数只看再补一批未见过公司后新出的留出集，由他人用 `python -m src.eval_runner --qa <文件> --sha256 <hash>` 单独测一次。", ""]
        base = json.loads((config.EVAL_DIR / "qa_real_baselines.json").read_text(encoding="utf-8"))
        L += ["### 调优前基线 vs 最终（hybrid）", "",
              "| 题集 | 阶段 | 答案准确 | 拒答P | 拒答R |", "|---|---|---|---|---|"]
        for row in base["rows"]:
            L.append(f"| {row['set']} | {row['stage']} | {row['acc']} | {row['refusal_p']} | {row['refusal_r']} |")
        for key, _ in REAL_QA_SETS:
            q = rep.get(key)
            if not q:
                continue
            meta = q.pop("_meta", None) or {}
            L += ["", f"### {key}（{REAL_QA_NOTES[key]}）", "", f"`{meta.get('file')}` sha256 `{meta.get('sha256')}`", "",
                  "| 模式 | 答案准确 | 引用@1 | 拒答P | 拒答R | 正确拒答 tp | 误拒 fp | 漏拒 fn |", "|---|---|---|---|---|---|---|---|"]
            for mode, v in q.items():
                if mode.startswith("_"):
                    continue
                rf = v["refusal"]
                L.append(f"| {mode} | {_nd(v['answer_accuracy'], v['n_answerable'])} = {v['answer_accuracy']:.1%} | "
                         f"{_nd(v['citation_hit@1'], v['n_answerable'])} | {rf['tp']}/{rf['tp'] + rf['fp']} = {rf['precision']} | "
                         f"{rf['tp']}/{rf['tp'] + rf['fn']} = {rf['recall']} | {rf['tp']} | {rf['fp']} | {rf['fn']} |")
            if key == "qa_real_holdout2":
                h = q["hybrid"]
                L += ["", "hybrid 错题（已看过集，仅作回归记录）：", ""]
                for r in h["rows"]:
                    if r.get("answer_ok") is False or r.get("refuse_ok") is False:
                        L.append(f"- `{r['id']}` [{r['cat']}] {r['q']} → refused={r['refused']} route={r['route']} ans={r['answer'][:50]!r}")
    L.append(f"\n耗时 {rep['elapsed_s']}s")
    return "\n".join(L) + "\n"


def run_single(qa_path: str, expect_sha: str | None, mode: str = "hybrid", show_errors: bool = False,
               strategy: str = "deterministic") -> int:
    """单集一键评测：先校验 sha256（不一致直接退出，不加载题目），再跑 QA，输出 n/d。
    期望 hash 取 --sha256；未给时取同目录 <文件名去 .json>.sha256 旁注文件；都没有则拒绝运行。"""
    path = Path(qa_path)
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if expect_sha is None:
        side = path.with_suffix(".sha256")
        if side.exists():
            expect_sha = side.read_text(encoding="utf-8").split()[0]
    if not expect_sha:
        print(f"[sha256] 未提供期望值（--sha256 或 {path.with_suffix('.sha256').name}），拒绝运行"); return 2
    if actual != expect_sha.lower():
        print(f"[sha256] 不一致：期望 {expect_sha} 实际 {actual}，文件可能被改过，拒绝运行"); return 2
    print(f"[sha256] OK {actual}  {path.name}")
    with tempfile.TemporaryDirectory() as t:
        svc = PrecheckService(Database(Path(t) / "eval.db"), Path(t) / "up", as_of=AS_OF)
        r = eval_qa(svc, modes=(mode,), gold_path=path, strategy=strategy)[mode]
        svc.db.conn.close()
    tp, fp, fn = r["refuse_tp"], r["refuse_fp"], r["refuse_fn"]
    def frac(a, b):
        return f"{a}/{b} = {a / b:.4f}" if b else f"{a}/{b} = n/a"
    print(f"mode={mode}  strategy={strategy}  题数 {r['n']}（可答 {r['n_answerable']} / 应拒 {r['n_should_refuse']}）")
    print(f"answer accuracy   : {frac(r['answer_ok'], r['n_answerable'])}   (打分规则 {r['scoring_version']}；v1 原样子串 {r['answer_ok_v1']}/{r['n_answerable']})")
    print(f"refusal precision : {frac(tp, tp + fp)}   (拒答中正确拒答)")
    print(f"refusal recall    : {frac(tp, tp + fn)}   (应拒答被拒)")
    print(f"citation_hit@1    : {r['citation_hit@1']}")
    out = config.ARTIFACTS_DIR / f"qa_single_{path.stem}_{strategy}.json"
    config.ARTIFACTS_DIR.mkdir(exist_ok=True)
    out.write_text(json.dumps({"file": path.name, "sha256": actual, "mode": mode, "strategy": strategy, **r},
                              ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"逐题结果写入 {out}")
    if show_errors:
        for row in r["rows"]:
            if row.get("answer_ok") is False or row.get("refuse_ok") is False:
                print("  X", row["id"], row["q"], "->", row["route"], row["answer"][:60])
    return 0


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="评测：无参数=全量报告；--qa 文件 = 单集 QA 评测（校验 sha256）")
    ap.add_argument("--qa", help="QA 金标文件路径")
    ap.add_argument("--sha256", help="期望 sha256；缺省读同名 .sha256 旁注文件")
    ap.add_argument("--mode", default="hybrid", choices=["hybrid", "bm25", "vector"])
    ap.add_argument("--strategy", default="deterministic", choices=["deterministic", "llm_controlled", "auto"])
    ap.add_argument("--show-errors", action="store_true", help="打印错题（会让该集变成「已看过」）")
    a = ap.parse_args()
    if a.qa:
        raise SystemExit(run_single(a.qa, a.sha256, a.mode, a.show_errors, a.strategy))
    r = run_all()
    print(to_markdown(r))
