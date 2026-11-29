// 纯原生 JS，无外部依赖；所有数据来自同源 API
const $ = (s) => document.querySelector(s);
let META = null, CUR = null, ACCESS_TOKEN = "", CUR_VERSION = null;
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

async function loginAs(username) {
  const opt = [...$("#user").options].find((o) => o.value === username);
  const r = await fetch("/api/auth/login", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({username, password: opt ? opt.dataset.pw : ""})});
  const d = await r.json();
  if (!r.ok) { alert("登录失败：" + (d.detail || r.status)); throw d; }
  ACCESS_TOKEN = d.access_token;   // JWT 只放内存，不写 localStorage
}

async function api(path, opt = {}) {
  opt.headers = Object.assign({"Authorization": `Bearer ${ACCESS_TOKEN}`}, opt.headers || {});
  if (opt.json !== undefined) { opt.body = JSON.stringify(opt.json); opt.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, opt);
  if (r.status === 204) return null;
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { if (opt.silent) throw data; alert(`操作被拒绝（${r.status}）：${typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)}`); throw data; }
  return data;
}

async function init() {
  const users = await (await fetch("/api/demo-users")).json();
  $("#user").innerHTML = users.map((u) => `<option value="${esc(u.username)}" data-pw="${esc(u.demo_password)}">${esc(u.display_name)} · ${esc(u.role)}</option>`).join("");
  $("#user").onchange = async () => {
    await loginAs($("#user").value);          // 切换账号 = 重新登录换 JWT
    await loadApps();
    if (CUR) {                                // 当前申请单对新账号不可见（水平越权隔离）则回到空页
      try { await api(`/api/applications/${CUR}`, {silent: true}); await select(CUR); }
      catch (_) { CUR = null; $("#empty").hidden = false; $("#content").hidden = true; await loadApps(); }
    }
  };
  await loginAs($("#user").value);
  META = await api("/api/meta");
  $("#disclaimer").textContent = META.disclaimer;
  $("#newApp [name=apply_date]").value = new Date().toISOString().slice(0, 10);
  const samples = await api("/api/samples");
  const hint = {A_huaheng: "材料齐全·基本健康", B_jianglan: "缺担保函/授权书·报表不平", C_ruifeng: "名称不一致·担保过度", D_jiahe: "缺年报·利润不勾稽·授权过期"};
  $("#samples").innerHTML = Object.entries(samples).map(([k, s]) =>
    `<button data-s="${k}">${esc(s.company_name)}<br><span class="muted">${k} · ${s.amount_wan}万 · ${hint[k] || ""}</span></button>`).join("");
  $("#samples").onclick = async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    const a = await api("/api/applications/from-sample", {method: "POST", json: {sample: b.dataset.s}});
    await loadApps(); select(a.id);
  };
  await loadApps();
}

async function loadApps() {
  const apps = await api("/api/applications");
  $("#apps").innerHTML = apps.map((a) => `<li data-id="${a.id}" class="${CUR === a.id ? "on" : ""}">
    <b>${esc(a.app_no)}</b> <span class="badge s-${a.status}">${META.status_labels[a.status]}</span><br>
    <span class="muted">${esc(a.company_name)} · ${a.amount_wan}万</span></li>`).join("") || '<li class="muted">暂无</li>';
}
$("#apps").onclick = (e) => { const li = e.target.closest("li[data-id]"); if (li) select(+li.dataset.id); };

$("#newApp").onsubmit = async (e) => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  f.term_months = +f.term_months;
  const a = await api("/api/applications", {method: "POST", json: f});
  await loadApps(); select(a.id);
};

async function select(id) {
  CUR = id; $("#empty").hidden = true; $("#content").hidden = false;
  await refresh();
}

async function refresh() {
  const a = await api(`/api/applications/${CUR}`);
  CUR_VERSION = a.version;
  $("#appTitle").textContent = `${a.app_no} · ${a.company_name}`;
  $("#appStatus").className = `badge s-${a.status}`; $("#appStatus").textContent = META.status_labels[a.status];
  $("#appMeta").innerHTML = esc(`${a.product_type} · ${a.amount_wan} 万元 · ${a.term_months} 个月 · ${a.guarantee_type} · 申请日 ${a.apply_date} · 代码 ${a.credit_code} · v${a.version}`) +
    ` <button id="reveal" class="link">显示明文（留痕）</button>`;
  $("#reveal").onclick = async () => {
    const full = await api(`/api/applications/${a.id}?reveal=1`);
    $("#appTitle").textContent = `${full.app_no} · ${full.company_name}`;
    alert(`统一社会信用代码：${full.credit_code}\n（本次查看已写入审计日志）`);
  };
  ALLOWED = a.allowed_next; CUR_STATUS = a.status;
  const btn = {auto_precheck: ["运行自动预审", ""], confirmed: ["人工确认通过", "ok"], rejected: ["退回终止", "danger"], need_supplement: ["退回补件", "warn"]};
  $("#actions").innerHTML = a.allowed_next.map((t) => `<button class="${btn[t]?.[1] || ""}" data-to="${t}">${btn[t]?.[0] || t}</button>`).join("")
    + `<button class="ghost" data-to="__illegal">尝试非法迁移(演示)</button>`;
  await loadApps();
  await Promise.all([loadMaterials(), loadPrecheck(), loadAudit()]);
}

let ALLOWED = [], CUR_STATUS = "";
$("#actions").onclick = async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  let to = b.dataset.to, reason = "";
  if (to === "__illegal") {
    // 选一个当前不允许的目标状态，演示状态机拒绝（409）
    to = ["confirmed", "pending_review", "received"].find((t) => t !== CUR_STATUS && !ALLOWED.includes(t)) || "received";
    reason = "演示：越过流程直接迁移";
  }
  else if (["confirmed", "rejected", "need_supplement"].includes(to)) {
    reason = prompt("请填写人工意见（写入审计日志）", to === "confirmed" ? "要件齐全，风险提示已核实" : "请补充材料");
    if (reason === null) return;
  }
  try { await api(`/api/applications/${CUR}/transition`, {method: "POST", json: {to, reason, expected_version: CUR_VERSION}}); } catch (_) {}
  await refresh();
  if (to === "auto_precheck") showTab("precheck");
};

const DT = {loan_application: "借款申请书", business_license: "营业执照", financial_statement: "财务报表", guarantee_letter: "担保函", credit_authorization: "征信授权书", board_resolution: "股东会决议", unknown: "未识别"};
async function loadMaterials() {
  const ms = await api(`/api/applications/${CUR}/materials`);
  $("#matTable").innerHTML = "<tr><th>#</th><th>文件</th><th>类型</th><th>年度</th><th>页</th><th>来源</th><th></th></tr>" +
    ms.map((m) => `<tr><td>${m.id}</td><td>${esc(m.filename)}</td><td>${DT[m.doc_type] || m.doc_type}${m.doc_type_source === "manual" ? "(手工)" : ""}</td>
      <td>${m.year || ""}</td><td>${m.n_pages}</td><td class="muted">${esc(m.source_note)}</td>
      <td><a class="ev" data-m="${m.id}" data-p="1">查看第1页</a><a class="del" data-del="${m.id}" style="color:#b91c1c;cursor:pointer;font-size:12px">删除</a></td></tr>`).join("");
}
$("#matTable").onclick = async (e) => {
  const d = e.target.closest("[data-del]"); if (!d) return;
  if (!confirm("删除该材料？（写入审计）")) return;
  try { await api(`/api/applications/${CUR}/materials/${d.dataset.del}`, {method: "DELETE"}); } catch (_) {}
  refresh();
};
$("#supBtn").onclick = async () => {
  try { await api(`/api/applications/${CUR}/materials/sample-supplement`, {method: "POST", json: {sample: "B_jianglan"}}); } catch (_) {}
  refresh();
};
$("#upload").onsubmit = async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  if (!fd.get("doc_type")) fd.delete("doc_type");
  await api(`/api/applications/${CUR}/materials`, {method: "POST", body: fd});
  e.target.reset(); await refresh();
};

function evLinks(evs) {
  return (evs || []).filter((x) => x.material_id).map((x) =>
    `<a class="ev" data-m="${x.material_id}" data-p="${x.page || 1}" data-hl="${esc(x.line || x.value)}">${esc(x.filename)} p${x.page ?? "?"} · ${esc(x.field)}=${esc(x.value)}</a>`).join("")
    + (evs || []).filter((x) => !x.material_id).map((x) => `<span class="muted">${esc(x.filename)} · ${esc(x.field)}=${esc(x.value)}</span><br>`).join("");
}

let LAST_PC = null;
async function loadPrecheck() {
  try { LAST_PC = await api(`/api/applications/${CUR}/precheck`, {silent: true}); } catch (_) { LAST_PC = null; }
  renderPrecheck();
}
function renderPrecheck() {
  const pc = LAST_PC;
  $("#briefOut").innerHTML = "";
  if (!pc) { $("#pcSummary").innerHTML = '<p class="muted">尚未预审：点击上方「运行自动预审」。</p>'; $("#chkTable").innerHTML = ""; $("#ruleTable").innerHTML = ""; return; }
  const s = pc.summary;
  $("#pcSummary").innerHTML = `<div class="summary"><span>批次 #${pc.run_id}</span><span>${pc.run_at}</span>
    <span>结论：<b>${META.status_labels[pc.outcome]}</b></span><span>规则评估 ${s.rules_evaluated} 条</span>
    <span class="sev-high">阻断 ${s.blocking.length}</span><span class="sev-medium">风险提示 ${s.risk_flags.length}</span>
    <span>缺件/无效 ${s.checklist_missing_or_invalid.length}</span><span class="muted">规则版本 ${pc.rules_version} · 清单 ${pc.checklist_version}</span></div>`;
  $("#chkTable").innerHTML = "<tr><th>要件</th><th>状态</th><th>说明 / 证据</th></tr>" + pc.checklist.map((c) =>
    `<tr class="st-${c.status}"><td>${c.item_id}<br>${esc(c.name)}</td><td>${({present: "✅ 已提供", missing: "❌ 缺件", invalid: "⚠️ 无效", not_required: "— 无需"})[c.status]}</td>
     <td>${esc(c.reason)}${evLinks(c.evidence)}</td></tr>`).join("");
  const only = $("#onlyHits").checked;
  const rows = pc.rules.filter((r) => !only || r.status === "hit");
  $("#ruleTable").innerHTML = "<tr><th>rule_id</th><th>级别</th><th>状态</th><th>结论</th><th>计算</th><th>证据</th></tr>" + rows.map((r) =>
    `<tr class="st-${r.status}"><td><b>${r.rule_id}</b><br>${esc(r.name)}<br><span class="muted">${r.category} · ${esc(r.scope)}</span></td>
     <td class="sev-${r.severity}">${r.severity}</td><td>${r.status}</td><td>${esc(r.message)}</td>
     <td class="calc">${r.calc && r.calc.expr ? esc(r.calc.expr) + "<br>" + Object.entries(r.calc).filter(([k]) => k !== "expr").map(([k, v]) => `${k}=${esc(typeof v === "object" ? JSON.stringify(v) : v)}`).join("<br>") : ""}</td>
     <td>${evLinks(r.evidence)}</td></tr>`).join("") || '<tr><td colspan="6" class="muted">无命中规则</td></tr>';
}
$("#onlyHits").onchange = renderPrecheck;

$("#briefBtn").onclick = async () => {
  if (!CUR) return;
  const strategy = $("#briefStrategy").value || "auto";
  $("#briefOut").innerHTML = '<p class="muted">正在生成并校验锚点…</p>';
  try {
    const b = await api(`/api/applications/${CUR}/review-brief`, {method: "POST", json: {strategy}});
    const v = b.verification || {};
    const badges = [
      `策略：${esc(b.strategy)}`,
      v.ok ? "✅ 锚点与数字硬校验通过" : `⚠️ 已降级(${esc(v.code)})`,
      b.diagnostics && b.diagnostics.llm_masked ? "🔒 出站已脱敏" : "",
      (v.dropped_unanchored || v.dropped_number_mismatch || v.dropped_policy)
        ? `已剔除异常项：无锚点 ${v.dropped_unanchored || 0} / 数字不符 ${v.dropped_number_mismatch || 0} / 越界 ${v.dropped_policy || 0}`
        : "",
    ].filter(Boolean).join(" · ");
    const renderList = (arr, isQ) => (arr && arr.length) ? arr.map((it) => {
      const tags = (it.anchors || []).map((a) => `<span class="badge">${esc(a)}</span>`).join(" ");
      const evs = evLinks((it.evidence || []).map((e) => Object.assign({field: "原文", value: ""}, e)));
      return `<li>${tags} <b>${esc(isQ ? it.question : it.title)}</b><br><span class="muted">${esc(isQ ? it.basis : it.detail)}</span>${evs ? "<br>" + evs : ""}</li>`;
    }).join("") : '<li class="muted">无</li>';
    $("#briefOut").innerHTML = `<p class="muted">${badges}</p><p><b>综述：</b>${esc(b.executive_summary)}</p>`
      + `<h5>① 阻断与补件要点</h5><ul>${renderList(b.blocking_items, false)}</ul>`
      + `<h5>② 重点核实风险点</h5><ul>${renderList(b.risk_points, false)}</ul>`
      + `<h5>③ 建议人工核查问题清单</h5><ul>${renderList(b.verification_questions, true)}</ul>`
      + `<p class="muted" style="border-top:1px dashed #cbd5e1;padding-top:6px">${esc(b.disclaimer)}</p>`;
    loadAudit();
  } catch (_) {
    $("#briefOut").innerHTML = "";
  }
};

document.addEventListener("click", async (e) => {
  const a = e.target.closest("a.ev"); if (!a) return;
  const d = await api(`/api/applications/${CUR}/materials/${a.dataset.m}/pages/${a.dataset.p}?purpose=${encodeURIComponent("核验证据")}`);
  $("#evTitle").textContent = `${d.filename} 第 ${d.page}/${d.n_pages} 页（已记入审计）`;
  let html = esc(d.text);
  const hl = a.dataset.hl;
  if (hl && hl.length > 1) { const h = esc(hl); html = html.split(h).join(`<mark>${h}</mark>`); }
  $("#evText").innerHTML = html; $("#evidence").hidden = false;
  loadAudit();
});
$("#evClose").onclick = () => { $("#evidence").hidden = true; };

const CHIPS = ["借款用途是什么", "受限资产有哪些", "2025年营业收入是多少", "对外担保情况", "重大诉讼", "前五大客户占比", "2023年净利润是多少", "公司有没有环保处罚", "这笔贷款能不能批"];
$("#askChips").innerHTML = CHIPS.map((c) => `<button type="button">${c}</button>`).join("");
$("#askChips").onclick = (e) => { const b = e.target.closest("button"); if (b) { $("#askForm [name=q]").value = b.textContent; $("#askForm").requestSubmit(); } };
$("#askForm").onsubmit = async (e) => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const r = await api(`/api/applications/${CUR}/ask`, {method: "POST", json: {question: f.q, mode: f.mode, strategy: f.strategy || "auto"}});
  const v = r.diagnostics && r.diagnostics.verification;
  const vBadge = v ? (v.ok ? " · ✅ 原文引用硬校验通过" : ` · 🚫 核验拦截(${esc(v.code)})`) : "";
  const mBadge = r.diagnostics && r.diagnostics.llm_masked ? " · 🔒 出站已脱敏" : "";
  const head = r.refused ? `<div class="refused">🚫 拒答（${r.route}）：${esc(r.reason)}</div>` : `<div class="answer">${esc(r.answer)}</div><p class="muted">路由：${r.route}${vBadge}${mBadge}</p>`;
  const cits = r.citations.map((c, i) => `<tr><td>[${i + 1}]</td><td><a class="ev" data-m="${c.material_id}" data-p="${c.page}" data-hl="${esc((r.answer.split("\n")[0] || "").slice(0, 40))}">${esc(c.filename)} 第${c.page}页</a><span class="muted">${c.chunk_id}</span></td>
    <td class="muted">bm25=${c.bm25} vec=${c.vec}</td><td><pre style="margin:0;white-space:pre-wrap;font-size:12px">${esc(c.snippet)}</pre></td></tr>`).join("");
  $("#askOut").innerHTML = head + (cits ? `<h4>引用证据</h4><table>${cits}</table>` : "") +
    (r.diagnostics && Object.keys(r.diagnostics).length ? `<p class="muted">门控诊断：${esc(JSON.stringify(r.diagnostics))}</p>` : "");
  loadAudit();
};

const ACT = {create_application: "创建申请", update_application: "修改申请", upload_material: "登记材料", delete_material: "删除材料", state_transition: "状态迁移", rule_hit: "规则命中", checklist_issue: "要件问题", precheck_completed: "预审完成", view_evidence: "查看证据", view_precheck: "查看预审", ask_material: "材料问答", replace_material: "替换材料", delete_application: "删除申请", transition_rejected: "迁移被拒", permission_denied: "越权被拒(403)", reveal_sensitive: "查看明文", version_conflict: "并发版本冲突(409)", login_success: "JWT登录", login_failed: "登录失败", llm_call: "脱敏受控LLM调用", generate_review_brief: "生成复核简报"};
async function loadAudit() {
  const rows = await api(`/api/applications/${CUR}/audit`);
  $("#auditTable").innerHTML = "<tr><th>#</th><th>时间</th><th>操作人</th><th>动作</th><th>详情</th></tr>" + rows.slice().reverse().map((r) =>
    `<tr><td>${r.id}</td><td class="muted">${r.ts}</td><td>${esc(r.actor)}<br><span class="muted">${esc(r.actor_role || "")}</span></td><td>${ACT[r.action] || r.action}</td>
     <td class="calc">${esc(JSON.stringify(r.detail)).slice(0, 300)}</td></tr>`).join("");
}

document.querySelectorAll(".tabs button").forEach((b) => b.onclick = () => showTab(b.dataset.tab));
function showTab(t) {
  if (t === "precheck" && CUR && LAST_PC) api(`/api/applications/${CUR}/precheck?audit=1`, {silent: true}).then(loadAudit).catch(() => {});
  document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x.dataset.tab === t));
  document.querySelectorAll(".tab").forEach((x) => x.hidden = x.id !== `tab-${t}`);
}
init();
