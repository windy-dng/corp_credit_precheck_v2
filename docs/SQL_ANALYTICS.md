# SQL 统计分析（实跑结果）

> 模拟平台；数据 = 4 组脱敏模拟样例走一遍演示流程（含 1 次补件、2 次越权 403、1 次查看明文、6 次问答）。未接银行核心系统。结果由 `PYTHONPATH=. python scripts/sql_analytics.py` 生成，生成时间 2026-11-28T23:17:52+08:00。

接口：`GET /api/analytics`（仅审批岗；客户经理 403）。SQL 定义在 `src/analytics.py`，用到 GROUP BY、窗口函数（`ROW_NUMBER` / `LEAD` / `SUM() OVER ()`）、`json_extract` 读审计明细、`julianday` 算时间差。

## status_distribution：申请单当前状态分布

```sql
SELECT status, COUNT(*) AS n,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct
FROM applications GROUP BY status ORDER BY n DESC
```

| status | n | pct |
|---|---|---|
| confirmed | 2 | 50.0 |
| need_supplement | 1 | 25.0 |
| rejected | 1 | 25.0 |

## first_pass_rate：首次预审结论分布（窗口函数取每单第一次预审）

```sql
WITH ranked AS (
  SELECT app_id, outcome, ROW_NUMBER() OVER (PARTITION BY app_id ORDER BY id) AS rn FROM precheck_runs)
SELECT outcome, COUNT(*) AS apps,
       ROUND(100.0 * COUNT(*) / (SELECT COUNT(DISTINCT app_id) FROM precheck_runs), 1) AS pct
FROM ranked WHERE rn = 1 GROUP BY outcome ORDER BY apps DESC
```

| outcome | apps | pct |
|---|---|---|
| need_supplement | 3 | 75.0 |
| pending_review | 1 | 25.0 |

## rule_hit_top：规则命中 Top（按命中申请单数；只算每单最新一次预审）

```sql
WITH latest AS (SELECT app_id, MAX(id) AS run_id FROM precheck_runs GROUP BY app_id)
SELECT r.rule_id, r.name, r.category, r.severity,
       COUNT(DISTINCT r.app_id) AS apps_hit, COUNT(*) AS hits
FROM rule_results r JOIN latest l ON l.run_id = r.run_id
WHERE r.status = 'hit'
GROUP BY r.rule_id ORDER BY apps_hit DESC, hits DESC, r.rule_id LIMIT 10
```

| rule_id | name | category | severity | apps_hit | hits |
|---|---|---|---|---|---|
| CON-001 | 企业名称一致性 | CON | high | 1 | 1 |
| CON-004 | 营业期限覆盖贷款期限 | CON | medium | 1 | 1 |
| FIN-004 | 净利润勾稽 | FIN | high | 1 | 1 |
| FIN-007 | 跨期数据衔接 | FIN | medium | 1 | 1 |
| FIN-010 | 所有者权益明细加总 | FIN | high | 1 | 1 |
| RISK-001 | 营业收入同比恶化 | RISK | medium | 1 | 1 |
| RISK-002 | 资产负债率偏高 | RISK | high | 1 | 1 |
| RISK-003 | 盈利恶化 | RISK | medium | 1 | 1 |
| RISK-004 | 经营现金流持续为负 | RISK | medium | 1 | 1 |
| RISK-005 | 担保额占保证人净资产比例过高 | RISK | high | 1 | 1 |

## supplement_turnaround：补件周转：进入待补件 → 下一次重新预审的间隔（秒）

```sql
WITH t AS (
  SELECT app_id, ts, json_extract(detail_json, '$.to') AS to_status,
         LEAD(ts) OVER (PARTITION BY app_id ORDER BY id) AS next_ts,
         LEAD(json_extract(detail_json, '$.to')) OVER (PARTITION BY app_id ORDER BY id) AS next_to
  FROM audit_log WHERE action = 'state_transition')
SELECT COUNT(*) AS episodes,
       ROUND(AVG((julianday(next_ts) - julianday(ts)) * 86400), 1) AS avg_seconds,
       MAX(ROUND((julianday(next_ts) - julianday(ts)) * 86400, 1)) AS max_seconds
FROM t WHERE to_status = 'need_supplement' AND next_to = 'auto_precheck'
```

| episodes | avg_seconds | max_seconds |
|---|---|---|
| 1 | 1.0 | 1.0 |

## decisions_by_approver：人工决策统计（确认/退回/退回补件，按操作人与角色；来自审计日志）

```sql
SELECT actor, actor_role, json_extract(detail_json, '$.from') AS from_status,
       json_extract(detail_json, '$.to') AS decision, COUNT(*) AS n
FROM audit_log
WHERE action = 'state_transition' AND actor <> 'system'
  AND json_extract(detail_json, '$.to') IN ('confirmed', 'rejected', 'need_supplement')
GROUP BY actor, actor_role, from_status, decision ORDER BY actor, decision
```

| actor | actor_role | from_status | decision | n |
|---|---|---|---|---|
| user:approver_zhao | 审批岗 | pending_review | confirmed | 2 |
| user:approver_zhao | 审批岗 | need_supplement | rejected | 1 |

## permission_denied：越权尝试（403）按操作人/角色/动作

```sql
SELECT actor, actor_role, json_extract(detail_json, '$.attempted') AS attempted, COUNT(*) AS n
FROM audit_log WHERE action = 'permission_denied'
GROUP BY actor, actor_role, attempted ORDER BY n DESC
```

| actor | actor_role | attempted | n |
|---|---|---|---|
| user:approver_zhao | 审批岗 | precheck.run | 1 |
| user:officer_li | 客户经理 | transition→confirmed | 1 |

## qa_refusal_by_route：材料问答：按路由统计回答/拒答

```sql
SELECT json_extract(detail_json, '$.route') AS route,
       SUM(json_extract(detail_json, '$.refused') = 1) AS refused,
       SUM(json_extract(detail_json, '$.refused') = 0) AS answered, COUNT(*) AS total
FROM audit_log WHERE action = 'ask_material'
GROUP BY route ORDER BY total DESC
```

| route | refused | answered | total |
|---|---|---|---|
| extractive | 0 | 2 | 2 |
| year_gate | 1 | 0 | 1 |
| structured | 0 | 1 | 1 |
| rule_check | 0 | 1 | 1 |
| policy_gate | 1 | 0 | 1 |

## amount_by_guarantee：申请金额按担保方式汇总（万元；金额以字符串存，CAST 后汇总，仅作统计展示）

```sql
SELECT guarantee_type, COUNT(*) AS apps, ROUND(SUM(CAST(amount_wan AS REAL)), 2) AS total_wan,
       ROUND(AVG(CAST(amount_wan AS REAL)), 2) AS avg_wan
FROM applications GROUP BY guarantee_type ORDER BY total_wan DESC
```

| guarantee_type | apps | total_wan | avg_wan |
|---|---|---|---|
| 保证 | 3 | 5300.0 | 1766.67 |
| 信用 | 1 | 500.0 | 500.0 |
