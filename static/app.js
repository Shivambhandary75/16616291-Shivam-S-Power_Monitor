/* Unit-2 CNC Power Monitor — vanilla JS dashboard */
const state = { token: localStorage.getItem("pm_token") || null, user: null };
const ACK_ROLES = ["supervisor", "maintenance", "it_admin"];
const ADMIN_ROLES = ["maintenance", "it_admin"];
const ROLE_INFO = {
  supervisor: { label: "Supervisor", desc: "Live plant, alerts (acknowledge + RCA) and shift/week reports." },
  maintenance: { label: "Maintenance", desc: "Everything in Supervisor, plus corrections and meter mappings." },
  manager: { label: "Manager", desc: "Read-only shift and weekly reports; no alert acknowledgement or admin tabs." },
  it_admin: { label: "IT Admin", desc: "Full access including corrections and meter mappings." },
};
const ROLE_TABS = {
  supervisor: ["live", "shift", "week"],
  maintenance: ["live", "shift", "week", "admin"],
  manager: ["shift", "week"],
  it_admin: ["live", "shift", "week", "admin"],
};
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function fmt(n, digits = 2) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  return Number(n).toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function istTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", hour12: false });
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.token) headers.Authorization = "Bearer " + state.token;
  const res = await fetch(path, { ...options, headers });
  let body = null;
  try { body = await res.json(); } catch (_) {}
  if (res.status === 401) {
    logoutLocal();
    throw new Error((body && body.error) || "login required");
  }
  if (!res.ok) throw new Error((body && body.error) || `HTTP ${res.status}`);
  return body;
}

function logoutLocal() {
  state.token = null; state.user = null;
  localStorage.removeItem("pm_token");
  $("#app").classList.add("hidden");
  $("#userBox").classList.add("hidden");
  $("#loginCard").classList.remove("hidden");
  // Clear rendered panels so the next role never sees stale content.
  ["#machineGrid", "#alertsList", "#shiftReport", "#weekReport",
   "#correctionsList", "#mappingsList", "#corrMsg", "#mapMsg"].forEach((sel) => {
    const el = $(sel);
    if (el) el.innerHTML = "";
  });
}

async function activateTab(name) {
  const allowed = ROLE_TABS[state.user && state.user.role] || ["live"];
  if (!allowed.includes(name)) return;
  if (name === "admin" && !ADMIN_ROLES.includes(state.user.role)) return;
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  ["live", "shift", "week", "admin"].forEach((n) =>
    $("#tab-" + n).classList.toggle("hidden", n !== name));
  if (name === "shift" && !$("#shiftReport").innerHTML) await loadShiftReport();
  if (name === "week" && !$("#weekReport").innerHTML) await loadWeekReport();
  if (name === "admin") await Promise.all([loadCorrections(), loadMappings()]);
}

async function afterLogin(user) {
  state.user = user;
  $("#loginCard").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#userBox").classList.remove("hidden");
  const info = ROLE_INFO[user.role] || { label: user.role, desc: "" };
  const allowedTabs = ROLE_TABS[user.role] || ["live"];
  $("#userLabel").textContent = `${user.name} · ${info.label}`;
  $("#roleBanner").innerHTML = `<strong>${esc(user.name)}</strong> <span class="badge">${esc(info.label)}</span> — ${esc(info.desc)} <span class="role-tabs">Tabs: ${allowedTabs.map((t) => esc(t)).join(" · ")}</span>`;
  $$(".tab").forEach((t) => t.classList.toggle("hidden", !allowedTabs.includes(t.dataset.tab)));
  const isAdmin = ADMIN_ROLES.includes(user.role);
  $("#correctionForm").style.display = isAdmin ? "flex" : "none";
  $("#mappingForm").style.display = isAdmin ? "flex" : "none";
  populateMachineSelects();
  if (allowedTabs.includes("live")) await Promise.all([loadOverview(), loadAlerts()]);
  if (isAdmin) await Promise.all([loadCorrections(), loadMappings()]);
  await activateTab(allowedTabs.includes("live") ? "live" : allowedTabs[0]);
}

function renderMachines(data) {
  const grid = $("#machineGrid");
  grid.innerHTML = (data.machines || []).map((m) => {
    const cls = ["cutting", "idle", "off"].includes(m.state) ? m.state : "unknown";
    const kw = m.kw === null ? "—" : `${fmt(m.kw, 2)} kW`;
    return `<div class="machine-card ${cls}">
      <div class="top">
        <span class="machine-id">${esc(m.machine_id)}</span>
        <span class="pill ${cls}">${esc(m.state)}</span>
      </div>
      <div class="machine-meta"><span class="cell-tag">${esc(m.cell)}</span> · ${esc(m.machine_type)} · max ${fmt(m.rated_max_kw, 1)} kW</div>
      <div class="machine-kw">${kw}</div>
      <div class="machine-meta">${m.last_meter_id ? esc(m.last_meter_id) + " · " : ""}${m.last_ts_utc ? esc(istTime(m.last_ts_utc)) + " IST" : "no data"}</div>
      <div>
        ${m.overload ? '<span class="pill overload">overload reading</span>' : ""}
        ${m.open_alerts ? `<span class="pill idle">${m.open_alerts} open alert${m.open_alerts > 1 ? "s" : ""}</span>` : ""}
      </div>
    </div>`;
  }).join("");
}

async function loadOverview() {
  const data = await api("/api/overview");
  renderMachines(data);
}

async function loadAlerts() {
  const showAll = $("#showAllAlerts").checked;
  const data = await api("/api/alerts?status=" + (showAll ? "all" : "open"));
  const box = $("#alertsList");
  if (!data.alerts.length) {
    box.innerHTML = `<p class="muted">No ${showAll ? "" : "open "}alerts.</p>`;
    return;
  }
  const canAck = state.user && ACK_ROLES.includes(state.user.role);
  box.innerHTML = data.alerts.map((a) => {
    const acked = !!a.ack_by;
    const details = a.details || {};
    return `<div class="alert-item ${acked ? "acknowledged" : ""}">
      <div class="alert-head">
        <div>
          <span class="pill ${a.severity === "critical" ? "fault" : "idle"}">${esc(a.alert_type)}</span>
          <strong>${esc(a.machine_id || a.meter_id || "Plant")}</strong>
          <span class="muted small">${esc(istTime(a.started_at_utc))} IST</span>
        </div>
        <span class="pill ${acked ? "cutting" : "off"}">${acked ? "acknowledged" : a.status}</span>
      </div>
      <div class="alert-message">${esc(a.message)}</div>
      ${Object.keys(details).length ? `<div class="muted small">${esc(JSON.stringify(details))}</div>` : ""}
      ${acked ? `<div class="alert-note">RCA by ${esc(a.ack_by_name || a.ack_by)} at ${esc(istTime(a.ack_at))} IST: ${esc(a.rca_note)}</div>` : ""}
      ${!acked && canAck ? `<form class="ack-form" data-alert-id="${a.id}">
        <input type="text" placeholder="RCA note, e.g. operator left coolant pump on during tea break" required />
        <button class="btn primary" type="submit">Acknowledge + Save RCA</button>
      </form>` : ""}
      ${!acked && !canAck ? `<div class="muted small">Only supervisors, maintenance or IT admin can acknowledge.</div>` : ""}
    </div>`;
  }).join("");
  $$(".ack-form").forEach((form) => {
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const input = form.querySelector("input");
      const note = input.value.trim();
      if (!note) return;
      try {
        await api(`/api/alerts/${form.dataset.alertId}/ack`, {
          method: "POST", body: JSON.stringify({ rca_note: note }),
        });
        await Promise.all([loadAlerts(), loadOverview()]);
      } catch (err) { alert(err.message); }
    });
  });
}

function statGrid(s) {
  return `<div class="stat-grid">
    <div class="stat"><div class="label">Total energy</div><div class="value">${fmt(s.total_kwh)} kWh</div></div>
    <div class="stat"><div class="label">Energy cost</div><div class="value">₹${fmt(s.total_cost)}</div></div>
    <div class="stat"><div class="label">Idle waste</div><div class="value">${fmt(s.idle_kwh)} kWh</div></div>
    <div class="stat"><div class="label">Idle cost</div><div class="value">₹${fmt(s.idle_cost)}</div></div>
    <div class="stat"><div class="label">Peak valid kW</div><div class="value">${fmt(s.peak_kw)} kW</div></div>
    <div class="stat"><div class="label">Fault packets</div><div class="value">${s.fault_count}</div></div>
  </div>
  <p class="muted small">Raw derived: ${fmt(s.raw_kwh)} kWh / ₹${fmt(s.raw_cost)} · Manual adjustments: ${fmt(s.adjustment_kwh)} kWh / ₹${fmt(s.adjustment_cost)}</p>`;
}

function tariffsTable(t) {
  return `<div class="table-wrap"><table>
    <thead><tr><th>Tariff (IST)</th><th class="num">kWh</th><th class="num">Cost ₹</th></tr></thead>
    <tbody>
      <tr><td>Peak 18:00–22:00 (₹10.50)</td><td class="num">${fmt(t.peak.kwh, 3)}</td><td class="num">${fmt(t.peak.cost)}</td></tr>
      <tr><td>Normal 06:00–18:00 (₹8.00)</td><td class="num">${fmt(t.normal.kwh, 3)}</td><td class="num">${fmt(t.normal.cost)}</td></tr>
      <tr><td>Off-Peak 22:00–06:00 (₹6.00)</td><td class="num">${fmt(t.offpeak.kwh, 3)}</td><td class="num">${fmt(t.offpeak.cost)}</td></tr>
    </tbody></table></div>`;
}

function cellsTable(cells) {
  const rows = Object.values(cells).map((c) => `<tr>
    <td>${esc(c.cell)}</td><td>${esc(c.machines.join(", "))}</td>
    <td class="num">${fmt(c.total_kwh, 3)}</td><td class="num">${fmt(c.total_cost)}</td>
    <td class="num">${fmt(c.idle_kwh, 3)}</td><td class="num">${fmt(c.idle_cost)}</td>
    <td class="num">${fmt(c.peak_kw)}</td><td class="num">${c.fault_count}</td></tr>`).join("");
  return `<div class="table-wrap"><table>
    <thead><tr><th>Cell</th><th>Machines</th><th class="num">Total kWh</th><th class="num">Cost ₹</th>
    <th class="num">Idle kWh</th><th class="num">Idle ₹</th><th class="num">Peak kW</th><th class="num">Faults</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

function top3Table(top3) {
  if (!top3.length) return `<p class="muted">No data.</p>`;
  return `<div class="table-wrap"><table>
    <thead><tr><th>#</th><th>Machine</th><th>Cell</th><th class="num">Idle kWh</th><th class="num">Idle ₹</th>
    <th class="num">Total kWh</th><th class="num">Total ₹</th></tr></thead>
    <tbody>${top3.map((m) => `<tr>
      <td>${m.rank}</td><td><strong>${esc(m.machine_id)}</strong></td><td>${esc(m.cell)}</td>
      <td class="num">${fmt(m.idle_kwh, 3)}</td><td class="num">${fmt(m.idle_cost)}</td>
      <td class="num">${fmt(m.total_kwh, 3)}</td><td class="num">${fmt(m.total_cost)}</td></tr>`).join("")}
    </tbody></table></div>`;
}

function machinesTable(machines) {
  return `<div class="table-wrap"><table>
    <thead><tr><th>Machine</th><th>Cell</th><th class="num">Raw kWh</th><th class="num">Adj kWh</th>
    <th class="num">Total kWh</th><th class="num">Cost ₹</th><th class="num">Idle kWh</th>
    <th class="num">Idle ₹</th><th class="num">Peak kW</th><th class="num">Faults</th></tr></thead>
    <tbody>${machines.map((m) => `<tr>
      <td><strong>${esc(m.machine_id)}</strong> <span class="muted small">${esc(m.machine_type)}</span></td>
      <td>${esc(m.cell)}</td><td class="num">${fmt(m.raw_kwh, 3)}</td>
      <td class="num">${fmt(m.adjustment_kwh, 3)}</td>
      <td class="num">${fmt(m.total_kwh, 3)}</td>
      <td class="num">${fmt(m.total_cost)}</td>
      <td class="num">${fmt(m.idle_kwh, 3)}</td><td class="num">${fmt(m.idle_cost)}</td>
      <td class="num">${fmt(m.peak_kw)}</td><td class="num">${m.fault_count}</td></tr>`).join("")}
    </tbody></table></div>`;
}

async function loadShiftReport() {
  const date = $("#shiftDate").value;
  const shift = $("#shiftSelect").value;
  const box = $("#shiftReport");
  box.innerHTML = `<p class="muted">Loading...</p>`;
  try {
    const r = await api(`/api/reports/shift?date=${encodeURIComponent(date)}&shift=${shift}`);
    const faultMeterText = Object.keys(r.faults_by_meter || {}).length
      ? Object.entries(r.faults_by_meter).map(([k, v]) => `${esc(k)}: ${v}`).join(", ") : "none";
    const corrRows = (r.corrections || []).map((c) => `<tr>
      <td>${esc(c.machine_id)}</td><td>${esc(c.shift_date)} ${esc(c.shift_code)}</td>
      <td class="num">${fmt(c.delta_kwh, 3)}</td><td class="num">₹${fmt(c.delta_cost)}</td>
      <td>${esc(c.reason)}</td><td>${esc(c.created_by)}</td></tr>`).join("");
    box.innerHTML = `<div class="card">
      <h2>Shift ${esc(r.shift_code)} · ${esc(r.shift_date)} (IST)</h2>
      <p class="muted small">Meter faults by meter: ${faultMeterText}</p>
      ${statGrid(r.summary)}
      <h3>Time-of-Day tariff split</h3>
      ${tariffsTable(r.summary.tariffs)}
    </div>
    <div class="card"><h2>Per-cell numbers</h2>${cellsTable(r.cells)}</div>
    <div class="card"><h2>Top 3 energy-wasting machines (by idle cost)</h2>${top3Table(r.top3)}</div>
    <div class="card"><h2>Per-machine detail</h2>${machinesTable(r.machines)}
      <p class="muted small">Idle waste is priced at each segment's ToD tariff. Adjusted kWh/cost come from the manual ledger.</p>
    </div>
    <div class="card"><h2>Corrections applied to this shift</h2>
      ${corrRows ? `<div class="table-wrap"><table><thead><tr><th>Machine</th><th>Shift</th><th class="num">Δ kWh</th><th class="num">Δ ₹</th><th>Reason</th><th>By</th></tr></thead><tbody>${corrRows}</tbody></table></div>` : '<p class="muted">No manual corrections for this shift.</p>'}
    </div>`;
  } catch (err) {
    box.innerHTML = `<div class="card error">${esc(err.message)}</div>`;
  }
}

async function loadWeekReport() {
  const start = $("#weekStart").value;
  const box = $("#weekReport");
  box.innerHTML = `<p class="muted">Loading...</p>`;
  try {
    const r = await api(`/api/reports/week?start=${encodeURIComponent(start)}`);
    const bucketRows = Object.values(r.buckets || {}).map((b) => {
      const top = (b.top3 || [])[0];
      return `<tr>
        <td>${esc(b.shift_date)} ${esc(b.shift_code)}</td>
        <td class="num">${fmt(b.summary.total_kwh)}</td>
        <td class="num">${fmt(b.summary.total_cost)}</td>
        <td class="num">${fmt(b.summary.idle_kwh)}</td>
        <td class="num">${fmt(b.summary.idle_cost)}</td>
        <td>${top ? `${esc(top.machine_id)} (₹${fmt(top.idle_cost)})` : "—"}</td>
      </tr>`;
    }).join("");
    box.innerHTML = `<div class="card">
      <h2>Week ${esc(r.start_date)} → ${esc(r.end_date)}</h2>
      ${statGrid(r.summary)}
      <h3>Weekly top 3 energy-wasting machines (by idle cost)</h3>
      ${top3Table(r.top3)}
    </div>
    <div class="card">
      <h2>Per-cell totals (week)</h2>
      ${cellsTable(r.cells)}
    </div>
    <div class="card">
      <h2>Per-shift breakdown</h2>
      <div class="table-wrap"><table>
        <thead><tr><th>Shift</th><th class="num">Total kWh</th><th class="num">Cost ₹</th>
        <th class="num">Idle kWh</th><th class="num">Idle ₹</th><th>Top waste machine</th></tr></thead>
        <tbody>${bucketRows}</tbody></table></div>
    </div>`;
  } catch (err) {
    box.innerHTML = `<div class="card error">${esc(err.message)}</div>`;
  }
}

function populateMachineSelects() {
  const opts = Array.from({ length: 12 }, (_, i) => {
    const id = "M" + String(i + 1).padStart(2, "0");
    return `<option value="${id}">${id}</option>`;
  }).join("");
  const c = $("#corrMachine"); if (c) c.innerHTML = opts;
  const m = $("#mapMachine"); if (m) m.innerHTML = opts;
}

async function loadCorrections() {
  const data = await api("/api/corrections");
  const rows = data.corrections.map((c) => `<tr>
    <td>#${c.id}</td><td>${esc(c.machine_id)}</td><td>${esc(c.shift_date)} ${esc(c.shift_code)}</td>
    <td class="num">${fmt(c.delta_kwh, 3)}</td><td class="num">₹${fmt(c.delta_cost)}</td>
    <td>${esc(c.reason)}</td><td>${esc(c.created_by_name || c.created_by)}</td><td class="small">${esc(istTime(c.created_at))}</td></tr>`).join("");
  $("#correctionsList").innerHTML = rows
    ? `<div class="table-wrap"><table><thead><tr><th>ID</th><th>Machine</th><th>Shift</th><th class="num">Δ kWh</th><th class="num">Δ ₹</th><th>Reason</th><th>By</th><th>At (IST)</th></tr></thead><tbody>${rows}</tbody></table></div>`
    : `<p class="muted">No corrections yet.</p>`;
}

async function loadMappings() {
  const data = await api("/api/meter-assignments");
  const rows = data.assignments.map((a) => `<tr>
    <td>#${a.id}</td><td>${esc(a.meter_id)}</td><td>${esc(a.machine_id)}</td>
    <td class="small">${esc(istTime(a.valid_from_utc))}</td>
    <td class="small">${a.valid_to_utc ? esc(istTime(a.valid_to_utc)) : "open"}</td>
    <td class="num">${fmt(a.ct_ratio, 2)}</td><td>${esc(a.note || "")}</td><td>${esc(a.created_by || "")}</td></tr>`).join("");
  $("#mappingsList").innerHTML = `<div class="table-wrap"><table>
    <thead><tr><th>ID</th><th>Meter</th><th>Machine</th><th>From (IST)</th><th>To (IST)</th><th class="num">CT ratio</th><th>Note</th><th>By</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

function bindEvents() {
  $("#loginForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("#loginError").textContent = "";
    try {
      const res = await api("/api/login", {
        method: "POST", body: JSON.stringify({ pin: $("#pinInput").value }),
      });
      state.token = res.token;
      localStorage.setItem("pm_token", res.token);
      $("#pinInput").value = "";
      await afterLogin(res.user);
    } catch (err) {
      $("#loginError").textContent = err.message;
    }
  });
  $("#logoutBtn").addEventListener("click", async () => {
    try { await api("/api/logout", { method: "POST", body: "{}" }); } catch (_) {}
    logoutLocal();
  });
  $("#refreshBtn").addEventListener("click", async () => {
    await Promise.all([loadOverview(), loadAlerts()]);
  });
  $("#showAllAlerts").addEventListener("change", loadAlerts);
  $("#loadShiftBtn").addEventListener("click", loadShiftReport);
  $("#loadWeekBtn").addEventListener("click", loadWeekReport);
  $$(".tab").forEach((tab) => tab.addEventListener("click", async () => {
    await activateTab(tab.dataset.tab);
  }));
  $("#correctionForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("#corrMsg").textContent = "";
    try {
      await api("/api/corrections", {
        method: "POST",
        body: JSON.stringify({
          machine_id: $("#corrMachine").value,
          shift_date: $("#corrDate").value,
          shift_code: $("#corrShift").value,
          delta_kwh: Number($("#corrKwh").value),
          delta_cost: Number($("#corrCost").value),
          reason: $("#corrReason").value.trim(),
        }),
      });
      $("#corrKwh").value = ""; $("#corrCost").value = ""; $("#corrReason").value = "";
      $("#corrMsg").innerHTML = '<span class="ok">Correction saved.</span>';
      await loadCorrections();
    } catch (err) { $("#corrMsg").innerHTML = `<span class="error">${esc(err.message)}</span>`; }
  });
  $("#mappingForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    $("#mapMsg").textContent = "";
    try {
      await api("/api/meter-assignments", {
        method: "POST",
        body: JSON.stringify({
          meter_id: $("#mapMeter").value.trim(),
          machine_id: $("#mapMachine").value,
          valid_from: $("#mapFrom").value.trim(),
          valid_to: $("#mapTo").value.trim() || null,
          ct_ratio: Number($("#mapRatio").value),
          note: $("#mapNote").value.trim() || null,
        }),
      });
      $("#mapMsg").innerHTML = '<span class="ok">Mapping saved.</span>';
      await loadMappings();
    } catch (err) { $("#mapMsg").innerHTML = `<span class="error">${esc(err.message)}</span>`; }
  });
}

async function boot() {
  bindEvents();
  if (state.token) {
    try {
      const me = await api("/api/me");
      await afterLogin(me.user);
    } catch (_) {
      logoutLocal();
    }
  }
}
boot();
