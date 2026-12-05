(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const state = { token: sessionStorage.getItem("pharmatrace_token") || "", orders: [], invoices: [], profitability: null, customers: [], products: [] };
  const labels = { draft:"پیش‌نویس", approved:"تأییدشده", partially_fulfilled:"تحویل جزئی", fulfilled:"تحویل کامل", cancelled:"لغوشده", current:"سررسید جاری", "1_30":"۱ تا ۳۰ روز", "31_60":"۳۱ تا ۶۰ روز", "61_90":"۶۱ تا ۹۰ روز", over_90:"بیش از ۹۰ روز" };
  const number = (v) => Number(v || 0).toLocaleString("fa-IR");
  const el = (tag, cls, value) => { const node=document.createElement(tag); if(cls) node.className=cls; if(value!==undefined) node.textContent=value; return node; };
  const amount = (minor,currency) => number(minor) + " " + currency + " خرد";
  async function api(path, options={}) {
    const response=await fetch(path,{...options,cache:"no-store",headers:{...(options.headers||{}),...(state.token?{Authorization:"Bearer "+state.token}:{})}});
    if(!response.ok){let message="خطا در دریافت اطلاعات";try{const data=await response.json();message=data.detail||message;}catch(_){}if(response.status===401)throw new Error("نشست شما منقضی شده است؛ دوباره وارد شوید.");throw new Error(message);}
    return response.json();
  }
  function statusPill(value){const key=String(value||"");const node=el("span","pill "+(key==="fulfilled"?"good":key==="cancelled"?"danger":key==="approved"?"info":"warning"),labels[key]||key||"نامشخص");return node;}
  function showState(id,text,kind=""){const node=$(id);node.textContent=text;node.className="state-chip "+kind;}
  async function login(event){
    event.preventDefault();$("login-error").textContent="";
    const formElement=event.currentTarget,form=new FormData(formElement);
    const payload={org_id:String(form.get("org_id")).trim(),username:String(form.get("username")).trim(),password:String(form.get("password"))};
    try{const response=await fetch("/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});const data=await response.json();if(!response.ok)throw new Error(data.detail||"اطلاعات ورود صحیح نیست.");state.token=data.access_token;sessionStorage.setItem("pharmatrace_token",state.token);setAuthenticated(true);await loadDashboard();}
    catch(error){$("login-error").textContent=error.message;}
    finally{const password=formElement.elements.password;if(password)password.value="";}
  }
  function setAuthenticated(on){$("login-panel").hidden=on;$("dashboard").hidden=!on;$("refresh").disabled=!on;$("logout").hidden=!on;$("connection-label").textContent=on?"نشست سازمانی فعال":"اتصال برقرار نشده";}
  function logout(){state.token="";state.customers=[];state.products=[];state.orders=[];sessionStorage.removeItem("pharmatrace_token");setAuthenticated(false);}
  function renderCurrencyCards(target,items,field,label){
    const root=$(target);root.replaceChildren();
    if(!items||!items.length){root.append(el("div","empty-state","برای این بخش داده‌ای ثبت نشده است."));return;}
    items.forEach(item=>{const card=el("article","currency-card");card.append(el("span","currency-code",item.currency),el("strong","",amount(item[field],item.currency)),el("small","",label));root.append(card);});
  }
  function renderOrders(){
    const query=$("order-search").value.trim().toLocaleLowerCase(),body=$("order-rows");body.replaceChildren();
    const filtered=state.orders.filter(o=>(o.order_id+" "+o.customer_name).toLocaleLowerCase().includes(query));
    if(!filtered.length){const tr=el("tr");const td=el("td","empty-state","سفارشی مطابق جست‌وجو پیدا نشد.");td.colSpan=7;tr.append(td);body.append(tr);return;}
    filtered.forEach(o=>{
      const tr=el("tr","clickable-row");tr.tabIndex=0;tr.setAttribute("role","button");tr.append(el("td","mono",o.order_id),el("td","",o.customer_name));
      const st=el("td");st.append(statusPill(o.status));tr.append(st,el("td","",amount(o.ordered_value_minor,o.currency)),el("td","",amount(o.fulfilled_revenue_minor,o.currency)),el("td","",number(o.fulfilled_units)+" / "+number(o.ordered_units)),el("td","",new Date(o.created_at*1000).toLocaleDateString("fa-IR")));
      tr.addEventListener("click",()=>showOrder(o.order_id));tr.addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();showOrder(o.order_id);}});body.append(tr);
    });
  }
  function populateCustomerOptions(){
    const select=$("new-order-customer"),current=select.value;select.replaceChildren();
    const placeholder=el("option","","انتخاب مشتری فعال");placeholder.value="";select.append(placeholder);
    state.customers.filter(x=>x.active).forEach(customer=>{
      const option=el("option","",customer.legal_name+" · "+customer.customer_id);option.value=customer.customer_id;select.append(option);
    });
    if(state.customers.some(x=>x.customer_id===current&&x.active))select.value=current;
  }
  function populateProductOptions(){
    const select=$("new-order-product"),current=select.value;select.replaceChildren();
    const placeholder=el("option","",state.products.length?"انتخاب محصول":"محصول فعالی در دسترس نیست");placeholder.value="";select.append(placeholder);
    state.products.forEach(product=>{
      const details=[product.strength,product.dosage_form,product.gtin].filter(Boolean).join(" · ");
      const option=el("option","",product.name+" · "+details);option.value=product.product_id;select.append(option);
    });
    if(state.products.some(x=>x.product_id===current))select.value=current;
  }
  async function loadProductCatalog(){
    const stateNode=$("order-form-state");
    try{
      const data=await api("/business/sales/products");state.products=data.products||[];populateProductOptions();
      stateNode.textContent=state.products.length?"فهرست محصولات فعال بارگذاری شد. قیمت‌ها باید به واحد خرد و با ارز انتخابی وارد شوند.":"محصول فعالی برای ثبت سفارش وجود ندارد.";
    }catch(error){
      state.products=[];populateProductOptions();
      stateNode.textContent="فهرست محصول در دسترس نیست: "+error.message;
    }
  }
  async function createCustomer(event){
    event.preventDefault();const form=event.currentTarget,data=new FormData(form),status=$("customer-form-state");
    const payload={customer_id:String(data.get("customer_id")).trim(),legal_name:String(data.get("legal_name")).trim(),customer_type:String(data.get("customer_type"))};
    if(!window.confirm("مشتری «"+payload.legal_name+"» در سازمان فعلی ثبت شود؟ این عملیات در دفترکل حسابرسی ثبت می‌شود."))return;
    const button=form.querySelector('button[type="submit"]');button.disabled=true;status.textContent="در حال ثبت…";
    try{
      await api("/business/customers",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      status.textContent="مشتری با موفقیت ثبت شد.";form.reset();await loadSales();
    }catch(error){status.textContent="ثبت مشتری انجام نشد: "+error.message;}
    finally{button.disabled=false;}
  }
  async function createSalesOrder(event){
    event.preventDefault();const form=event.currentTarget,data=new FormData(form),status=$("order-form-state");
    const customerId=String(data.get("customer_id")),productId=String(data.get("product_id"));
    const quantity=Number(data.get("quantity")),unitPrice=Number(data.get("unit_price_minor")),currency=String(data.get("currency"));
    if(!customerId||!productId||!Number.isSafeInteger(quantity)||quantity<1||!Number.isSafeInteger(unitPrice)||unitPrice<0){status.textContent="مشتری، محصول، تعداد و قیمت معتبر را انتخاب کنید.";return;}
    const customer=state.customers.find(x=>x.customer_id===customerId),product=state.products.find(x=>x.product_id===productId);
    if(!customer||!product){status.textContent="مشتری یا محصول انتخاب‌شده دیگر در فهرست فعال نیست؛ فهرست را تازه‌سازی کنید.";return;}
    const orderId="SO-"+crypto.randomUUID().replaceAll("-","").toUpperCase();
    const payload={order_id:orderId,customer_id:customerId,currency,lines:[{product_id:productId,quantity,unit_price_minor:unitPrice}]};
    if(!window.confirm("سفارش پیش‌نویس برای "+customer.legal_name+" ایجاد شود؟\nمحصول: "+product.name+"\nتعداد: "+number(quantity)+"\nقیمت واحد: "+amount(unitPrice,currency)+"\nپس از ثبت، تأیید آن باید توسط کاربر دیگری انجام شود."))return;
    const button=form.querySelector('button[type="submit"]');button.disabled=true;status.textContent="در حال ایجاد سفارش…";
    try{
      await api("/business/sales-orders",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      status.textContent="سفارش "+orderId+" به‌صورت پیش‌نویس ایجاد شد؛ هنوز تأیید یا ارسال نشده است.";
      await loadSales();const created=state.orders.find(x=>x.order_id===orderId);if(created)await showOrder(orderId);
    }catch(error){status.textContent="ایجاد سفارش انجام نشد: "+error.message;}
    finally{button.disabled=false;}
  }
  async function loadSales(){
    try{
      const data=await api("/business/sales/command-center");state.orders=data.recent_orders||[];state.customers=data.customers||[];populateCustomerOptions();
      $("active-customers").textContent=number(data.active_customer_count);$("customer-total").textContent="کل مشتریان: "+number(data.customer_count);
      $("order-count").textContent=number(data.order_count);
      const statuses=data.orders_by_status||{};$("open-orders").textContent=number((statuses.draft||0)+(statuses.approved||0)+(statuses.partially_fulfilled||0));$("fulfilled-orders").textContent=number(statuses.fulfilled||0);
      renderCurrencyCards("sales-currency",data.sales_by_currency||[],"fulfilled_revenue_minor","درآمد مبتنی بر تحویل ثبت‌شده");
      renderOrders();showState("sales-state","داده فروش به‌روز","good");
    }catch(error){showState("sales-state","غیرقابل دسترس","warning");$("global-error").hidden=false;$("global-error").textContent="بخش فروش: "+error.message;if(error.message.includes("دوباره وارد شوید"))logout();}
  }
  function renderInvoices(){
    const filter=$("aging-filter").value,body=$("invoice-rows");body.replaceChildren();
    let rows=state.invoices;
    if(filter==="overdue")rows=rows.filter(x=>x.days_overdue>0);else if(filter)rows=rows.filter(x=>x.aging_bucket===filter);
    if(!rows.length){const tr=el("tr");const td=el("td","empty-state","فاکتوری در این فیلتر وجود ندارد.");td.colSpan=7;tr.append(td);body.append(tr);return;}
    rows.forEach(x=>{
      const tr=el("tr","clickable-row");tr.tabIndex=0;tr.setAttribute("role","button");
      [el("td","mono",x.invoice_number),el("td","",x.customer_name),el("td","",amount(x.outstanding_minor,x.currency)),el("td","",x.currency),el("td","",x.due_date),el("td",x.days_overdue>0?"danger-text":"",number(x.days_overdue)),el("td","",labels[x.aging_bucket]||x.aging_bucket)].forEach(td=>tr.append(td));
      tr.addEventListener("click",()=>showCustomer(x.customer_id,x.customer_name));tr.addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();showCustomer(x.customer_id,x.customer_name);}});body.append(tr);
    });
  }
  async function loadFinance(){
    try{
      const data=await api("/business/finance/aging");state.invoices=data.invoices||[];
      const overdue=state.invoices.filter(x=>x.days_overdue>0),over90=state.invoices.filter(x=>x.aging_bucket==="over_90");
      const currencies=Object.keys(data.totals_by_currency||{});
      $("open-invoices").textContent=number(state.invoices.length);$("overdue-invoices").textContent=number(overdue.length);$("over-90-invoices").textContent=number(over90.length);$("currency-count").textContent=number(currencies.length);
      const totals=Object.entries(data.totals_by_currency||{}).map(([currency,buckets])=>({currency,amount:Object.values(buckets).reduce((a,b)=>a+Number(b||0),0)}));
      renderCurrencyCards("receivable-currency",totals.map(x=>({currency:x.currency,outstanding_minor:x.amount})),"outstanding_minor","مانده کل مطالبات باز");
      renderInvoices();showState("finance-state","داده مالی به‌روز","good");
    }catch(error){showState("finance-state","غیرقابل دسترس","warning");$("global-error").hidden=false;$("global-error").textContent=($("global-error").textContent+" | بخش مالی: "+error.message).trim();if(error.message.includes("دوباره وارد شوید"))logout();}
  }
  function renderProfitability(){
    const data=state.profitability;if(!data)return;
    const products=data.by_product||[],customers=data.by_customer||[];
    $("profit-products").textContent=number(products.length);$("profit-customers").textContent=number(customers.length);
    $("comparable-products").textContent=number(products.filter(x=>x.margin_comparable).length);
    $("uncosted-products").textContent=number(products.filter(x=>!x.margin_comparable).length);
    $("profit-method").textContent=(data.method||"")+" · "+(data.scope_note||"");
    const body=$("profit-rows");body.replaceChildren();
    if(!products.length){const tr=el("tr");const td=el("td","empty-state","هنوز فروش تحویل‌شده‌ای برای تحلیل سودآوری وجود ندارد.");td.colSpan=6;tr.append(td);body.append(tr);return;}
    products.forEach(p=>{
      const tr=el("tr");tr.append(el("td","",p.name),el("td","",number(p.quantity)),el("td","",amount(p.revenue_minor,p.currency)));
      tr.append(el("td","",p.margin_comparable?amount(p.gross_profit_minor,p.currency):"—"));
      tr.append(el("td","",p.margin_comparable&&p.gross_margin_bps!=null?number((p.gross_margin_bps/100).toFixed(2))+"٪":"—"));
      tr.append(el("td",p.margin_comparable?"good-text":"warning-text",p.margin_comparable?"هزینه قابل مقایسه":"هزینه ناقص یا ارز متفاوت"));body.append(tr);
    });
  }
  async function loadProfitability(){
    try{state.profitability=await api("/business/finance/profitability");renderProfitability();showState("profit-state","داده سودآوری به‌روز","good");}
    catch(error){showState("profit-state","غیرقابل دسترس","warning");$("global-error").hidden=false;$("global-error").textContent=($("global-error").textContent+" | سودآوری: "+error.message).trim();if(error.message.includes("دوباره وارد شوید"))logout();}
  }
  async function showOrder(orderId){
    try{
      const data=await api("/business/sales-orders/"+encodeURIComponent(orderId));$("detail-title").textContent="سفارش "+data.id;
      const root=$("detail-content");root.replaceChildren();
      root.append(el("p","muted","وضعیت: "+(labels[data.status]||data.status)+" · ارز: "+data.currency));
      const table=el("table");const head=el("tr");["شناسه محصول","مقدار سفارش","تحویل‌شده","قیمت واحد خرد"].forEach(x=>head.append(el("th","",x)));table.append(head);
      (data.lines||[]).forEach(line=>{const tr=el("tr");[line.product_id,number(line.ordered_quantity),number(line.fulfilled_quantity),number(line.unit_price_minor)].forEach(x=>tr.append(el("td","",String(x))));table.append(tr);});root.append(table);
      root.append(el("p","tiny muted","ثبت‌کننده: "+data.created_by+" · تأییدکننده: "+(data.approved_by||"هنوز تأیید نشده")+" · زمان ثبت: "+new Date(data.created_at*1000).toLocaleString("fa-IR")));
      root.append(el("p","tiny muted","سوابق تحویل: "+number((data.fulfillments||[]).length)+" ردیف بچ. تأیید سفارش موجودی را رزرو نمی‌کند؛ موجودی قابل فروش و تخصیص بچ در مرحله تحویل توسط هسته انبار کنترل می‌شود."));
      if(data.status==="draft"){
        const approval=el("section","approval-review");
        approval.append(el("h4","","بررسی و تأیید سفارش"));
        approval.append(el("p","muted","تأیید فقط برای کاربر مجاز دیگری امکان‌پذیر است. هسته سامانه تأیید سفارش توسط ایجادکننده را رد می‌کند و سقف اعتبار را در لحظه تأیید کنترل می‌کند."));
        try{
          const credit=await api("/business/customers/"+encodeURIComponent(data.customer_id)+"/credit-position");
          const creditLine=el("p","credit-position");
          creditLine.textContent="وضعیت اعتبار مشتری · سقف: "+amount(credit.credit_limit_minor,credit.currency)+" · درگیری اعتبار: "+amount(credit.total_exposure_minor,credit.currency)+" · اعتبار باقی‌مانده: "+amount(credit.available_credit_minor,credit.currency);
          approval.append(creditLine);
          if(credit.over_limit)approval.append(el("p","warning-text","هشدار: میزان درگیری اعتبار از سقف تعیین‌شده بیشتر است."));
        }catch(error){
          approval.append(el("p","tiny muted",error.message.includes("credit terms are not configured")?"برای این مشتری شرایط اعتبار ثبت نشده است؛ کنترل نهایی اعتبار طبق تنظیمات هسته انجام می‌شود.":"وضعیت اعتبار قابل مشاهده نیست: "+error.message));
        }
        const approve=el("button","button primary","تأیید سفارش با کنترل مستقل");
        approve.type="button";
        approve.addEventListener("click",async()=>{
          if(!window.confirm("سفارش "+orderId+" تأیید شود؟ این اقدام وضعیت سفارش را تغییر می‌دهد و در دفترکل حسابرسی ثبت خواهد شد. تأییدکننده باید شخصی غیر از ایجادکننده باشد."))return;
          approve.disabled=true;approve.textContent="در حال بررسی و تأیید…";
          try{
            await api("/business/sales-orders/"+encodeURIComponent(orderId)+"/approve",{method:"POST"});
            await loadSales();await showOrder(orderId);
          }catch(error){approve.disabled=false;approve.textContent="تأیید سفارش با کنترل مستقل";window.alert("تأیید انجام نشد: "+error.message);}
        });
        approval.append(approve);root.append(approval);
      }
      if(data.status==="fulfilled"){
        const action=el("button","button primary","صدور فاکتور برای این سفارش");
        action.type="button";
        action.addEventListener("click",async()=>{
          const invoiceNumber=window.prompt("شماره فاکتور را وارد کنید:");
          if(!invoiceNumber||!invoiceNumber.trim())return;
          if(!window.confirm("فاکتور برای سفارش تحویل‌شده "+orderId+" با شماره "+invoiceNumber.trim()+" صادر شود؟ این عملیات در سوابق مالی ثبت می‌شود."))return;
          action.disabled=true;
          try{
            await api("/business/invoices",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({invoice_id:"INV-"+crypto.randomUUID().replaceAll("-",""),invoice_number:invoiceNumber.trim(),sales_order_id:orderId})});
            action.textContent="فاکتور صادر شد";
            await loadDashboard();
            const invoice=state.invoices.find(x=>x.sales_order_id===orderId);
            if(invoice)await showCustomer(invoice.customer_id,invoice.customer_name);
          }catch(error){window.alert("صدور فاکتور انجام نشد: "+error.message);action.disabled=false;}
        });
        root.append(action);
      }
      $("detail-panel").hidden=false;$("detail-panel").scrollIntoView({behavior:"smooth",block:"start"});
    }catch(error){$("global-error").hidden=false;$("global-error").textContent="جزئیات سفارش: "+error.message;}
  }
  async function showCustomer(customerId,name){
    try{
      const data=await api("/business/customers/"+encodeURIComponent(customerId)+"/statement");$("detail-title").textContent="صورت‌حساب مشتری · "+name;
      const root=$("detail-content");root.replaceChildren();
      const summary=Object.entries(data.totals_by_currency||{}).map(([currency,t])=>currency+": صورتحساب "+amount(t.invoiced_minor,currency)+" · وصول "+amount(t.paid_minor,currency)+" · مانده "+amount(t.outstanding_minor,currency)).join(" | ");
      root.append(el("p","muted",summary||"صورت‌حسابی ثبت نشده است."));
      const credit=el("form","workflow-form");credit.append(el("h4","","تنظیم سقف اعتبار مشتری"));
      const creditLimit=el("input");creditLimit.type="number";creditLimit.min="0";creditLimit.step="1";creditLimit.required=true;creditLimit.placeholder="سقف اعتبار به واحد خرد";
      const terms=el("input");terms.type="number";terms.min="0";terms.max="365";terms.step="1";terms.required=true;terms.placeholder="مهلت پرداخت (روز)";
      const currency=el("select");["EUR","USD","GBP","IRR","AED"].forEach(code=>{const option=el("option","",code);option.value=code;currency.append(option);});
      const saveCredit=el("button","button secondary","ذخیره شرایط اعتبار");saveCredit.type="submit";
      credit.append(creditLimit,terms,currency,saveCredit);
      credit.addEventListener("submit",async event=>{
        event.preventDefault();
        if(!window.confirm("شرایط اعتبار این مشتری به‌روزرسانی شود؟ تغییر در دفترکل حسابرسی ثبت خواهد شد."))return;
        saveCredit.disabled=true;
        try{
          await api("/business/customers/"+encodeURIComponent(customerId)+"/credit-terms",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({credit_limit_minor:Number(creditLimit.value),payment_terms_days:Number(terms.value),currency:currency.value})});
          window.alert("شرایط اعتبار با موفقیت ذخیره شد.");
        }catch(error){window.alert("ذخیره شرایط اعتبار انجام نشد: "+error.message);}
        finally{saveCredit.disabled=false;}
      });
      root.append(credit);
      api("/business/customers/"+encodeURIComponent(customerId)+"/credit-position").then(position=>{
        creditLimit.value=String(position.credit_limit_minor);
        terms.value=String(position.payment_terms_days);
        currency.value=position.currency;
      }).catch(()=>{});
      const table=el("table");const head=el("tr");["فاکتور","وضعیت","کل خرد","پرداخت‌شده خرد","مانده خرد","سررسید","عملیات"].forEach(x=>head.append(el("th","",x)));table.append(head);
      (data.invoices||[]).forEach(i=>{
        const tr=el("tr");[i.invoice_number,i.status,number(i.subtotal_minor),number(i.paid_minor),number(i.outstanding_minor),i.due_date].forEach(x=>tr.append(el("td","",String(x))));
        const operation=el("td");
        if(i.outstanding_minor>0&&["open","partially_paid"].includes(i.status)){
          const pay=el("button","button subtle","ثبت دریافت وجه");pay.type="button";
          let pendingPayment=null;
          pay.addEventListener("click",async()=>{
            if(!pendingPayment){
              const raw=window.prompt("مبلغ دریافتی به واحد خرد "+i.currency+" را وارد کنید:",String(i.outstanding_minor));
              if(raw===null)return;
              if(!/^\\d+$/.test(raw)||Number(raw)<=0||Number(raw)>i.outstanding_minor){window.alert("مبلغ باید عدد صحیح مثبت و حداکثر برابر مانده فاکتور باشد.");return;}
              const reference=window.prompt("شناسه/مرجع بانکی پرداخت را وارد کنید:");
              if(!reference||!reference.trim())return;
              pendingPayment={payment_id:"PAY-"+crypto.randomUUID().replaceAll("-",""),invoice_id:i.invoice_id,amount_minor:Number(raw),payment_reference:reference.trim(),idempotency_key:"PAYKEY-"+crypto.randomUUID().replaceAll("-","")};
            }else if(!window.confirm("تلاش مجدد با همان شناسه و مشخصات پرداخت قبلی انجام شود؟\nمبلغ: "+amount(pendingPayment.amount_minor,i.currency)+"\nمرجع: "+pendingPayment.payment_reference))return;
            if(!window.confirm("دریافت "+amount(pendingPayment.amount_minor,i.currency)+" برای فاکتور "+i.invoice_number+" ثبت شود؟"))return;
            pay.disabled=true;
            try{
              await api("/business/payments",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(pendingPayment)});
              pendingPayment=null;
              await loadDashboard();await showCustomer(customerId,name);
            }catch(error){window.alert("ثبت پرداخت تأیید نشد. برای جلوگیری از ثبت تکراری، تلاش بعدی با همان شناسه انجام می‌شود. جزئیات: "+error.message);pay.textContent="تلاش مجدد پرداخت";pay.disabled=false;}
          });
          operation.append(pay);
        }else operation.textContent="—";
        tr.append(operation);table.append(tr);
      });root.append(table);
      $("detail-panel").hidden=false;$("detail-panel").scrollIntoView({behavior:"smooth",block:"start"});
    }catch(error){$("global-error").hidden=false;$("global-error").textContent="صورت‌حساب مشتری: "+error.message;}
  }
  async function loadDashboard(){
    $("global-error").hidden=true;$("global-error").textContent="";$("refresh").disabled=true;
    await Promise.all([loadSales(),loadFinance(),loadProfitability()]);
    $("updated-at").textContent=new Date().toLocaleString("fa-IR");$("refresh").disabled=false;
  }
  $("login-form").addEventListener("submit",login);$("refresh").addEventListener("click",async()=>{await loadDashboard();await loadProductCatalog();});$("logout").addEventListener("click",logout);
  $("customer-create-form").addEventListener("submit",createCustomer);
  $("sales-order-create-form").addEventListener("submit",createSalesOrder);
  $("order-search").addEventListener("input",renderOrders);$("aging-filter").addEventListener("change",renderInvoices);
  $("close-detail").addEventListener("click",()=>{$("detail-panel").hidden=true;});
  if(state.token){setAuthenticated(true);loadDashboard();loadProductCatalog();}else setAuthenticated(false);
})();