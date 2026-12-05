(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem("pharmatrace_token") || "" };
  const api = async (path, options = {}) => {
    const headers = { ...(options.headers || {}) };
    if (state.token) headers.Authorization = "Bearer " + state.token;
    const response = await fetch(path, { ...options, headers });
    if (!response.ok) {
      let message = "درخواست ناموفق بود.";
      try { message = (await response.json()).detail || message; } catch (_) {}
      if (response.status === 401) logout();
      throw new Error(message);
    }
    return response;
  };
  function setSession(active) {
    $("login-panel").hidden = active;
    $("workspace").hidden = !active;
    $("logout").hidden = !active;
  }
  function logout() {
    state.token = "";
    sessionStorage.removeItem("pharmatrace_token");
    setSession(false);
    $("login-form").reset();
    $("login-error").textContent = "";
  }
  async function checkHealth() {
    try {
      const response = await fetch("/health", { cache: "no-store" });
      if (!response.ok) throw new Error("offline");
      $("api-status").textContent = "سرویس عملیاتی";
      $("api-status").classList.add("online");
    } catch (_) {
      $("api-status").textContent = "سرویس در دسترس نیست";
      $("api-status").classList.add("offline");
    }
  }
  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    const button = formElement.querySelector("button");
    button.disabled = true;
    $("login-error").textContent = "";
    try {
      const response = await fetch("/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          org_id: String(form.get("org_id")).trim(),
          username: String(form.get("username")).trim(),
          password: String(form.get("password"))
        })
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "اطلاعات ورود صحیح نیست.");
      state.token = data.access_token;
      sessionStorage.setItem("pharmatrace_token", state.token);
      setSession(true);
    } catch (error) {
      $("login-error").textContent = error.message;
    } finally {
      formElement.elements.password.value = "";
      button.disabled = false;
    }
  });
  $("logout").addEventListener("click", logout);
  $("verify-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const uid = String(new FormData(event.currentTarget).get("uid")).trim();
    const result = $("verify-result");
    result.className = "result";
    result.textContent = "در حال بررسی شناسه…";
    try {
      const response = await fetch("/verify/" + encodeURIComponent(uid), { cache: "no-store" });
      if (!response.ok) throw new Error("سرویس استعلام پاسخ نداد.");
      const data = await response.json();
      const authentic = Boolean(data.authentic);
      result.classList.add(authentic ? "good" : "bad");
      result.textContent = authentic
        ? "شناسه ثبت‌شده · " + (data.drug_name || "نام دارو نامشخص") + " · وضعیت: " + data.status + (data.expiry ? " · انقضا: " + data.expiry : "") + (data.warning ? " · " + data.warning : "")
        : "شناسه در سامانه پیدا نشد؛ احتمال جعل یا ثبت‌نشدن سریال. نتیجه نیازمند بررسی مرجع مسئول است.";
    } catch (error) {
      result.classList.add("bad");
      result.textContent = error.message;
    }
  });
  $("verify-ledger").addEventListener("click", async () => {
    const button = $("verify-ledger");
    const result = $("ledger-result");
    button.disabled = true;
    result.className = "ledger-result";
    result.textContent = "در حال بررسی…";
    try {
      const response = await api("/ledger/verify", { cache: "no-store" });
      const data = await response.json();
      result.classList.add(data.ok ? "good" : "bad");
      result.textContent = data.ok
        ? "سالم · " + Number(data.checked || 0).toLocaleString("fa-IR") + " رویداد بررسی شد"
        : "اختلال در ردیف " + String(data.broken_at || "نامشخص") + " · " + (data.reason || "نیازمند بررسی");
    } catch (error) {
      result.classList.add("bad");
      result.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  checkHealth();
  if (state.token) setSession(true);
})();