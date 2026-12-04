"""Evaluate the preregistered Week 4 reports against the frozen pipeline."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime
from html import escape
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.workflow.service import PrecheckService


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BLIND_DIR = ROOT / "data" / "real_blind_v2"
QA_PATH = ROOT / "data" / "eval" / "qa_blind_v2.json"
ARTIFACTS = ROOT / "artifacts"
FREEZE_TAG = "eval-freeze-v2"
ACTOR = "user:eval_bot"
CONFIGS = ("deterministic", "llm_controlled")
MANIFEST_ROW = re.compile(r"^\s*\|\s*`([^`]+)`\s*\|\s*`([0-9a-fA-F]{64})`\s*\|\s*\d+\s*\|\s*$")


def verify_freeze_manifest(manifest_path: Path, root: Path) -> tuple[bool, list[str]]:
    """Check the SHA-256 of each file listed in the manifest."""
    try:
        lines = manifest_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        return False, [f"{manifest_path}: {exc}"]

    root = root.resolve()
    checked, mismatches = [], []
    seen = set()
    for line in lines:
        match = MANIFEST_ROW.fullmatch(line)
        if not match:
            continue
        relative, expected = match.groups()
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or Path(relative).is_absolute():
            mismatches.append(f"{relative}: expected a relative path inside the repository")
            continue
        if path in seen:
            mismatches.append(f"{relative}: duplicate manifest entry")
            continue
        seen.add(path)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            mismatches.append(f"{relative}: {exc}")
            continue
        checked.append(relative)
        actual = hashlib.sha256(raw).hexdigest()
        if actual != expected.lower():
            lf = raw.replace(b"\r\n", b"\n")
            crlf = lf.replace(b"\n", b"\r\n")
            if expected.lower() not in {
                hashlib.sha256(lf).hexdigest(),
                hashlib.sha256(crlf).hexdigest(),
            }:
                mismatches.append(f"{relative}: expected SHA-256 {expected}, got {actual}")

    if len(checked) < 20:
        mismatches.append(f"Freeze manifest checked {len(checked)} files, expected at least 20")
    return (False, mismatches) if mismatches else (True, checked)


def verify_qa_sha256(qa_path: Path) -> str:
    """Require the preregistered checksum next to the QA JSON file."""
    sidecar = qa_path.with_suffix(".sha256")
    try:
        fields = sidecar.read_text(encoding="utf-8-sig").split(maxsplit=1)
        actual = hashlib.sha256(qa_path.read_bytes()).hexdigest()
    except (OSError, UnicodeError) as exc:
        print(f"QA checksum verification failed: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    if not fields or actual != fields[0].lower():
        print(f"QA SHA-256 mismatch for {qa_path.name} against {sidecar.name}", file=sys.stderr)
        raise SystemExit(2)
    return actual


def eval_blind_fin_rules(blind_dir: Path) -> dict:
    """Evaluate the PDF FIN rules and compare parsed statement values with TXT."""
    from src.eval_runner import REAL_APP
    from src.materials.parser import parse_file
    from src.rules.engine import run_rules

    rows = []
    for meta_path in sorted(blind_dir.glob("*/meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        pdf = parse_file(meta_path.parent / meta["excerpt_pdf"], doc_type="financial_statement")
        txt = parse_file(meta_path.parent / meta["excerpt_txt"], doc_type="financial_statement")
        parsed_fields = [
            {f"{col}.{key}": str(field.value)
             for col in ("cur", "prev") for key, field in doc.statement.get(col, {}).items()}
            for doc in (pdf, txt)
        ]
        pdf_fields, txt_fields = parsed_fields
        keys = pdf_fields.keys() | txt_fields.keys()
        differences = [
            {"field": key, "pdf": pdf_fields.get(key), "txt": txt_fields.get(key)}
            for key in sorted(keys) if pdf_fields.get(key) != txt_fields.get(key)
        ]
        rules = run_rules(dict(REAL_APP, company_name=meta["name"]), [(1, pdf)])
        fin = [rule for rule in rules if rule.category == "FIN"]
        evaluated = [rule for rule in fin if rule.status in ("hit", "pass")]
        rows.append({
            "company": meta_path.parent.name,
            "name": meta["name"],
            "role": meta["role"],
            "unit": pdf.unit,
            "rows_parsed": len(pdf.rows),
            "fin_evaluated": len(evaluated),
            "fin_hits": [f"{r.rule_id}: {r.message}" for r in fin if r.status == "hit"],
            "fin_skipped": [f"{r.rule_id}: {r.message}" for r in fin if r.status == "skipped"],
            "identity_checks": sum(len(r.calc.get("checks", [])) or 1 for r in evaluated),
            "fields": len(pdf_fields),
            "parity_matched": len(keys) - len(differences),
            "parity_total": len(keys),
            "parity_differences": differences,
        })
    matched = sum(row["parity_matched"] for row in rows)
    total = sum(row["parity_total"] for row in rows)
    return {
        "companies": len(rows),
        "fin_rule_results_evaluated": sum(row["fin_evaluated"] for row in rows),
        "fin_false_positives": sum(len(row["fin_hits"]) for row in rows),
        "fin_skipped": sum(len(row["fin_skipped"]) for row in rows),
        "pdf_txt_parity": f"{matched}/{total}",
        "rows": rows,
    }


def create_blind_app(svc: PrecheckService, blind_dir: Path, slug: str) -> int:
    from src.eval_runner import REAL_APP
    from src.materials.parser import read_pages

    company_dir = blind_dir / slug
    meta = json.loads((company_dir / "meta.json").read_text(encoding="utf-8"))
    pdf_path = company_dir / meta["excerpt_pdf"]
    code_pattern = r"统一社会信用代码\s*[：:]?\s*([0-9A-Z]{18})"
    code = next((code for page in read_pages(pdf_path) for code in re.findall(code_pattern, page.text)), "")
    app = svc.create_application(dict(
        REAL_APP, company_name=meta["name"], credit_code=code or "0" * 18,
        product_type="公开年报演示（非真实申请）", apply_date=f"{meta['year'] + 1}-10-15",
    ), ACTOR)
    svc.add_material(app["id"], pdf_path, pdf_path.name, ACTOR, doc_type="financial_statement",
                     source_note=f"巨潮资讯网公开年报节选 {meta['url']}")
    return app["id"]


def _list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _ask_questions(svc: PrecheckService, gold: list[dict], app_ids: dict[str, int], strategy: str, mode: str) -> list[dict]:
    from src.eval_runner import answer_matches

    rows = []
    controlled = strategy == "llm_controlled"
    for i, question in enumerate(gold, 1):
        start = time.perf_counter()
        answer = svc.ask(app_ids[question["sample"]], question["q"], ACTOR, mode=mode, strategy=strategy,
                         enable_tools=controlled, enable_verifier=controlled)
        ms = round((time.perf_counter() - start) * 1000, 2)
        answerable, refused = question["answerable"], answer["refused"]
        citations = answer["citations"]
        top = citations[0] if citations else None
        diag = answer["diagnostics"]
        row = {key: question[key] for key in ("id", "sample", "q", "answerable")}
        row.update({
            "cat": question.get("cat", ""),
            "refused": refused,
            "route": answer["route"],
            "strategy": diag.get("strategy", strategy),
            "answer": answer["answer"],
            "reason": answer["reason"],
            "citations": citations,
            "top_cite": f"{top['filename']}#p{top['page']}" if top else None,
            "verifier_blocked": refused and diag.get("verification", {}).get("ok") is False,
            "ms": ms,
            "ok": refused,
        })
        if answerable:
            alts = question.get("expect_answer_any") or [question["expect_answer"]]
            files, pages = _list(question.get("expect_file")), _list(question.get("expect_page"))
            row.update({
                "expected": {"answers": alts, "files": files, "pages": pages},
                "ok": not refused and answer_matches(answer["answer"], alts),
                "cit1": bool(top and top["page"] in pages and any(f in top["filename"] for f in files)),
            })
        else:
            row["expected"] = {"refused": True}
        rows.append(row)
        print(f"[{strategy}] {i}/{len(gold)} {row['id']} route={row['route']} ok={row['ok']} ({ms} ms)", flush=True)
    return rows


def _breakdown(rows: list[dict], field: str) -> dict:
    groups = defaultdict(lambda: {"ok": 0, "n": 0})
    for row in rows:
        group = groups[row[field]]
        group["ok"] += row["ok"]
        group["n"] += 1
    return dict(sorted(groups.items()))


def _load_blind_metas(blind_dir: Path) -> dict:
    return {
        p.parent.name: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(blind_dir.glob("*/meta.json"))
    }


def _run_config(blind_dir: Path, gold: list[dict], slugs: dict[str, str], strategy: str, mode: str) -> dict:
    from src.db.database import Database
    from src.eval_runner import AS_OF, _prf
    from src.workflow.service import PrecheckService

    blind_metas = _load_blind_metas(blind_dir)
    with tempfile.TemporaryDirectory(prefix=f"blind_v2_{strategy}_") as directory:
        temp = Path(directory)
        svc = PrecheckService(Database(temp / "eval.db"), temp / "uploads", as_of=AS_OF)
        svc.real_reports = lambda: blind_metas
        try:
            app_ids = {slug: create_blind_app(svc, blind_dir, slug) for slug in sorted(set(slugs.values()))}
            rows = _ask_questions(svc, gold, {sample: app_ids[slug] for sample, slug in slugs.items()}, strategy, mode)
            calls = svc.db.query("SELECT detail_json FROM audit_log WHERE action='llm_call'")
            details = [json.loads(call["detail_json"]) for call in calls]
        finally:
            svc.db.conn.close()

    answerable = [row for row in rows if row["answerable"]]
    should_refuse = [row for row in rows if not row["answerable"]]
    tp = sum(row["refused"] for row in should_refuse)
    fp = sum(row["refused"] for row in answerable)
    ans_ok = sum(row["ok"] for row in answerable)
    return {
        "config": strategy,
        "n": len(rows),
        "n_answerable": len(answerable),
        "n_should_refuse": len(should_refuse),
        "answer_ok": ans_ok,
        "answer_accuracy": ans_ok / len(answerable) if answerable else None,
        "refusal": _prf(tp, fp, len(should_refuse) - tp),
        "citation_hit@1": sum(row["cit1"] for row in answerable) / len(answerable) if answerable else None,
        "verifier_blocked": sum(row["verifier_blocked"] for row in rows),
        "bad_json": sum(row["route"] == "llm_bad_json" for row in rows),
        "llm_calls": len(details),
        "llm_rounds": sum(d.get("rounds", 0) for d in details),
        "total_tokens": sum(d.get("total_tokens", 0) for d in details),
        # A failed first round records the requested model as a fallback value.
        "served_models": sorted({d["served_model"] for d in details if d.get("served_model")
                                 and (d.get("verify_code") != "llm_error" or d.get("rounds", 0) > 1)}),
        "latency_p50_ms": round(median(row["ms"] for row in rows), 2),
        "by_cat": _breakdown(rows, "cat"),
        "by_sample": _breakdown(rows, "sample"),
        "rows": rows,
    }


def _table(headers: list[str], rows) -> str:
    def line(cells) -> str:
        values = [escape(" ".join(str(cell).split()), quote=False).replace("|", r"\|") for cell in cells]
        return "| " + " | ".join(values) + " |"

    return "\n".join([line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)])


def _fin_table(fin: dict) -> str:
    rows = [
        [row["company"], row["name"], row["unit"], row["rows_parsed"], row["fin_evaluated"],
         len(row["fin_hits"]), len(row["fin_skipped"]), f"{row['parity_matched']}/{row['parity_total']}",
         " / ".join(row["fin_hits"]) or "—"]
        for row in fin["rows"]
    ]
    rows.append(["Total", fin["companies"], "—", sum(row["rows_parsed"] for row in fin["rows"]),
                 fin["fin_rule_results_evaluated"], fin["fin_false_positives"], fin["fin_skipped"],
                 fin["pdf_txt_parity"], "—"])
    return _table(["Sample", "Company", "Unit", "Parsed rows", "FIN evaluated", "FIN hits", "FIN skipped",
                   "PDF/TXT fields matched", "FIN hit details"], rows)


def _accuracy(ok: int, n: int) -> str:
    return f"{ok}/{n} ({ok / n:.1%})" if n else "—"


def _overall_metrics(result: dict) -> dict:
    ref = result["refusal"]
    cit1 = result["citation_hit@1"]
    return {
        "Answerable ok/n (%)": _accuracy(result["answer_ok"], result["n_answerable"]),
        "Refusal P": _accuracy(ref["tp"], ref["tp"] + ref["fp"]),
        "Refusal R": _accuracy(ref["tp"], ref["tp"] + ref["fn"]),
        "Cit@1": f"{cit1:.3f}" if cit1 is not None else "—",
        "Verifier blocked": result["verifier_blocked"],
        "Bad JSON": result["bad_json"],
        "LLM calls / Tokens": f"{result['llm_calls']} / {result['total_tokens']}",
        "P50 latency": f"{result['latency_p50_ms']:.2f} ms",
    }


def _discrepancies(results: list[dict]) -> list[dict]:
    issues = []
    for outcomes in zip(*(result["rows"] for result in results), strict=True):
        first = outcomes[0]
        findings = []
        if any(not row["ok"] for row in outcomes):
            findings.append("Incorrect answer or refusal")
        if first["answerable"] and any(not row["cit1"] for row in outcomes):
            findings.append("Cit@1 miss")
        if len({(row["ok"], row["refused"], row["top_cite"]) for row in outcomes}) > 1:
            findings.append("Config disagreement")
        if any(row["verifier_blocked"] or row["route"] == "llm_bad_json"
               or row["strategy"] == "deterministic_fallback" for row in outcomes):
            findings.append("Verifier, JSON, or fallback event")
        if findings:
            issues.append({**{key: first[key] for key in ("id", "sample", "cat", "q", "expected")},
                           "findings": findings,
                           "outcomes": {result["config"]: row for result, row in zip(results, outcomes)}})
    return issues


def _git_commit(revision: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "--verify", revision],
            cwd=ROOT, capture_output=True, text=True,
        )
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _markdown(report: dict) -> str:
    audit, results = report["audit"], report["results"]
    configs = [result["config"] for result in results]
    metrics = [_overall_metrics(result) for result in results]
    served = ", ".join(audit["served_models"]) or "—"
    count = len(audit["verified_files"])
    lines = [
        "# Week 4 Unseen-Company Blind Evaluation",
        "",
        f"> **Freeze audit** · {count}/{count} `src/` and `config/` SHA-256 verified",
        f"> **Git HEAD** `{audit['git_commit'] or 'unavailable'}` · **Freeze tag** `{audit['freeze_tag']}` "
        f"(`{audit['freeze_commit'] or 'unavailable'}`)",
        f"> **{QA_PATH.name} SHA-256** `{audit['qa_sha256']}`",
        f"> **Retrieval** `{audit['mode']}` · `RAG_EMBED={audit['rag_embed']}`",
        f"> **Requested model** `{audit['requested_model']}` · **Observed served models** `{served}`",
        f"> **Prompt version** `{audit['prompt_version']}` · **Scoring version** `{audit['scoring_version']}`",
        "",
        f"Run at {audit['run_at']}. Evaluated {results[0]['n']} questions across {len(results[0]['by_sample'])} samples.",
        "",
        "## Unseen-company FIN rules and PDF/TXT parity",
        "",
        _fin_table(report["fin"]),
        "",
        "## Overall QA metrics",
        "",
        _table(["Metric", *configs], ([key, *(m[key] for m in metrics)] for key in metrics[0])),
        "",
        "LLM calls count QA audit entries, which can each include multiple upstream rounds.",
    ]
    for field, title, label in (("by_cat", "Per-category accuracy", "Category"),
                                ("by_sample", "Per-company accuracy", "Sample")):
        breakdowns = [result[field] for result in results]
        grouped = [[key or "(uncategorized)", *(_accuracy(group[key]["ok"], group[key]["n"]) for group in breakdowns)]
                   for key in breakdowns[0]]
        lines.extend(["", f"## {title}", "", "Accuracy includes correct refusals.", "", _table([label, *configs], grouped)])

    lines.extend(["", "## Discrepancy and missed-question log", ""])
    if not report["discrepancies"]:
        lines.append("No scoring misses or discrepancies recorded.")
    for issue in report["discrepancies"]:
        lines.extend([f"### {issue['id']} · {issue['sample']}", "",
                      _table(["Category", "Question", "Expected", "Findings"], [[
                          issue["cat"], issue["q"], json.dumps(issue["expected"], ensure_ascii=False),
                          ", ".join(issue["findings"]),
                      ]]), "",
                      _table(["Config", "Correct", "Refused", "Cit@1", "Strategy", "Route", "Answer or reason", "Top citation"], (
                          [name, row["ok"], row["refused"], row.get("cit1", "—"), row["strategy"], row["route"],
                           row["answer"] or row["reason"], row["top_cite"] or "—"]
                          for name, row in issue["outcomes"].items()
                      )), ""])
    return "\n".join(lines) + "\n"


def main() -> int:
    ok, checked = verify_freeze_manifest(ARTIFACTS / "FREEZE_MANIFEST.md", ROOT)
    if not ok:
        print("Freeze verification failed:\n" + "\n".join(checked), file=sys.stderr)
        return 2

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only-rules", action="store_true", help="Print FIN and PDF/TXT parity results only")
    parser.add_argument("--configs", default=",".join(CONFIGS), help="Comma-separated QA strategies")
    parser.add_argument("--mode", default="hybrid", choices=("hybrid", "bm25", "vector"))
    args = parser.parse_args()
    if args.only_rules:
        print(_fin_table(eval_blind_fin_rules(BLIND_DIR)))
        return 0

    qa_sha = verify_qa_sha256(QA_PATH)
    strategies = list(dict.fromkeys(part.strip() for part in args.configs.split(",") if part.strip()))
    if not strategies or set(strategies) - set(CONFIGS):
        parser.error(f"--configs must select from {', '.join(CONFIGS)}")

    from src import config
    from src.eval_runner import SCORING_VERSION, _load_gold

    gold = _load_gold(QA_PATH)
    if not gold:
        parser.error(f"{QA_PATH.name} contains no questions")
    fin = eval_blind_fin_rules(BLIND_DIR)
    slugs = {item["sample"]: item["sample"].rsplit(":", 1)[-1] for item in gold}
    missing = set(slugs.values()) - {row["company"] for row in fin["rows"]}
    if missing:
        parser.error(f"Missing blind report metadata for {', '.join(sorted(missing))}")
    settings = config.llm_settings()
    if "llm_controlled" in strategies and not settings["configured"]:
        parser.error("llm_controlled requires LLM_MODE=openai_compat and LLM_API_KEY")

    audit = {
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": _git_commit("HEAD"),
        "freeze_tag": FREEZE_TAG,
        "freeze_commit": _git_commit(f"refs/tags/{FREEZE_TAG}^{{commit}}"),
        "verified_files": checked,
        "qa_file": QA_PATH.name,
        "qa_sha256": qa_sha,
        "mode": args.mode,
        "rag_embed": config.RAG_EMBED,
        "requested_model": settings["model"],
        "prompt_version": settings["prompt_version"],
        "scoring_version": SCORING_VERSION,
    }
    results = [_run_config(BLIND_DIR, gold, slugs, strategy, args.mode) for strategy in strategies]
    audit["served_models"] = sorted({model for result in results for model in result["served_models"]})
    report = {"audit": audit, "fin": fin, "results": results, "discrepancies": _discrepancies(results)}
    md_path, json_path = (ARTIFACTS / f"BLIND_EVAL_V2.{ext}" for ext in ("md", "json"))
    md_path.write_text(_markdown(report), encoding="utf-8")
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {md_path} and {json_path}")
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
