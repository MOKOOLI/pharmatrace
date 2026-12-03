(() => {
  const $ = (id) => document.getElementById(id);
  const translations = {
    en: {
      eyebrow:"SECURE CUSTOMER WORKSPACE",title:"Medicine recall response",subtitle:"Review the affected batch and securely report the status at your location.",loading:"Validating your secure access…",
      scopeNotice:"This secure link is limited to one recall and one batch. Do not forward it. It does not provide access to your account or other orders.",
      affectedProduct:"AFFECTED PRODUCT",lot:"Batch / Lot",expiry:"Expiry",customer:"Recipient",shipped:"Recorded units shipped",reason:"Recall reason",
      responseLabel:"CUSTOMER RESPONSE",responseTitle:"Report your current status",statusLabel:"Response / disposition",
      acknowledged:"Acknowledged — reviewing the notice",no_stock:"No remaining stock at this location",quarantined:"Remaining units quarantined",return_initiated:"Return process initiated",reported_destroyed:"Units reported destroyed",
      onHand:"Units still at this location",quarantinedQty:"Of those, units quarantined",returnQty:"Units with return initiated",destroyQty:"Units reported destroyed",
      evidence:"Evidence reference",optionalWhenNoQty:"(required when quantities are entered)",notes:"Additional notes",optional:"(optional)",
      quantityNote:"Enter on-hand units excluding units already returned or destroyed. Quarantined units are a subset of on-hand units. Figures are customer-reported and may be subject to verification.",
      submit:"Submit response securely",privacy:"Secure, scoped access · No account sign-in required",audit:"Your submission is recorded in the recall audit history.",
      footer:"A traceability workspace. Not a substitute for regulatory instructions.",invalidLink:"This recall link is invalid, expired or has been revoked. Contact the organization that sent it.",
      network:"The service could not be reached. Please try again.",requiredEvidence:"Add an evidence reference when reporting quantities.",
      invalidQuantities:"Check the quantities. They must be whole numbers and quarantined units cannot exceed on-hand units.",
      overShipment:"Reported quantities exceed the units recorded as shipped to this location.",
      success:"Your response has been recorded. Reference: ",sending:"Submitting…",submitted:"Submitted"
    },
    fa: {
      eyebrow:"درگاه امن مشتریان",title:"پاسخ به فراخوان دارو",subtitle:"بچ دارویی مشمول فراخوان را بررسی و وضعیت آن را در محل خود ثبت کنید.",loading:"در حال اعتبارسنجی دسترسی امن…",
      scopeNotice:"این پیوند فقط به یک فراخوان و یک بچ محدود است. آن را برای دیگران ارسال نکنید. این پیوند دسترسی به حساب یا سفارش‌های دیگر ایجاد نمی‌کند.",
      affectedProduct:"محصول مشمول فراخوان",lot:"بچ / شماره سری ساخت",expiry:"تاریخ انقضا",customer:"دریافت‌کننده",shipped:"تعداد ثبت‌شده در سوابق ارسال",reason:"دلیل فراخوان",
      responseLabel:"پاسخ مشتری",responseTitle:"وضعیت فعلی را ثبت کنید",statusLabel:"وضعیت پاسخ / تعیین تکلیف",
      acknowledged:"دریافت شد — در حال بررسی اطلاعیه",no_stock:"موجودی باقی‌مانده در این محل وجود ندارد",quarantined:"واحدهای باقی‌مانده قرنطینه شده‌اند",return_initiated:"فرآیند مرجوعی آغاز شده است",reported_destroyed:"امحای واحدها گزارش شده است",
      onHand:"تعداد واحدهای باقی‌مانده در این محل",quarantinedQty:"از این تعداد، واحدهای قرنطینه‌شده",returnQty:"تعداد واحدهای در فرآیند مرجوعی",destroyQty:"تعداد واحدهای گزارش‌شده به‌عنوان امحاشده",
      evidence:"شناسه یا مرجع مدرک",optionalWhenNoQty:"(در صورت ثبت تعداد الزامی است)",notes:"توضیحات تکمیلی",optional:"(اختیاری)",
      quantityNote:"موجودی محل را بدون احتساب واحدهای مرجوع‌شده یا امحاشده وارد کنید. تعداد قرنطینه‌شده بخشی از موجودی محل است. ارقام توسط مشتری اعلام می‌شوند و ممکن است نیازمند راستی‌آزمایی باشند.",
      submit:"ثبت امن پاسخ",privacy:"دسترسی امن و محدود · بدون نیاز به ورود به حساب",audit:"پاسخ شما در تاریخچه حسابرسی فراخوان ثبت می‌شود.",
      footer:"محیط ثبت ردیابی؛ جایگزین دستورالعمل‌های مراجع نظارتی نیست.",invalidLink:"این پیوند نامعتبر، منقضی یا لغو شده است. با سازمان ارسال‌کننده تماس بگیرید.",
      network:"ارتباط با سرویس برقرار نشد. دوباره تلاش کنید.",requiredEvidence:"برای ثبت تعداد، شناسه یا مرجع مدرک را وارد کنید.",
      invalidQuantities:"تعدادها را بررسی کنید. باید عدد صحیح باشند و تعداد قرنطینه‌شده نمی‌تواند از موجودی محل بیشتر باشد.",
      overShipment:"مجموع تعدادهای گزارش‌شده از مقدار ثبت‌شده برای ارسال به این محل بیشتر است.",
      success:"پاسخ شما ثبت شد. شناسه پیگیری: ",sending:"در حال ثبت…",submitted:"ثبت شد"
    }
  };
  let lang = "en", token = "", shippedUnits = 0;
  const t = (key) => translations[lang][key] || key;
  function setLanguage(next) {
    lang = next;
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "fa" ? "rtl" : "ltr";
    document.querySelectorAll("[data-i18n]").forEach(el => {
      const key = el.dataset.i18n;
      if (translations[lang][key]) el.textContent = t(key);
    });
    $("languageToggle").textContent = lang === "fa" ? "English" : "فارسی";
  }
  $("languageToggle").addEventListener("click", () => setLanguage(lang === "en" ? "fa" : "en"));
  function showError(message) {
    $("loading").classList.add("hidden");
    $("workspace").classList.add("hidden");
    $("error").textContent = message;
    $("error").classList.remove("hidden");
  }
  async function post(path, body) {
    const response = await fetch(path, {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(body), cache:"no-store", credentials:"omit"
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || t("network"));
    return data;
  }
  function updateFields() {
    const status = $("status").value;
    $("quantityFields").classList.toggle("hidden", status === "acknowledged" || status === "no_stock");
    $("onHand").closest(".field").classList.toggle("hidden", status === "acknowledged" || status === "no_stock");
    $("quarantineField").classList.toggle("hidden", status !== "quarantined");
    $("returnField").classList.toggle("hidden", status !== "return_initiated");
    $("destroyField").classList.toggle("hidden", status !== "reported_destroyed");
    $("onHand").required = status === "quarantined";
    $("quarantined").required = status === "quarantined";
    $("returnQty").required = status === "return_initiated";
    $("destroyQty").required = status === "reported_destroyed";
  }
  $("status").addEventListener("change", updateFields);
  async function load() {
    const fragment = new URLSearchParams(location.hash.slice(1));
    token = fragment.get("token") || sessionStorage.getItem("pharmatrace_recall_token") || "";
    if (!token) return showError(t("invalidLink"));
    sessionStorage.setItem("pharmatrace_recall_token", token);
    history.replaceState(null, "", location.pathname);
    try {
      const data = await post("/portal/recalls/access", {token});
      $("productName").textContent = data.product_name;
      $("severity").textContent = data.severity.toUpperCase();
      $("lot").textContent = data.lot;
      $("expiry").textContent = data.expiry;
      $("customer").textContent = data.customer_name;
      shippedUnits = data.quantity_shipped_in_recorded_fulfilments;
      $("shipped").textContent = shippedUnits.toLocaleString();
      $("reason").textContent = data.reason;
      $("loading").classList.add("hidden");
      $("workspace").classList.remove("hidden");
      updateFields();
    } catch (error) {
      sessionStorage.removeItem("pharmatrace_recall_token");
      showError(t("invalidLink"));
    }
  }
  $("responseForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("formError").classList.add("hidden");
    $("success").classList.add("hidden");
    const status = $("status").value;
    const onHand = Number($("onHand").value || 0);
    const quarantined = status === "quarantined" ? Number($("quarantined").value || 0) : 0;
    const returnQty = status === "return_initiated" ? Number($("returnQty").value || 0) : 0;
    const destroyQty = status === "reported_destroyed" ? Number($("destroyQty").value || 0) : 0;
    const quantities = [onHand, quarantined, returnQty, destroyQty];
    if (quantities.some(v => !Number.isInteger(v) || v < 0 || v > 1000000) ||
        quarantined > onHand ||
        (status === "quarantined" && quarantined <= 0) ||
        (status === "return_initiated" && returnQty <= 0) ||
        (status === "reported_destroyed" && destroyQty <= 0) ||
        onHand + returnQty + destroyQty > shippedUnits) {
      $("formError").textContent = t("invalidQuantities");
      $("formError").classList.remove("hidden");
      return;
    }
    const hasQuantities = quantities.some(v => v > 0);
    if (hasQuantities && !$("evidence").value.trim()) {
      $("formError").textContent = t("requiredEvidence");
      $("formError").classList.remove("hidden");
      return;
    }
    const payload = {
      token, response_status:status,
      quantity_on_hand:status === "acknowledged" || status === "no_stock" ? 0 : onHand,
      quantity_quarantined:quarantined,
      quantity_return_initiated:returnQty,
      quantity_reported_destroyed:destroyQty,
      evidence_reference:$("evidence").value.trim() || null,
      notes:$("notes").value.trim(),
      idempotency_key:crypto.randomUUID()
    };
    $("submitButton").disabled = true;
    $("submitButton").querySelector("[data-i18n]").textContent = t("sending");
    try {
      const result = await post("/portal/recalls/respond", payload);
      $("success").textContent = t("success") + result.response_id;
      $("success").classList.remove("hidden");
      $("submitButton").querySelector("[data-i18n]").textContent = t("submitted");
      $("responseForm").querySelectorAll("input,select,textarea").forEach(el => el.disabled = true);
    } catch (error) {
      $("formError").textContent = error.message || t("network");
      $("formError").classList.remove("hidden");
      $("submitButton").disabled = false;
      $("submitButton").querySelector("[data-i18n]").textContent = t("submit");
    }
  });
  setLanguage("en");
  load();
})();