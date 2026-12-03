(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem("pharmatrace_token") || "", suppliers: [], selected: null };
  const labels = { approved:"تأییدشده", pending:"در انتظار تأیید", rejected:"ردشده", suspended:"تعلیق‌شده", draft:"پیش‌نویس", partially_received:"دریافت جزئی", received:"دریافت کامل", released:"آزادشده", quarantined:"قرنطینه", rejected_batch:"ردشده" };
  const number = (v) => Number(v || 0).toLocaleString("fa-IR");
  const el = (tag, cls, value) => { const node = document.createElement(tag); if (cls) node.className = cls; if (value !== undefined) node.textContent = value; return node; };
  async function api(path, options = {}) {
    const response = await fetch(path, { ...options, headers: { ...(options.headers || {}), ...(state.token ? { Authorization:"Bearer " + state.token } : {}) } });
    if (!response.ok) {
      let message = "خطا در دریافت اطلاعات";
      try { const data = await response.json(); message = data.detail || message; } catch (_) {}
      if (response.status === 401 || response.status === 403) throw new Error("دسترسی رد شد یا نشست شما منقضی شده است. دوباره وارد شوید.");
      throw new Error(message);
    }
    return response;
  }
  function showError(message) { $("error-banner").textContent = message; $("error-banner").hidden = !message; }
  function setAuthenticated(on) { $("login-panel").hidden=on; $("dashboard").hidden=!on; $("refresh").disabled=!on; $("logout").hidden=!on; $("connection-label").textContent=on?"اتصال امن سازمانی":"اتصال برقرار نشده"; }
  async function login(event) {
    event.preventDefault(); $("login-error").textContent="";
    const formElement=event.currentTarget; const form=new FormData(formElement);
    const payload={org_id:String(form.get("org_id")).trim(),username:String(form.get("username")).trim(),password:String(form.get("password"))};
    try {
      const response=await fetch("/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      const data=await response.json(); if(!response.ok) throw new Error(data.detail||"اطلاعات ورود صحیح نیست.");
      state.token=data.access_token; sessionStorage.setItem("pharmatrace_token",state.token); setAuthenticated(true); await loadDashboard();
    } catch(error) { $("login-error").textContent=error.message; }
    finally { const password=formElement.elements.password; if(password) password.value=""; }
  }
  function statusPill(value) {
    const key=String(value||"").toLowerCase(); const cls=["approved","pending","rejected","suspended"].includes(key)?key:"neutral";
    return el("span","pill "+cls,labels[key]||value||"نامشخص");
  }
  function renderRows() {
    const q=$("search").value.trim().toLocaleLowerCase(), qualification=$("qualification-filter").value;
    const filtered=state.suppliers.filter(s=>(!qualification||s.qualification_status===qualification)&&(!q||(s.legal_name+" "+s.supplier_id+" "+(s.license_ref||"")).toLocaleLowerCase().includes(q)));
    const body=$("supplier-rows"); body.replaceChildren();
    if(!filtered.length){const tr=el("tr");const td=el("td","empty","تأمین‌کننده‌ای با این فیلتر پیدا نشد.");td.colSpan=9;tr.append(td);body.append(tr);return;}
    filtered.forEach(s=>{
      const tr=el("tr");tr.tabIndex=0;tr.setAttribute("role","button");tr.setAttribute("aria-label","مشاهده تأمین‌کننده "+s.legal_name);
      const name=el("td");name.append(el("strong","",s.legal_name),el("small","",s.supplier_id));
      const qual=el("td");qual.append(statusPill(s.qualification_status));
      const count=Object.values(s.purchase_order_status_counts||{}).reduce((a,b)=>a+Number(b||0),0);
      const benchmark=(s.same_product_currency_price_comparisons||[]).length;
      const delivery=s.delivery_performance||{};
      [name,qual,el("td","",number(count)),el("td","",number(s.ordered_units)),el("td","",number(s.received_units)),el("td","",number(s.outstanding_units)),el("td","coverage",s.unit_receipt_completion_percent==null?"—":number(s.unit_receipt_completion_percent)+"٪"),el("td","coverage",delivery.on_time_delivery_percent==null?"—":number(delivery.on_time_delivery_percent)+"٪"),el("td","",number(benchmark)+" محصول")].forEach(td=>tr.append(td));
      tr.addEventListener("click",()=>renderDetail(s.supplier_id));
      tr.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();renderDetail(s.supplier_id);}});
      body.append(tr);
    });
  }
  function renderMetrics(t) {
    $("supplier-count").textContent=number(t.supplier_count);
    $("approved-count").textContent=number(t.approved_suppliers);
    $("pending-count").textContent=number(t.pending_suppliers);
    $("ordered-units").textContent=number(t.ordered_units);
    $("received-units").textContent=number(t.received_units);
  }
  async function loadDashboard() {
    showError("");$("refresh").disabled=true;
    try {
      const response=await api("/business/procurement/supplier-intelligence");
      const data=await response.json(); state.suppliers=data.suppliers||[]; renderMetrics(data.totals||{}); renderRows();
      await loadStockRisk();
      await loadSupplierConcentration();
      await loadDecisionEngine();
      $("updated-at").textContent=new Date().toLocaleString("fa-IR"); $("connection-label").textContent="داده‌ها به‌روز";
      if(state.selected) renderDetail(state.selected,false);
    } catch(error) { showError(error.message); if(error.message.includes("دوباره وارد شوید")) logout(); }
    finally {$("refresh").disabled=false;}
  }
  async function loadStockRisk() {
    const error=$("stock-risk-error");error.hidden=true;error.textContent="";
    try {
      const response=await api("/business/procurement/stock-risk?window_days=90&lead_time_days=30&safety_stock_days=14");
      const data=await response.json();const products=data.products||[];
      const reorder=products.filter(p=>p.reorder_recommended);
      $("risk-reorder-count").textContent=number(reorder.length);
      $("risk-excluded-units").textContent=number(products.reduce((sum,p)=>sum+Number(p.excluded_from_saleable_stock||0),0));
      $("risk-expiring-units").textContent=number(products.reduce((sum,p)=>sum+Number(p.expiring_within_30_days_stock||0),0));
      $("stock-risk-updated").textContent="مبنای محاسبه: "+(data.as_of||"—");
      const body=$("stock-risk-rows");body.replaceChildren();
      if(!products.length){const tr=el("tr");const td=el("td","empty","محصول فعالی برای تحلیل موجود نیست.");td.colSpan=9;tr.append(td);body.append(tr);return;}
      products.forEach(p=>{
        const tr=el("tr");const signal=p.signal==="reorder"?"نیازمند سفارش":p.signal==="insufficient_demand_history"?"سابقه تقاضا ناکافی":"موجودی پوشش دارد";
        const status=el("span","pill "+(p.signal==="reorder"?"warning":"neutral"),signal);
        [el("td","",p.product_name),el("td","",number(p.shipped_quantity)),el("td","coverage",number(p.available_stock)),el("td","",number(p.confirmed_incoming_within_lead_time)),el("td","coverage",number(p.projected_available_stock)),el("td","",number(p.excluded_from_saleable_stock)),el("td","",number(p.expiring_within_30_days_stock)),el("td","",p.projected_days_of_cover==null?"—":number(p.projected_days_of_cover)),el("td","")].forEach(td=>tr.append(td));
        tr.lastChild.append(status);body.append(tr);
      });
    } catch(error) {
      error.textContent=error.message;error.hidden=false;
      $("stock-risk-rows").replaceChildren();
      const tr=el("tr");const td=el("td","empty","داده ریسک موجودی در دسترس نیست.");td.colSpan=9;tr.append(td);$("stock-risk-rows").append(tr);
    }
  }
  async function loadDecisionEngine() {
    const error=$("decision-error");error.hidden=true;error.textContent="";
    try {
      const response=await api("/business/procurement/decision-engine?window_days=90&lead_time_days=30&safety_stock_days=14");
      const data=await response.json();const decisions=data.decisions||[];
      $("decision-count").textContent=number(data.decision_count||0);
      $("decision-candidate-count").textContent=number(decisions.filter(d=>d.candidate_supplier).length);
      $("decision-currency-blocked").textContent=number(decisions.filter(d=>d.currency_comparison_status==="multiple_currencies_not_comparable").length);
      $("decision-updated").textContent="مبنای محاسبه: "+(data.as_of||"—");
      const body=$("decision-rows");body.replaceChildren();
      if(!decisions.length){const tr=el("tr");const td=el("td","empty","در حال حاضر بر اساس تقاضای ثبت‌شده، قلمی برای سفارش پیشنهاد نمی‌شود.");td.colSpan=9;tr.append(td);body.append(tr);return;}
      decisions.forEach(d=>{
        const c=d.candidate_supplier;const s=d.stock_position||{};
        const evidence=d.currency_comparison_status==="lowest_observed_price_candidate"?"نامزد بر اساس قیمت تاریخی":d.currency_comparison_status==="multiple_currencies_not_comparable"?"ارزهای متفاوت؛ بدون رتبه‌بندی":"سابقه قیمت کافی نیست";
        const tr=el("tr");
        const values=[d.product_name,number(d.recommended_order_quantity),number(s.projected_available_stock),number(s.reorder_point_quantity),c?.supplier_name||"نامشخص",c?.currency||"—",c?number(c.weighted_unit_price_minor):"—",c?.on_time_delivery_percent==null?"شواهد ناکافی":number(c.on_time_delivery_percent)+"٪",evidence];
        values.forEach((value,i)=>tr.append(el("td",i===1?"coverage":"",String(value??"—"))));
        body.append(tr);
      });
    } catch(error) {
      error.textContent=error.message;error.hidden=false;
      $("decision-rows").replaceChildren();
      const tr=el("tr");const td=el("td","empty","موتور تصمیم‌یار خرید در دسترس نیست.");td.colSpan=9;tr.append(td);$("decision-rows").append(tr);
    }
  }
  async function loadSupplierConcentration() {
    const error=$("concentration-error");error.hidden=true;error.textContent="";
    try {
      const response=await api("/business/procurement/supplier-concentration?window_days=365");
      const data=await response.json();
      $("single-source-count").textContent=number(data.single_source_products);
      $("high-concentration-count").textContent=number(data.high_concentration_products);
      $("products-analyzed-count").textContent=number(data.products_analyzed);
      $("concentration-updated").textContent="بازه: "+number(data.window_days)+" روز";
      const body=$("concentration-rows");body.replaceChildren();
      if(!(data.products||[]).length){const tr=el("tr");const td=el("td","empty","برای این بازه سابقه سفارش واجد شرایطی ثبت نشده است.");td.colSpan=6;tr.append(td);body.append(tr);return;}
      const riskLabels={single_source:"تک‌منبعی",high_concentration:"تمرکز بالا",moderate_concentration:"تمرکز متوسط",diversified:"متنوع"};
      (data.products||[]).forEach(p=>{
        const tr=el("tr");
        const risk=el("span","pill "+(p.risk_level==="single_source"||p.risk_level==="high_concentration"?"warning":"neutral"),riskLabels[p.risk_level]||p.risk_level);
        const alternatives=(p.alternative_suppliers_with_recent_order_history||[]).map(s=>s.supplier_name+" ("+s.supplier_id+")").join("، ")||"ثبت نشده";
        [el("td","",p.product_name),el("td",""),el("td","",p.leading_supplier_name||"—"),el("td","coverage",p.leading_supplier_share_percent==null?"—":number(p.leading_supplier_share_percent)+"٪"),el("td","",number(p.qualified_supplier_count_with_recent_order_history)),el("td","",alternatives)].forEach(td=>tr.append(td));
        tr.children[1].append(risk);body.append(tr);
      });
    } catch(error) {
      error.textContent=error.message;error.hidden=false;
      $("concentration-rows").replaceChildren();
      const tr=el("tr");const td=el("td","empty","تحلیل وابستگی تأمین در دسترس نیست.");td.colSpan=6;tr.append(td);$("concentration-rows").append(tr);
    }
  }
  function rfqMessage(message){const box=$("rfq-error");box.textContent=message||"";box.hidden=!message;}
  async function loadRFQ(id){
    rfqMessage("");
    const response=await api("/business/procurement/rfqs/"+encodeURIComponent(id));
    const data=await response.json();
    $("rfq-load-id").value=data.rfq_id;$("quote-rfq-id").value=data.rfq_id;$("award-rfq-id").value=data.rfq_id;
    const summary=$("rfq-summary");summary.hidden=false;
    summary.textContent=data.rfq_id+" — "+data.product_name+" | مقدار: "+number(data.requested_quantity)+" | ارز: "+data.currency+" | مهلت: "+data.closing_date+" | وضعیت: "+data.status+" | پیشنهاد قابل مقایسه: "+number(data.comparable_quote_count);
    const body=$("rfq-quote-rows");body.replaceChildren();
    if(!data.quotes.length){const tr=el("tr");const td=el("td","empty","هنوز پیشنهادی برای این استعلام ثبت نشده است.");td.colSpan=8;tr.append(td);body.append(tr);return;}
    data.quotes.forEach(q=>{
      const tr=el("tr");
      const eligible=q.meets_requested_quantity&&q.is_valid&&q.currency===data.currency&&data.invited_suppliers.some(s=>s.supplier_id===q.supplier_id&&s.qualification_status==="approved");
      const values=[q.supplier_name,number(q.unit_price_minor),q.currency,number(q.minimum_order_quantity),number(q.lead_time_days)+" روز",q.valid_until,eligible?"قابل مقایسه":"نیازمند بررسی",q.quote_id];
      values.forEach((v,i)=>tr.append(el("td",i===1?"coverage":"",String(v??"—"))));
      if(eligible&&data.status==="open"){
        const pick=el("button","button subtle","انتخاب");
        pick.type="button";pick.addEventListener("click",()=>{$("award-quote-id").value=q.quote_id;});
        tr.lastChild.append(document.createTextNode(" "),pick);
      }
      body.append(tr);
    });
  }
  $("rfq-create-form").addEventListener("submit",async event=>{
    event.preventDefault();rfqMessage("");
    try{
      const supplierIds=$("rfq-suppliers").value.split(",").map(x=>x.trim()).filter(Boolean);
      const payload={rfq_id:$("rfq-new-id").value.trim(),product_id:$("rfq-product-id").value.trim(),requested_quantity:Number($("rfq-quantity").value),currency:$("rfq-currency").value,closing_date:$("rfq-closing-date").value,supplier_ids:supplierIds};
      const response=await api("/business/procurement/rfqs",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      const data=await response.json();$("rfq-load-id").value=data.rfq_id;await loadRFQ(data.rfq_id);
    }catch(error){rfqMessage(error.message);}
  });
  $("rfq-quote-form").addEventListener("submit",async event=>{
    event.preventDefault();rfqMessage("");
    try{
      const id=$("quote-rfq-id").value.trim(),supplier=$("quote-supplier-id").value.trim();
      const payload={unit_price_minor:Number($("quote-price").value),currency:$("quote-currency").value,minimum_order_quantity:Number($("quote-moq").value),lead_time_days:Number($("quote-lead").value),valid_until:$("quote-valid-until").value,notes:$("quote-notes").value};
      await api("/business/procurement/rfqs/"+encodeURIComponent(id)+"/quotes/"+encodeURIComponent(supplier),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      await loadRFQ(id);
    }catch(error){rfqMessage(error.message);}
  });
  $("rfq-load-form").addEventListener("submit",async event=>{
    event.preventDefault();try{await loadRFQ($("rfq-load-id").value.trim());}catch(error){rfqMessage(error.message);}
  });
  $("rfq-award-form").addEventListener("submit",async event=>{
    event.preventDefault();rfqMessage("");
    try{
      const id=$("award-rfq-id").value.trim();
      const payload={quote_id:$("award-quote-id").value.trim(),order_id:$("award-order-id").value.trim()};
      const response=await api("/business/procurement/rfqs/"+encodeURIComponent(id)+"/award",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      const data=await response.json();
      rfqMessage("پیش‌نویس سفارش "+data.purchase_order_id+" ساخته شد. برای نهایی‌شدن، تأیید کاربر دوم در گردش‌کار سفارش خرید الزامی است.");
      await loadRFQ(id);
    }catch(error){rfqMessage(error.message);}
  });
  function renderDetail(id,scroll=true) {
    const s=state.suppliers.find(x=>x.supplier_id===id); if(!s)return; state.selected=id;
    $("detail-title").textContent=s.legal_name+" — "+(labels[s.qualification_status]||s.qualification_status);
    $("detail-license").textContent="شناسه: "+s.supplier_id+"  |  مجوز ثبت‌شده: "+(s.license_ref||"ثبت نشده");
    const stats=[["سفارش‌های خرید",s.purchase_order_count],["واحدهای سفارش",s.ordered_units],["واحدهای دریافت‌شده",s.received_units],["واحدهای باقی‌مانده",s.outstanding_units],["درصد تکمیل دریافت",s.unit_receipt_completion_percent==null?"—":number(s.unit_receipt_completion_percent)+"٪"],["تحویل به‌موقع",s.delivery_performance?.on_time_delivery_percent==null?"—":number(s.delivery_performance.on_time_delivery_percent)+"٪"],["سفارش‌های معوق",s.delivery_performance?.overdue_open_order_count??0],["واحدهای معوق",s.delivery_performance?.overdue_open_units??0],["محصول دارای مقایسه قیمت",(s.same_product_currency_price_comparisons||[]).length]];
    const metrics=$("detail-metrics");metrics.replaceChildren();stats.forEach(([label,value])=>{const box=el("div","detail-stat");box.append(el("span","",label),el("strong","",typeof value==="number"?number(value):String(value)));metrics.append(box);});
    const po=$("po-statuses");po.replaceChildren();Object.entries(s.purchase_order_status_counts||{}).forEach(([key,value])=>{const card=el("div","status-card");card.append(el("span","",labels[key]||key),el("strong","",number(value)));po.append(card);});
    const batches=$("batch-statuses");batches.replaceChildren();const batchEntries=Object.entries(s.receipt_batch_status_snapshot||{});
    if(!batchEntries.length)batches.append(el("p","muted","هنوز دریافت ثبت‌شده‌ای برای این تأمین‌کننده وجود ندارد."));
    batchEntries.forEach(([key,value])=>{const card=el("div","status-card");card.append(el("span","",labels[key]||key),el("strong","",number(value.received_quantity)+" واحد"),el("small","muted",number(value.receipt_count)+" رسید"));batches.append(card);});
    const prices=$("price-rows");prices.replaceChildren();const comparisons=s.same_product_currency_price_comparisons||[];
    if(!comparisons.length){const tr=el("tr");const td=el("td","empty","مقایسه هم‌ارز در داده‌های فعلی موجود نیست.");td.colSpan=6;tr.append(td);prices.append(tr);}
    comparisons.forEach(item=>{const tr=el("tr");[item.product_name,item.currency,number(item.supplier_weighted_unit_price_minor),number(item.peer_weighted_unit_price_minor),item.delta_vs_peers_percent==null?"—":(item.delta_vs_peers_percent>0?"+":"")+number(item.delta_vs_peers_percent)+"٪",number(item.peer_supplier_count)].forEach(value=>tr.append(el("td","",String(value??"—"))));prices.append(tr);});
    const delivery=s.delivery_performance||{};const deliveryCards=$("delivery-statuses");deliveryCards.replaceChildren();
    [["سفارش‌های سررسیدشده",delivery.due_order_count],["واحدهای سررسیدشده",delivery.due_order_units],["دریافت‌شده تا موعد",delivery.on_time_received_units],["سفارش بازِ معوق",delivery.overdue_open_order_count],["واحدهای بازِ معوق",delivery.overdue_open_units]].forEach(([label,value])=>{const card=el("div","status-card");card.append(el("span","",label),el("strong","",number(value)));deliveryCards.append(card);});
    const coverage=s.evidence_coverage||{};const gaps=[];
    if(!coverage.delivery_timeliness)gaps.push("زمان تحویل: هنوز تاریخ سررسید برای سفارش‌های این تأمین‌کننده ثبت نشده است؛ امتیاز فقط پس از ثبت تاریخ و عبور از موعد محاسبه می‌شود.");
    if(coverage.supplier_quality_rejection_rate!=="available")gaps.push("نرخ رد کیفی: سابقه مستقل تعیین تکلیف کیفی هر رسید موجود نیست؛ وضعیت فعلی بچ‌ها صرفاً به‌صورت تصویر لحظه‌ای نمایش داده می‌شود.");
    if(!coverage.peer_price_benchmark)gaps.push("مقایسه قیمت: برای مقایسه معتبر، حداقل یک تأمین‌کننده دیگر باید همان محصول را با همان ارز قیمت‌گذاری کرده باشد.");
    $("coverage-text").textContent=gaps.join(" ");
    $("detail-panel").hidden=false;if(scroll)$("detail-panel").scrollIntoView({behavior:"smooth",block:"start"});
  }
  function logout(){state.token="";state.selected=null;state.suppliers=[];sessionStorage.removeItem("pharmatrace_token");$("detail-panel").hidden=true;setAuthenticated(false);}
  $("login-form").addEventListener("submit",login);$("refresh").addEventListener("click",loadDashboard);$("logout").addEventListener("click",logout);
  $("search").addEventListener("input",renderRows);$("qualification-filter").addEventListener("change",renderRows);
  $("close-detail").addEventListener("click",()=>{$("detail-panel").hidden=true;state.selected=null;});
  const today=new Date();const localDate=new Date(today.getTime()-today.getTimezoneOffset()*60000).toISOString().slice(0,10);
  $("rfq-closing-date").min=localDate;$("quote-valid-until").min=localDate;

  if(state.token){setAuthenticated(true);loadDashboard();}
})();
