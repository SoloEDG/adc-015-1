/* ADC-015 interactive diagnostic workbench — vanilla JS, no dependencies. */
"use strict";

const state = {
  datasets: [],
  session: null,
  busy: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function fmtInt(n) { return Number(n).toLocaleString("en-US"); }
function fmtMs(n) { return Number(n).toFixed(3); }
function shortHash(h) { return h ? String(h).slice(0, 12) : "—"; }

function toast(message, isError) {
  const el = $("toast");
  el.textContent = message;
  el.style.background = isError ? "#c62828" : "#1c2433";
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 3200);
}

async function api(path, options = {}) {
  const opts = { headers: {}, ...options };
  if (opts.body && typeof opts.body !== "string") {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, opts);
  let data = null;
  try { data = await resp.json(); } catch (_) { /* non-json */ }
  if (!resp.ok) {
    throw new Error((data && data.error) || `HTTP ${resp.status}`);
  }
  return data;
}

function setBusy(button, busy, busyText) {
  if (!button) return;
  button.disabled = busy;
  if (busy) {
    button.dataset.originalHtml = button.innerHTML;
    button.innerHTML = `<span class="spinner"></span> ${escapeHtml(busyText || "处理中…")}`;
  } else if (button.dataset.originalHtml) {
    button.innerHTML = button.dataset.originalHtml;
  }
}

// ---------------------------------------------------------------------------
// Initialization / session lifecycle
// ---------------------------------------------------------------------------

async function init() {
  try {
    const catalog = await api("/api/datasets");
    state.datasets = catalog.datasets;
    const select = $("dataset-select");
    select.innerHTML = state.datasets.map((d) =>
      `<option value="${escapeHtml(d.id)}">${escapeHtml(d.label)}（${d.row_count} 行${d.record_count ? ` / ${d.record_count} 请求` : ""}）</option>`
    ).join("");
    renderConstraintCheckboxes(catalog.constraints || []);
    await createSession(select.value);
  } catch (err) {
    toast(`初始化失败：${err.message}`, true);
  }

  $("dataset-select").addEventListener("change", (e) => createSession(e.target.value));
  $("new-session-btn").addEventListener("click", () => createSession($("dataset-select").value));
  $("run-step-btn").addEventListener("click", runStep);
  $("run-perf-btn").addEventListener("click", runPerformance);
  $("source-repair-btn").addEventListener("click", () => runCorrection("source"));
  $("constraint-repair-btn").addEventListener("click", () => runCorrection("constraint"));
  $("manual-correction-btn").addEventListener("click", runManualCorrection);
  $("build-evidence-btn").addEventListener("click", buildEvidence);

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
  });

  // Delegated actions inside dynamically rendered ledger / hypotheses.
  $("steps-list").addEventListener("submit", onStepsListSubmit);
  $("hypothesis-list").addEventListener("click", onHypothesisListClick);
}

function renderConstraintCheckboxes(constraints) {
  // Prefer full specs from the first created session; fallback to ids catalog.
  const specs = (state.session && state.session.constraints) ||
    constraints.map((c) => ({ id: c.id, label: c.id, description: "" }));
  const classic = new Set(["nonnegative", "monotonic", "closure"]);
  $("constraint-list").innerHTML = specs.map((c) => `
    <label class="constraint-item">
      <input type="checkbox" value="${escapeHtml(c.id)}" ${classic.has(c.id) ? "checked" : ""}>
      <span>
        <span class="c-label">${escapeHtml(c.label)}</span>
        <span class="c-desc">${escapeHtml(c.description || c.id)}</span>
      </span>
    </label>`).join("");
}

function selectedConstraints() {
  return Array.from(document.querySelectorAll("#constraint-list input:checked"))
    .map((input) => input.value);
}

function applyPreset(preset) {
  const boxes = document.querySelectorAll("#constraint-list input");
  boxes.forEach((box) => {
    if (preset === "none") box.checked = false;
    else if (preset === "classic") box.checked = ["nonnegative", "monotonic", "closure"].includes(box.value);
    else if (preset === "all") box.checked = true;
  });
}

async function createSession(datasetId) {
  const btn = $("new-session-btn");
  setBusy(btn, true, "创建会话…");
  try {
    const data = await api("/api/sessions", { method: "POST", body: { dataset: datasetId } });
    state.session = data.session;
    renderSessionChrome();
    renderOverview();
    renderSteps();
    renderHypotheses();
    renderCorrection();
    renderEvidence();
    renderPerformancePlaceholder();
    toast(`已载入输入版本 ${state.session.dataset.dataset_id}（指纹 ${shortHash(state.session.dataset.rows_sha256)}）`);
  } catch (err) {
    toast(`创建会话失败：${err.message}`, true);
  } finally {
    setBusy(btn, false);
  }
}

function renderSessionChrome() {
  const s = state.session;
  $("version-badge").textContent =
    `${s.dataset.dataset_id} · sha256 ${shortHash(s.dataset.rows_sha256)}` +
    (s.dataset.records_sha256 ? ` · requests ${shortHash(s.dataset.records_sha256)}` : "");
  const nodeSel = $("node-select");
  const winSel = $("window-select");
  const nodeValue = nodeSel.value;
  const winValue = winSel.value;
  nodeSel.innerHTML = `<option value="">全部节点（${s.nodes.length}）</option>` +
    s.nodes.map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join("");
  winSel.innerHTML = `<option value="">全部窗口（${s.windows.length}）</option>` +
    s.windows.map((w) => `<option value="${escapeHtml(w)}">${escapeHtml(w)}</option>`).join("");
  nodeSel.value = s.nodes.includes(nodeValue) ? nodeValue : "";
  winSel.value = s.windows.includes(winValue) ? winValue : "";
  renderConstraintCheckboxes(s.constraints);
  $("export-session-link").href = `/api/sessions/${encodeURIComponent(s.session_id)}/export`;
  const hasSource = s.dataset.record_count > 0;
  $("source-repair-btn").hidden = !hasSource;
  $("source-repair-btn").title = hasSource
    ? "以全部请求记录的独立重聚合结果替换不一致的公开快照"
    : "当前数据集没有请求级来源";
}

// ---------------------------------------------------------------------------
// Initial overview (statistics only)
// ---------------------------------------------------------------------------

const BOUND_LABELS = ["≤ 10 ms", "≤ 30 ms", "≤ 100 ms", "≤ 1000 ms"];
const BUCKET_INTERVALS = ["[0, 10] ms", "(10, 30] ms（整数 11–30）",
  "(30, 100] ms（整数 31–100）", "(100, 1000] ms（整数 101–1000）"];

function renderOverview() {
  const ov = state.session.initial_overview;
  const cards = [
    { k: "请求总数", v: fmtInt(ov.requests), u: "requests" },
    { k: "延迟总量", v: fmtInt(ov.latency_total_ms), u: "ms" },
    { k: "桶边界", v: ov.boundaries_ms.join(" / "), u: "ms" },
    { k: "末位累计", v: fmtInt(ov.cumulative[ov.cumulative.length - 1]), u: "requests" },
  ];
  $("overview-cards").innerHTML = cards.map((c) => `
    <div class="stat-card"><div class="k">${escapeHtml(c.k)}</div>
      <div class="v">${escapeHtml(c.v)}<span class="u">${escapeHtml(c.u)}</span></div></div>`).join("");

  const maxCum = Math.max(...ov.cumulative, 1);
  $("cumulative-chart").innerHTML = ov.cumulative.map((c, i) => `
    <div class="bar-col">
      <span class="bar-val">${fmtInt(c)}</span>
      <div class="bar" style="height:${Math.max(2, (c / maxCum) * 100)}%"></div>
      <span class="bar-label">${BOUND_LABELS[i]}</span>
    </div>`).join("");

  const increments = [];
  let prev = 0;
  ov.cumulative.forEach((c) => { increments.push(c - prev); prev = c; });
  const maxInc = Math.max(...increments.map(Math.abs), 1);
  $("increment-chart").innerHTML = increments.map((d, i) => {
    const neg = d < 0;
    return `<div class="bar-col">
      <span class="bar-val" style="${neg ? "color:#c62828" : ""}">${fmtInt(d)}</span>
      <div class="bar ${neg ? "neg" : "alt"}" style="height:${Math.max(2, (Math.abs(d) / maxInc) * 100)}%"></div>
      <span class="bar-label">桶 ${i + 1}</span>
    </div>`;
  }).join("");

  $("overview-table").querySelector("tbody").innerHTML = ov.boundaries_ms.map((edge, i) => `
    <tr>
      <td class="num">${edge}（${BOUND_LABELS[i]}）</td>
      <td class="num">${fmtInt(ov.cumulative[i])}</td>
      <td class="num" style="${increments[i] < 0 ? "color:#c62828;font-weight:700" : ""}">${fmtInt(increments[i])}</td>
      <td>${BUCKET_INTERVALS[i]}</td>
    </tr>`).join("");
}

// ---------------------------------------------------------------------------
// Steps
// ---------------------------------------------------------------------------

async function runStep() {
  if (state.busy) return;
  const constraints = selectedConstraints();
  if (constraints.length === 0) {
    toast("请至少选择一个统计约束", true);
    return;
  }
  const payload = {
    node: $("node-select").value || null,
    window: $("window-select").value || null,
    constraints,
    hypothesis: $("hypothesis-input").value.trim() || null,
  };
  state.busy = true;
  setBusy($("run-step-btn"), true, "正在筛选与检查…");
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}/step`,
      { method: "POST", body: payload });
    state.session = data.session;
    $("hypothesis-input").value = "";
    renderSteps();
    renderHypotheses();
    const step = data.step;
    toast(step.findings.length ? `步骤 ${step.seq} 完成：发现 ${step.findings.length} 组差异` : `步骤 ${step.seq} 完成：所选约束通过`);
  } catch (err) {
    toast(`筛选检查失败：${err.message}`, true);
  } finally {
    state.busy = false;
    setBusy($("run-step-btn"), false);
  }
}

function statusTag(status) {
  if (status === "pass") return '<span class="tag tag-pass">通过</span>';
  if (status === "fail") return '<span class="tag tag-fail">不通过</span>';
  return '<span class="tag tag-skip">跳过</span>';
}

function renderChecks(evaluation) {
  const rows = evaluation.row_results || [];
  const rowHtml = rows.map((r) => {
    const checks = r.checks.map((c) => `
      <div class="check-row">
        <div class="check-name">${escapeHtml(c.label)} ${statusTag(c.status)}</div>
        <div class="check-detail">
          ${c.message ? `<div class="hint" style="margin:0">${escapeHtml(c.message)}</div>` : ""}
          ${renderFindings(c.findings)}
        </div>
      </div>`).join("");
    return `<div class="check-block">
      <div class="check-row" style="background:#f8fafd">
        <div class="check-identity">${escapeHtml(r.node)} / ${escapeHtml(r.window)}</div>
        <div class="check-detail hint" style="margin:0">
          requests=${r.requests} · latency=${r.latency_total_ms}ms · C=[${r.cumulative.join(", ")}]
        </div>
      </div>
      ${checks}
    </div>`;
  }).join("");

  const aggChecks = (evaluation.aggregate_checks || []).map((c) => `
    <div class="check-row">
      <div class="check-name">聚合 · ${escapeHtml(c.label)} ${statusTag(c.status)}</div>
      <div class="check-detail">${renderFindings(c.findings)}</div>
    </div>`).join("");

  return rowHtml + (aggChecks ? `<div class="check-block">${aggChecks}</div>` : "");
}

function renderFindings(findings) {
  if (!findings || !findings.length) return "";
  return `<div class="findings">${findings.map((f) => {
    const code = f.code ? `<span class="tag tag-fail">${escapeHtml(f.code)}</span> ` : "";
    const detail = { ...f };
    delete detail.code;
    const hasDetail = Object.keys(detail).length > 0;
    return `<div class="finding">${code}${hasDetail ? `<code>${escapeHtml(JSON.stringify(detail))}</code>` : ""}</div>`;
  }).join("")}</div>`;
}

function renderSteps() {
  const list = $("steps-list");
  const steps = state.session.steps || [];
  if (!steps.length) {
    list.innerHTML = `<div class="empty-state">尚未执行筛选。选择节点、窗口与统计约束后点击「执行筛选检查」，每一步的输入指纹、结果与假设都会追加到这里。</div>`;
    return;
  }
  list.innerHTML = steps.map((step) => {
    const sel = step.selection || {};
    const selText = `node=${sel.node || "*"} · window=${sel.window || "*"}`;
    const ip = step.input_version || {};
    const agg = step.result.aggregate || {};
    const findingCount = (step.findings || []).length;
    return `
    <article class="step-card" data-seq="${step.seq}">
      <div class="step-head">
        <div class="step-seq">${step.seq}</div>
        <div>
          <div class="step-title">${escapeHtml(selText)}</div>
          <div class="step-meta">${escapeHtml(step.at)} · 输入指纹 ${shortHash(ip.selected_rows_sha256)} · ${ip.selected_row_count} 行</div>
        </div>
        <div class="chip-row" style="margin-left:auto">
          ${(step.constraints || []).map((c) => `<span class="chip sel">${escapeHtml(c)}</span>`).join("")}
          <span class="chip ${findingCount ? "" : ""}" style="${findingCount ? "background:var(--bad-soft);color:var(--bad);border-color:#f3c2c2" : "background:var(--ok-soft);color:var(--ok);border-color:#bfe3cc"}">
            ${findingCount ? `${findingCount} 组差异` : "全部通过"}
          </span>
        </div>
      </div>
      <div class="step-body">
        <div class="step-agg">聚合：requests=${agg.requests} · latency_total=${agg.latency_total_ms}ms · cumulative=[${(agg.cumulative || []).join(", ")}]</div>
        ${renderChecks(step.result)}
        ${(step.findings || []).length ? `
          <details><summary class="hint" style="cursor:pointer">查看结构化发现 JSON</summary>
          <pre class="json-box">${escapeHtml(JSON.stringify(step.findings, null, 2))}</pre></details>` : ""}
        ${step.hypothesis ? `<div class="hypothesis-box"><b>本轮假设：</b>${escapeHtml(step.hypothesis)}</div>` : ""}
        <form class="hypothesis-inline" data-hyp-form="${step.seq}">
          <input type="text" placeholder="补充 / 修正本步骤假设…" aria-label="补充假设">
          <button class="btn btn-ghost btn-mini" type="submit" style="border-color:var(--line);color:var(--accent)">记录假设</button>
        </form>
      </div>
    </article>`;
  }).join("");
}

async function onStepsListSubmit(event) {
  const form = event.target.closest("form[data-hyp-form]");
  if (!form) return;
  event.preventDefault();
  const seq = Number(form.dataset.hypForm);
  const text = form.querySelector("input").value.trim();
  if (!text) return toast("假设内容为空", true);
  try {
    await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}/hypothesis`,
      { method: "POST", body: { text, seq } });
    const full = await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}`);
    state.session = full.session;
    renderSteps();
    renderHypotheses();
    toast("假设已记入台账");
  } catch (err) {
    toast(`记录假设失败：${err.message}`, true);
  }
}

// ---------------------------------------------------------------------------
// Hypothesis ledger
// ---------------------------------------------------------------------------

function renderHypotheses() {
  const list = $("hypothesis-list");
  const hyps = state.session.hypotheses || [];
  if (!hyps.length) {
    list.innerHTML = `<div class="empty-state">暂无假设。</div>`;
    return;
  }
  const tagClass = { open: "tag-open", confirmed: "tag-confirmed", rejected: "tag-rejected" };
  list.innerHTML = hyps.map((h) => `
    <div class="hyp-item">
      <span class="tag ${tagClass[h.status] || "tag-open"}">${escapeHtml(h.status)}</span>
      <div class="hyp-text">${escapeHtml(h.text)}</div>
      <div class="hyp-meta">${escapeHtml(h.id)}${h.seq ? ` · 步骤 ${h.seq}` : ""} · ${escapeHtml(h.created_at)}</div>
      <div class="hyp-btns">
        <button class="btn btn-mini btn-secondary" data-hyp-status="${escapeHtml(h.id)}" data-status="confirmed">证实</button>
        <button class="btn btn-mini" data-hyp-status="${escapeHtml(h.id)}" data-status="rejected"
          style="background:var(--bad-soft);color:var(--bad)">证伪</button>
      </div>
    </div>`).join("");
}

async function onHypothesisListClick(event) {
  const btn = event.target.closest("[data-hyp-status]");
  if (!btn) return;
  try {
    await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}/hypothesis-status`,
      { method: "POST", body: { hypothesis_id: btn.dataset.hypStatus, status: btn.dataset.status } });
    const full = await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}`);
    state.session = full.session;
    renderHypotheses();
    toast(`假设已标记为 ${btn.dataset.status}`);
  } catch (err) {
    toast(`更新假设失败：${err.message}`, true);
  }
}

// ---------------------------------------------------------------------------
// Correction & unified verification
// ---------------------------------------------------------------------------

async function runCorrection(mode) {
  const btn = mode === "source" ? $("source-repair-btn") : $("constraint-repair-btn");
  setBusy(btn, true, "生成并校验修正…");
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}/correction`,
      { method: "POST", body: { mode } });
    state.session = data.session;
    renderCorrection();
    renderSteps();
    toast(data.correction.verification.accepted ? "修正通过统一校验" : "修正未通过统一校验",
      !data.correction.verification.accepted);
  } catch (err) {
    toast(`修正失败：${err.message}`, true);
  } finally {
    setBusy(btn, false);
  }
}

async function runManualCorrection() {
  let replacements;
  try {
    replacements = JSON.parse($("correction-json").value);
    if (!Array.isArray(replacements)) throw new Error("replacements 必须是数组");
  } catch (err) {
    return toast(`replacements JSON 无效：${err.message}`, true);
  }
  const reason = $("correction-reason").value.trim();
  if (!reason) return toast("请填写修正理由 reason", true);
  const btn = $("manual-correction-btn");
  setBusy(btn, true, "校验手动修正…");
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}/correction`,
      { method: "POST", body: { mode: "manual", replacements, reason } });
    state.session = data.session;
    renderCorrection();
    renderSteps();
    toast(data.correction.verification.accepted ? "手动修正通过统一校验" : "手动修正未通过统一校验",
      !data.correction.verification.accepted);
  } catch (err) {
    toast(`提交修正失败：${err.message}`, true);
  } finally {
    setBusy(btn, false);
  }
}

function renderCorrection() {
  const box = $("correction-result");
  const corr = state.session.correction;
  if (!corr) {
    box.innerHTML = `<div class="empty-state">尚未提交修正。可让系统按证据策略生成，或在上方粘贴 replacements。</div>`;
    return;
  }
  const v = corr.verification;
  const ca = v.corrected_aggregate || {};
  const bannerClass = v.accepted ? "ok" : "bad";
  box.innerHTML = `
    <div class="result-banner ${bannerClass}">
      <h3>${v.accepted ? "✓ 修正被接受：请求数 / 延迟总量 / 累计桶同时一致" : "✗ 修正未通过统一校验"}</h3>
      <div class="verdict-grid">
        <div class="verdict">身份与顺序保持<b>${v.identity_preserved ? "是" : "否"}</b></div>
        <div class="verdict">结构与三量约束<b>${v.structural_constraints_passed ? "通过" : "未通过"}</b></div>
        <div class="verdict">请求来源逐字段一致<b>${state.session.dataset.record_count > 0 ? (v.source_exact_match ? "是" : "否") : "无来源"}</b></div>
        <div class="verdict">策略<b style="font-size:13px">${escapeHtml(corr.strategy)}</b></div>
      </div>
      <div class="step-agg">修正后总览：requests=${ca.requests} · latency_total=${ca.latency_total_ms}ms · cumulative=[${(ca.cumulative || []).join(", ")}]</div>
      <p style="margin:8px 0 0;font-size:12.5px"><b>理由：</b>${escapeHtml(corr.reason)}</p>
      ${v.source && v.source.mismatched_identities && v.source.mismatched_identities.length ?
        `<div class="finding" style="margin-top:8px"><code>来源仍不一致：${escapeHtml(JSON.stringify(v.source.mismatched_identities))}</code></div>` : ""}
      <details style="margin-top:10px"><summary class="hint" style="cursor:pointer">查看 replacements 与完整校验 JSON</summary>
        <pre class="json-box">${escapeHtml(JSON.stringify(corr, null, 2))}</pre></details>
    </div>`;
}

// ---------------------------------------------------------------------------
// Evidence bundle
// ---------------------------------------------------------------------------

async function buildEvidence() {
  const btn = $("build-evidence-btn");
  setBusy(btn, true, "生成证据包…");
  try {
    const withPerf = $("evidence-with-perf").checked;
    const data = await api(`/api/sessions/${encodeURIComponent(state.session.session_id)}/evidence`,
      { method: "POST", body: { with_performance: withPerf, scale: Number($("perf-scale").value) || 1000, runs: Number($("perf-runs").value) || 7 } });
    state.session = data.session;
    renderEvidence();
    toast(`证据包 ${data.evidence.evidence_id} 已生成（${data.evidence.outcome}）`);
  } catch (err) {
    toast(`生成证据失败：${err.message}`, true);
  } finally {
    setBusy(btn, false);
  }
}

function downloadJson(filename, object) {
  const blob = new Blob([JSON.stringify(object, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function renderEvidence() {
  const box = $("evidence-result");
  const ev = state.session.evidence;
  if (!ev) {
    box.innerHTML = "";
    return;
  }
  const corr = ev.correction;
  box.innerHTML = `
    <div class="result-banner ${ev.outcome === "reproduced_and_corrected" ? "ok" : ""}"
         style="${ev.outcome === "reproduced_and_corrected" ? "" : "background:#f1f4fa;border-color:var(--line)"}">
      <h3>证据包 ${escapeHtml(ev.evidence_id)} · ${escapeHtml(ev.outcome)}</h3>
      <p style="margin:4px 0;font-size:12.5px">${escapeHtml(ev.title)}</p>
      <div class="verdict-grid">
        <div class="verdict">确认异常条目<b>${ev.confirmed_anomalies.length}</b></div>
        <div class="verdict">筛选步骤<b>${ev.steps.length}</b></div>
        <div class="verdict">假设条目<b>${ev.hypotheses.length}</b></div>
        <div class="verdict">修正接受<b>${corr ? (corr.accepted ? "是" : "否") : "未提交"}</b></div>
      </div>
      <details><summary class="hint" style="cursor:pointer">复现命令与输入版本</summary>
        <pre class="json-box">${escapeHtml(JSON.stringify({ reproduction: ev.reproduction, dataset: ev.dataset }, null, 2))}</pre></details>
      <details><summary class="hint" style="cursor:pointer">确认的异常清单</summary>
        <pre class="json-box">${escapeHtml(JSON.stringify(ev.confirmed_anomalies, null, 2))}</pre></details>
      <div class="evidence-actions">
        <button class="btn btn-primary btn-mini" type="button" id="download-evidence-btn">下载 evidence JSON</button>
        <button class="btn btn-secondary btn-mini" type="button" id="download-session-btn">下载 session 台账 JSON</button>
      </div>
    </div>`;
  $("download-evidence-btn").addEventListener("click", () =>
    downloadJson(`${ev.evidence_id}.json`, ev));
  $("download-session-btn").addEventListener("click", () =>
    downloadJson(`${state.session.session_id}-session.json`, state.session));
}

// ---------------------------------------------------------------------------
// Performance comparison
// ---------------------------------------------------------------------------

function renderPerformancePlaceholder() {
  $("performance-result").innerHTML =
    `<div class="empty-state">运行左侧「诊断路径 vs 完整请求重聚合」后在此展示对照。</div>`;
}

async function runPerformance() {
  const btn = $("run-perf-btn");
  const scale = Math.max(1, Number($("perf-scale").value) || 1000);
  const runs = Math.max(1, Number($("perf-runs").value) || 7);
  setBusy(btn, true, `基准测量中（${scale * 57} 请求）…`);
  try {
    const perf = await api(`/api/performance?scale=${encodeURIComponent(scale)}&runs=${encodeURIComponent(runs)}`);
    renderPerformance(perf);
    toast("性能对照完成");
  } catch (err) {
    toast(`性能测量失败：${err.message}`, true);
  } finally {
    setBusy(btn, false);
  }
}

function renderPerformance(perf) {
  const wl = perf.workloads;
  const ref = wl.full_request_reaggregation;
  const order = ["full_request_reaggregation", "evidence_reconcile",
    "interactive_overview", "interactive_drill", "full_constraint_audit"];
  const rows = order.map((key) => {
    const w = wl[key];
    const ratio = w.median_ms / ref.median_ms;
    const peakRatio = w.peak_traced_bytes / ref.peak_traced_bytes;
    const barWidth = Math.max(3, Math.min(100, ratio * 100));
    const isRef = key === "full_request_reaggregation";
    return `<tr>
      <td>${escapeHtml(w.description)}${isRef ? ' <span class="tag tag-pass">参考</span>' : ""}</td>
      <td>${fmtMs(w.median_ms)}</td>
      <td>${fmtInt(w.peak_traced_bytes)}</td>
      <td><span class="ratio-bar ${isRef ? "ref" : ""}"><span style="width:${barWidth}%"></span></span>
        ${ratio.toFixed(4)}x</td>
      <td>${peakRatio.toFixed(4)}x</td>
    </tr>`;
  }).join("");
  const c = perf.comparison;
  const ratioCell = (v) => v == null ? "—" : v.toFixed(4) + "x";
  $("performance-result").innerHTML = `
    <p class="hint" style="margin:0 0 8px">语料：${fmtInt(perf.corpus.request_records)} 条请求 /
      ${fmtInt(perf.corpus.published_reports)} 份上报（scale=${perf.corpus.scale}，runs=${perf.methodology.runs}，
      中位取 runs[1:]，峰值为 tracemalloc 跟踪峰值）。</p>
    <table class="perf-table">
      <thead><tr><th>工作负载（诊断阶段）</th><th>中位耗时 ms</th><th>峰值字节</th><th>耗时 / 完整重聚合</th><th>峰值比</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <div class="verdict-grid" style="margin-top:10px">
      <div class="verdict">初始总览耗时比<b>${ratioCell(c.interactive_overview_ms_vs_reference_ratio)}</b></div>
      <div class="verdict">单窗口下钻耗时比<b>${ratioCell(c.interactive_drill_ms_vs_reference_ratio)}</b></div>
      <div class="verdict">全量逐行审计耗时比<b>${ratioCell(c.full_audit_ms_vs_reference_ratio)}</b></div>
      <div class="verdict">下钻峰值比<b>${ratioCell(c.interactive_drill_peak_vs_reference_ratio)}</b></div>
    </div>
    <p class="hint">${escapeHtml(perf.interpretation)}</p>
    <pre class="json-box">${escapeHtml(JSON.stringify({ corpus: perf.corpus, comparison: perf.comparison }, null, 2))}</pre>`;
}

document.addEventListener("DOMContentLoaded", init);
