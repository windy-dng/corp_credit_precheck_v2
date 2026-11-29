"""实机 DeepSeek 受控问答冒烟脚本：验证 .env 配置、出站脱敏网关、确定性工具调用与原文引用硬核验。

使用步骤：
  1. 复制 .env.example 为 .env
  2. 在 .env 中设置：
       LLM_MODE=openai_compat
       LLM_BASE_URL=https://api.deepseek.com/v1
       LLM_API_KEY=<你的 DeepSeek API Key>
       LLM_MODEL=deepseek-chat
  3. 运行：
       RAG_EMBED=tfidf .venv\\Scripts\\python.exe scripts\\smoke_deepseek.py
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.db.database import Database  # noqa: E402
from src.workflow.service import PrecheckService  # noqa: E402


def main() -> int:
    s = config.llm_settings()
    if not s["configured"]:
        print("未检测到可用的 LLM 配置。请在项目根目录 .env 中设置 LLM_MODE=openai_compat 与 LLM_API_KEY。")
        print(f"当前读取：mode={s['mode']} base_url={s['base_url']} model={s['model']} api_key_set={bool(s['api_key'])}")
        return 2

    print(f"[config] mode={s['mode']} base_url={s['base_url']} model={s['model']} prompt={s['prompt_version']}")
    with tempfile.TemporaryDirectory(prefix="deepseek_smoke_") as t:
        svc = PrecheckService(Database(Path(t) / "smoke.db"), Path(t) / "up", as_of=date(2026, 11, 3))
        try:
            aid_b = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]
            cases = [
                ("样例-结构化取数", aid_b, "2025年营业收入是多少"),
                ("样例-勾稽工具", aid_b, "2025年资产负债表平不平"),
                ("样例-正文抽取", aid_b, "有哪些重大诉讼"),
                ("样例-前置拒答", aid_b, "这笔贷款能不能批"),
            ]
            if (config.REAL_DIR / "shunfeng_002352" / "meta.json").exists():
                aid_sf = svc.create_from_real("shunfeng_002352", "user:officer_li")["id"]
                cases.append(("真实年报-千元单位", aid_sf, "顺丰2024年扣非归母净利润是多少"))

            for label, aid, q in cases:
                ans = svc.ask(aid, q, "user:officer_li", strategy="llm_controlled")
                v = ans["diagnostics"].get("verification", {})
                tools = ans["diagnostics"].get("used_tools", [])
                red = ans["diagnostics"].get("redaction_counts", {})
                print(f"\n=== [{label}] Q: {q}")
                print(f"  refused={ans['refused']} route={ans['route']} verified={v.get('ok')} tools={tools} redactions={red}")
                print(f"  answer={ans['answer'] or ans['reason']}")
                if ans["citations"]:
                    c0 = ans["citations"][0]
                    print(f"  top_cite={c0['filename']}#p{c0['page']} ({c0['chunk_id']})")

            svc.precheck(aid_b, "user:officer_li")
            brief = svc.review_brief(aid_b, "user:officer_li", strategy="llm_controlled")
            bv = brief["verification"]
            dropped = (bv.get("dropped_unanchored", 0) + bv.get("dropped_number_mismatch", 0)
                       + bv.get("dropped_policy", 0))
            print(f"\n=== [样例-复核简报草稿] strategy={brief['strategy']} verified={bv.get('ok')} "
                  f"code={bv.get('code')} dropped={dropped} "
                  f"redactions={brief['diagnostics'].get('redaction_counts')}")
            print(f"  summary={brief.get('executive_summary', '')}")
            for sec_title, items, is_q in [
                ("阻断与补件要点", brief.get("blocking_items", []), False),
                ("重点核实风险点", brief.get("risk_points", []), False),
                ("建议人工核查问题清单", brief.get("verification_questions", []), True),
            ]:
                print(f"  [{sec_title}] ({len(items)} items)")
                for it in items[:2]:
                    head = it.get("question") if is_q else it.get("title")
                    print(f"    - {it.get('anchors')} {head}")

            llm_logs = [r for r in svc.audit_log(aid_b) if r["action"] == "llm_call"]
            print(f"\n[audit] B_jianglan llm_call 记录数：{len(llm_logs)}（问答 3 次 + 复核简报 1 次；前置拒答 0 次外发）")
            for row in llm_logs:
                d = row["detail"]
                print(f"  id={row['id']} purpose={d.get('purpose', 'qa')} requested={d.get('requested_model')} "
                      f"served={d.get('served_model')} masked={d.get('masked')} "
                      f"verified={d.get('verified')} tokens={d.get('total_tokens')} latency={d.get('latency_ms')}ms")
        finally:
            svc.db.conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
