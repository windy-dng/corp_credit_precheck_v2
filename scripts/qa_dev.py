"""开发用：一次建好 6 家真实年报申请，评多个「已看过/开发」题集并打印错题；也可直接问问题。
只用于开发集（dev3 / dev4 / 已烧毁的 holdout4 等）。拒绝加载 qa_real_holdout6*（留给独立同事、未见集）。
用法：
  PYTHONPATH=. .venv/bin/python scripts/qa_dev.py eval data/eval/qa_real_dev4.json ...
  PYTHONPATH=. .venv/bin/python scripts/qa_dev.py ask gree_000651 "问题"
"""
import json
import sys
import tempfile
from pathlib import Path

from src.db.database import Database
from src.eval_runner import AS_OF, eval_qa
from src.workflow.service import PrecheckService


def main(argv):
    cmd, rest = argv[0], argv[1:]
    with tempfile.TemporaryDirectory() as t:
        svc = PrecheckService(Database(Path(t) / "dev.db"), Path(t) / "up", as_of=AS_OF)
        if cmd == "eval":
            for f in rest:
                if "holdout6" in Path(f).name:
                    raise SystemExit("拒绝：holdout6 是未见集，只能由 eval_runner --qa 测一次")
                r = eval_qa(svc, modes=("hybrid",), gold_path=Path(f))["hybrid"]
                tp, fp, fn = r["refuse_tp"], r["refuse_fp"], r["refuse_fn"]
                print(f"== {Path(f).name}: acc {r['answer_ok']}/{r['n_answerable']}  P {tp}/{tp+fp}  R {tp}/{tp+fn}")
                for row in r["rows"]:
                    if row.get("answer_ok") is False or row.get("refuse_ok") is False:
                        print("  X", row["id"], row["q"], "->", row["route"], repr(row["answer"][:110]))
        elif cmd == "ask":
            app = svc.create_from_real(rest[0], "user:eval_bot")["id"]
            for q in rest[1:]:
                a = svc.ask(app, q, "user:eval_bot")
                print(q, "->", a["refused"], a["route"], a["reason"], "\n   ", a["answer"][:300])
                print("    diag", json.dumps(a.get("diagnostics", {}), ensure_ascii=False)[:300])


if __name__ == "__main__":
    main(sys.argv[1:])
