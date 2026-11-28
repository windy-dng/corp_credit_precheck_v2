"""跑一遍演示业务流（经 API，含一次越权 403、一次查看明文），再在业务库上执行 src/analytics.py 的全部 SQL，
把 SQL 与实跑结果写入 docs/SQL_ANALYTICS.md。用法：PYTHONPATH=. python scripts/sql_analytics.py
所有数据来自脱敏模拟样例 + 公开年报演示单，不代表任何真实业务。
"""
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.analytics import run_analytics  # noqa: E402
from src.api.main import create_app  # noqa: E402
from src.db.database import Database  # noqa: E402
from src.workflow.service import PrecheckService  # noqa: E402

def _login(c: TestClient, username: str, password: str) -> dict:
    tok = c.post("/api/auth/login", json={"username": username, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


OFF = APR = None   # main() 里登录后赋值


def demo_flow(c: TestClient):
    ids = {}
    for s in ["A_huaheng", "B_jianglan", "C_ruifeng", "D_jiahe"]:
        ids[s] = c.post("/api/applications/from-sample", json={"sample": s}, headers=OFF).json()["id"]
        c.post(f"/api/applications/{ids[s]}/precheck", headers=OFF)
    b = ids["B_jianglan"]
    c.post(f"/api/applications/{b}/materials/sample-supplement", json={"sample": "B_jianglan"}, headers=OFF)
    c.post(f"/api/applications/{b}/transition", json={"to": "auto_precheck"}, headers=OFF)
    a = ids["A_huaheng"]
    c.post(f"/api/applications/{a}/transition", json={"to": "confirmed", "reason": "客户经理试图自批"}, headers=OFF)  # 403
    c.post(f"/api/applications/{a}/transition", json={"to": "confirmed", "reason": "要件齐全，风险提示已核实"}, headers=APR)
    c.post(f"/api/applications/{b}/transition", json={"to": "confirmed", "reason": "补件齐全；营收下滑已核实"}, headers=APR)
    c.post(f"/api/applications/{ids['C_ruifeng']}/transition", json={"to": "rejected", "reason": "名称不一致且担保过度"}, headers=APR)
    c.post(f"/api/applications/{ids['D_jiahe']}/precheck", headers=APR)          # 审批岗不能发起预审 → 403
    c.get(f"/api/applications/{a}?reveal=1", headers=APR)
    for q in ["借款用途是什么", "注册资本是多少", "2025年营业收入是多少", "资产负债表是否平衡", "公司的信用评级是多少", "2019年资产总计"]:
        c.post(f"/api/applications/{a}/ask", json={"question": q}, headers=OFF)


def main():
    global OFF, APR
    with tempfile.TemporaryDirectory() as t:
        svc = PrecheckService(Database(Path(t) / "demo.db"), Path(t) / "up", as_of=date(2026, 11, 3))
        c = TestClient(create_app(svc))
        OFF = _login(c, "user:officer_li", "officer123")
        APR = _login(c, "user:approver_zhao", "approver123")
        demo_flow(c)
        res = c.get("/api/analytics", headers=APR).json()
        assert c.get("/api/analytics", headers=OFF).status_code == 403
        svc.db.conn.close()   # Windows 下必须先关闭 SQLite 连接再退出临时目录
    L = ["# SQL 统计分析（实跑结果）", "",
         "> 模拟平台；数据 = 4 组脱敏模拟样例走一遍演示流程（含 1 次补件、2 次越权 403、1 次查看明文、6 次问答）。"
         "未接银行核心系统。结果由 `PYTHONPATH=. python scripts/sql_analytics.py` 生成，"
         f"生成时间 {datetime.now().astimezone().isoformat(timespec='seconds')}。", "",
         "接口：`GET /api/analytics`（仅审批岗；客户经理 403）。SQL 定义在 `src/analytics.py`，"
         "用到 GROUP BY、窗口函数（`ROW_NUMBER` / `LEAD` / `SUM() OVER ()`）、`json_extract` 读审计明细、`julianday` 算时间差。", ""]
    for name, r in res.items():
        L += [f"## {name}：{r['desc']}", "", "```sql", r["sql"], "```", ""]
        if r["rows"]:
            L += ["| " + " | ".join(r["columns"]) + " |", "|" + "---|" * len(r["columns"])]
            for row in r["rows"]:
                L.append("| " + " | ".join("" if row[k] is None else str(row[k]) for k in r["columns"]) + " |")
        else:
            L.append("（无数据）")
        L.append("")
    out = ROOT / "docs" / "SQL_ANALYTICS.md"
    out.write_text("\n".join(L), encoding="utf-8")
    print(out, len(res), "queries")


if __name__ == "__main__":
    main()
