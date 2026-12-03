(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem("pharmatrace_token") || "", recalls: [], selected: null };
  const labels = { critical: "بحرانی", high: "زیاد", medium: "متوسط", low: "کم", open: "فعال", closed: "بسته", acknowledged: "تأیید دریافت", unable_to_contact: "عدم دسترسی", no_stock: "موجودی ندارد", quarantined: "قرنطینه شده", return_initiated: "مرجوعی آغاز شده", reported_destroyed: "امحای گزارش‌شده" };
  const number = (v) => Number(v || 0).toLocaleString("fa-IR");
  const el = (tag, cls, value) => { const node = document.createElement(tag); if (cls) node.className = cls; if (value !== undefined) node.textContent = value; return node; };
  async function api(path, options = {}) {
    const response = await fetch(path, { ...options, headers: { ...(options.headers || {}), ...(state.token ? { Authorization: "Bearer " + state.token } : {}) } });
    if (!response.ok) {
      let message = "خطا در دریافت اطلاعات";
      try { const data = await response.json(); message = data.detail || message; } catch (_) {}
      if (response.status === 401 || response.status === 403) throw new Error("دسترسی رد شد یا نشست شما منقضی شده است. دوباره وارد شوید.");
      throw new Error(message);
    }
    return response;
  }
  function showError(message) { $("error-banner").textContent = message; $("error-banner").hidden = !message; }
  function setAuthenticated(on) {
    $("login-panel").hidden = on; $("dashboard").hidden = !on;
    $("refresh").disabled = !on; $("logout").hidden = !on;
    $("connection-label").textContent = on ? "اتصال امن سازمانی" : "اتصال برقرار نشده";
  }
  async function login(event) {
    event.preventDefault(); $("login-error").textContent = "";
    const formElement = event.currentTarget;\n    const form = new FormData(formElement);
    const payload = { org_id: String(form.get("org_id")).trim(), username: String(form.get("username")).trim(), password: String(form.get("password")) };
    try {
      const response = await fetch("/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "اطلاعات ورود صحیح نیست.");
      state.token = data.access_token; sessionStorage.setItem("pharmatrace_token", state.token);
      setAuthenticated(true); await loadDashboard();
    } catch (error) { $("login-error").textContent = error.message; }
    finally { const password = formElement.elements.password; if (password) password.value = ""; }
  }
  function pill(value) {
    const key = String(value || "").toLowerCase();
    return el("span", "pill " + (["critical","high","medium","low","open","closed"].includes(key) ? key : ""), labels[key] || value || "بدون پاسخ");
  }
  function renderRows() {
    const query = $("search").value.trim().toLocaleLowerCase();
    const status = $("status-filter").value;
    const severity = $("severity-filter").value;
    const rows = state.recalls.filter(r => (!status || (status === "open" ? !["closed","completed","resolved"].includes(String(r.status).toLowerCase()) : ["closed","completed","resolved"].includes(String(r.status).toLowerCase()))) && (!severity || r.severity === severity) && (!query || (r.recall_id + " " + r.reason).toLocaleLowerCase().includes(query)));
    const body = $("recall-rows"); body.replaceChildren();
    if (!rows.length) { const tr = el("tr"); const td = el("td","empty","موردی با این فیلتر پیدا نشد."); td.colSpan = 8; tr.append(td); body.append(tr); return; }
    rows.forEach(r => {
      const tr = el("tr"); tr.tabIndex = 0; tr.setAttribute("role","button"); tr.setAttribute("aria-label","مشاهده فراخوان " + r.recall_id);
      const identity = el("td"); identity.append(el("strong","",r.recall_id),el("small","",r.reason));
      const severityCell = el("td"); severityCell.append(pill(r.severity));
      const statusCell = el("td"); statusCell.append(pill(["closed","completed","resolved"].includes(String(r.status).toLowerCase()) ? "closed" : "open"));
      const cells = [identity,severityCell,statusCell,el("td","",number(r.batches_count)),el("td","",number(r.affected_customer_batches)),el("td","",number(r.pending_customer_batches)),el("td","coverage",r.response_coverage_percent == null ? "—" : number(r.response_coverage_percent) + "٪")];
      cells.forEach(td => tr.append(td));
      const action = el("td"); action.append(el("span","pill low","جزئیات ↗")); tr.append(action);
      tr.addEventListener("click", () => loadDetail(r.recall_id));
      tr.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); loadDetail(r.recall_id); } });
      body.append(tr);
    });
  }
  async function loadDashboard() {
    showError(""); $("refresh").disabled = true;
    try {
      const response = await api("/business/quality/command-center");
      const data = await response.json(); const t = data.totals || {};
      $("open-recalls").textContent = number(t.recalls_open);
      $("critical-recalls").textContent = number(t.critical_open);
      $("affected-pairs").textContent = number(t.affected_customer_batches);
      $("pending-pairs").textContent = number(t.pending_customer_batches);
      $("coverage").textContent = t.coverage_percent == null ? "—" : number(t.coverage_percent) + "٪";
      state.recalls = data.recalls || []; renderRows();
      $("updated-at").textContent = new Date().toLocaleString("fa-IR");
      $("connection-label").textContent = "داده‌ها به‌روز";
      if (state.selected) await loadDetail(state.selected, false);
    } catch (error) {
      showError(error.message);
      if (error.message.includes("دوباره وارد شوید")) logout();
    } finally { $("refresh").disabled = false; }
  }
  async function loadDetail(id, scroll = true) {
    try {
      const response = await api("/business/recalls/" + encodeURIComponent(id));
      const report = await response.json(); state.selected = id;
      $("detail-title").textContent = id + " — " + (labels[report.severity] || report.severity);
      $("detail-reason").textContent = report.reason || "";
      const coverage = report.response_coverage || {};
      const stats = [
        ["بچ‌های درگیر", (report.batches || []).length],
        ["مشتری / بچ متأثر", coverage.affected_customer_batches],
        ["پاسخ ثبت‌شده", coverage.response_recorded_customer_batches],
        ["پاسخ معوق", (coverage.pending_customer_batches || []).length]
      ];
      const metrics = $("detail-metrics"); metrics.replaceChildren();
      stats.forEach(([label,value]) => { const box = el("div","detail-stat"); box.append(el("span","",label),el("strong","",number(value))); metrics.append(box); });
      const body = $("shipment-rows"); body.replaceChildren();
      (report.affected_shipments || []).forEach(s => {
        const tr = el("tr");
        [s.customer_id,s.batch_id,s.lot,number(s.quantity_shipped)].forEach(v => tr.append(el("td","",v == null ? "—" : String(v))));
        const responseCell = el("td"); responseCell.append(pill(s.customer_response && s.customer_response.response_status)); tr.append(responseCell);
        tr.append(el("td","",s.customer_response ? new Date(s.customer_response.recorded_at).toLocaleString("fa-IR") : "—"));
        body.append(tr);
      });
      if (!(report.affected_shipments || []).length) { const tr=el("tr"); const td=el("td","empty","هنوز ارسال ثبت‌شده‌ای برای این فراخوان وجود ندارد."); td.colSpan=6; tr.append(td); body.append(tr); }
      $("detail-panel").hidden = false; if (scroll) $("detail-panel").scrollIntoView({ behavior:"smooth",block:"start" });
    } catch (error) { showError(error.message); }
  }
  async function downloadCsv() {
    if (!state.selected) return;
    try {
      const response = await api("/business/recalls/" + encodeURIComponent(state.selected) + "/export.csv");
      const blob = await response.blob(); const url = URL.createObjectURL(blob);
      const link = el("a"); link.href = url; link.download = "recall-" + state.selected + "-reconciliation.csv";
      document.body.append(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    } catch (error) { showError(error.message); }
  }
  function logout() {
    state.token = ""; state.selected = null; state.recalls = [];
    sessionStorage.removeItem("pharmatrace_token"); $("detail-panel").hidden = true; setAuthenticated(false);
  }
  $("login-form").addEventListener("submit", login);
  $("refresh").addEventListener("click", loadDashboard);
  $("logout").addEventListener("click", logout);
  $("search").addEventListener("input", renderRows);
  $("status-filter").addEventListener("change", renderRows);
  $("severity-filter").addEventListener("change", renderRows);
  $("close-detail").addEventListener("click", () => { $("detail-panel").hidden = true; state.selected = null; });
  $("download-csv").addEventListener("click", downloadCsv);
  if (state.token) { setAuthenticated(true); loadDashboard(); }
})();
