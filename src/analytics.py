"""SQL 统计分析：直接在业务库（SQLite）上跑，覆盖 GROUP BY / 窗口函数 / json_extract / 时间差。

每条统计 = (名称, 说明, SQL)。run_analytics(db) 返回 {名称: {"desc", "sql", "columns", "rows"}}。
接口：GET /api/analytics（审批岗）；脚本：scripts/sql_analytics.py（生成 docs/SQL_ANALYTICS.md 的实跑结果）。
"""
from __future__ import annotations

QUERIES: list[tuple[str, str, str]] = [
    ("status_distribution", "申请单当前状态分布", """
SELECT status, COUNT(*) AS n,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct
FROM applications GROUP BY status ORDER BY n DESC"""),

    ("first_pass_rate", "首次预审结论分布（窗口函数取每单第一次预审）", """
WITH ranked AS (
  SELECT app_id, outcome, ROW_NUMBER() OVER (PARTITION BY app_id ORDER BY id) AS rn FROM precheck_runs)
SELECT outcome, COUNT(*) AS apps,
       ROUND(100.0 * COUNT(*) / (SELECT COUNT(DISTINCT app_id) FROM precheck_runs), 1) AS pct
FROM ranked WHERE rn = 1 GROUP BY outcome ORDER BY apps DESC"""),

    ("rule_hit_top", "规则命中 Top（按命中申请单数；只算每单最新一次预审）", """
WITH latest AS (SELECT app_id, MAX(id) AS run_id FROM precheck_runs GROUP BY app_id)
SELECT r.rule_id, r.name, r.category, r.severity,
       COUNT(DISTINCT r.app_id) AS apps_hit, COUNT(*) AS hits
FROM rule_results r JOIN latest l ON l.run_id = r.run_id
WHERE r.status = 'hit'
GROUP BY r.rule_id ORDER BY apps_hit DESC, hits DESC, r.rule_id LIMIT 10"""),

    ("supplement_turnaround", "补件周转：进入待补件 → 下一次重新预审的间隔（秒）", """
WITH t AS (
  SELECT app_id, ts, json_extract(detail_json, '$.to') AS to_status,
         LEAD(ts) OVER (PARTITION BY app_id ORDER BY id) AS next_ts,
         LEAD(json_extract(detail_json, '$.to')) OVER (PARTITION BY app_id ORDER BY id) AS next_to
  FROM audit_log WHERE action = 'state_transition')
SELECT COUNT(*) AS episodes,
       ROUND(AVG((julianday(next_ts) - julianday(ts)) * 86400), 1) AS avg_seconds,
       MAX(ROUND((julianday(next_ts) - julianday(ts)) * 86400, 1)) AS max_seconds
FROM t WHERE to_status = 'need_supplement' AND next_to = 'auto_precheck'"""),

    ("decisions_by_approver", "人工决策统计（确认/退回/退回补件，按操作人与角色；来自审计日志）", """
SELECT actor, actor_role, json_extract(detail_json, '$.from') AS from_status,
       json_extract(detail_json, '$.to') AS decision, COUNT(*) AS n
FROM audit_log
WHERE action = 'state_transition' AND actor <> 'system'
  AND json_extract(detail_json, '$.to') IN ('confirmed', 'rejected', 'need_supplement')
GROUP BY actor, actor_role, from_status, decision ORDER BY actor, decision"""),

    ("permission_denied", "越权尝试（403）按操作人/角色/动作", """
SELECT actor, actor_role, json_extract(detail_json, '$.attempted') AS attempted, COUNT(*) AS n
FROM audit_log WHERE action = 'permission_denied'
GROUP BY actor, actor_role, attempted ORDER BY n DESC"""),

    ("qa_refusal_by_route", "材料问答：按路由统计回答/拒答", """
SELECT json_extract(detail_json, '$.route') AS route,
       SUM(json_extract(detail_json, '$.refused') = 1) AS refused,
       SUM(json_extract(detail_json, '$.refused') = 0) AS answered, COUNT(*) AS total
FROM audit_log WHERE action = 'ask_material'
GROUP BY route ORDER BY total DESC"""),

    ("amount_by_guarantee", "申请金额按担保方式汇总（万元；金额以字符串存，CAST 后汇总，仅作统计展示）", """
SELECT guarantee_type, COUNT(*) AS apps, ROUND(SUM(CAST(amount_wan AS REAL)), 2) AS total_wan,
       ROUND(AVG(CAST(amount_wan AS REAL)), 2) AS avg_wan
FROM applications GROUP BY guarantee_type ORDER BY total_wan DESC"""),
]


def run_analytics(db) -> dict:
    out = {}
    with db.tx() as c:
        for name, desc, sql in QUERIES:
            cur = c.execute(sql)
            cols = [d[0] for d in cur.description]
            out[name] = {"desc": desc, "sql": sql.strip(), "columns": cols,
                         "rows": [dict(zip(cols, r)) for r in cur.fetchall()]}
    return out
