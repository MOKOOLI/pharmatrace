# 💊 PharmaTrace

**Tamper-evident pharmaceutical traceability + ML counterfeit detection + n8n alerting.**

![python](https://img.shields.io/badge/python-3.11%2B-blue) ![tests](https://img.shields.io/badge/tests-24%20passing-brightgreen) ![security](https://img.shields.io/badge/OWASP%20API%20Top%2010-tested-orange) ![license](https://img.shields.io/badge/license-MIT-lightgrey)

Counterfeit medicines are a $200B+ problem. PharmaTrace tracks every box from manufacturer → distributor → pharmacy → patient,
stores every custody event in a **hash-chained ledger** (any edit or deletion is detectable), and runs **rule-based + IsolationForest**
detection on public QR scans to catch cloned serials, resellers, and counterfeit batches in the wild. Alerts go to regulators via **n8n** (Telegram + email).

> Built as a reference MVP for the *"Medical Supply Chain Management & Pharmaceutical Traceability Platform"* brief.

---

## ✨ Features

| Area | What it does |
|---|---|
| **Traceability** | GS1-style IDs (GTIN check digit + random serial), drug registration, regulator approval, unit minting, custody transfer, dispensing |
| **Audit ledger** | Append-only SHA-256 hash chain; `verify()` pinpoints the exact row that was modified, deleted, or reordered |
| **Public verification** | `GET /verify/{uid}` for patients: authentic / unknown (counterfeit) / already dispensed / expired |
| **Security** | PBKDF2 (600k iter), HMAC-signed expiring tokens, deny-by-default RBAC, object-level ownership checks (anti-IDOR), parameterized SQL, security headers, non-root read-only container |
| **Data science** | Impossible-travel, scan-burst, counterfeit-cluster rules + IsolationForest on per-serial behavioural features |
| **Automation** | n8n workflow: hourly anomaly report + ledger integrity check → Telegram / email |
| **DevSecOps** | GitHub Actions: ruff, pytest, bandit (SAST), pip-audit (SCA) |

## Unified organization workspace

The new `/workspace` entry point provides a single authenticated launchpad for the procurement and quality command centers, public medicine verification, API health and tamper-evident ledger integrity checks. It reuses the existing organization login and same-origin session token; it does not fabricate summary KPIs or bypass module permissions.

## Customer recall response portal

The commercial quality workflow includes a bilingual English/Persian customer-facing recall response page at `/portal/recalls`. Recall owners can issue short-lived, revocable bearer credentials scoped to one customer and one recalled batch. The portal exposes only that recall/batch context and accepts customer-reported acknowledgement or disposition responses. Credentials are stored as SHA-256 hashes, and submissions are written to the append-only recall response history and audit ledger.

Portal access APIs:
- `POST /business/recalls/{recall_id}/portal-links` — issue a 5-minute to 7-day scoped link (default 72 hours).
- `POST /portal/recalls/access` — validate a credential and retrieve its restricted recall view.
- `POST /portal/recalls/respond` — submit a customer response.
- `POST /business/recall-portal-links/{link_id}/revoke` — revoke access.

- `GET /business/recalls/{recall_id}/export.csv` — download a tenant-scoped reconciliation CSV with affected shipments and each customer's latest recorded response.

The CSV is intended for operational reconciliation and follow-up. It uses spreadsheet-formula escaping for untrusted text fields and is returned with `Cache-Control: no-store`. It contains recorded shipment quantities and customer-reported statuses, not proof of physical delivery, destruction, or regulatory closure.

The portal is included in the Docker image. Link creation currently returns `delivery_status=not_sent`: no email/SMS provider is configured or invoked. The credential must be delivered through an approved secure channel. It is not identity proofing, proof of delivery, or independent verification of customer-reported stock disposition. See [the recall workflow guide](docs/RETURNS_RECALL_WORKFLOW.md) for security and operational boundaries.

## 🏗 Architecture

```mermaid
flowchart LR
  M[Manufacturer] -->|mint / transfer| API
  D[Distributor] -->|transfer| API
  P[Pharmacy] -->|transfer / dispense| API
  R[Regulator] -->|approve / audit| API
  C[Patient QR scan] -->|/verify| API
  API[FastAPI + RBAC] --> S[(SQLite / Postgres)]
  API --> L[(Hash-chained ledger)]
  S --> A[Anomaly engine<br/>rules + IsolationForest]
  N[n8n hourly] -->|/analytics/report<br/>/ledger/verify| API
  N --> T[Telegram]
  N --> E[Email]
```

## 🚀 Quick start

```bash
git clone https://github.com/<you>/pharmatrace && cd pharmatrace
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q                               # 24 tests: core, security, ML
uvicorn pharmatrace.api.main:app --reload   # docs at http://localhost:8000/docs
```

**Docker (API + n8n):**
```bash
cp .env.example .env    # set PHARMATRACE_SECRET
docker compose up --build
# n8n: http://localhost:5678 -> Import -> n8n/counterfeit_alert_workflow.json
```

**Data science demo:**
```bash
python scripts/generate_synthetic_data.py --out data/scans.csv
python scripts/run_analysis.py
```
Sample output on 2,000 units / 5,336 scans with injected fraud (25 cloned, 15 burst, 40 fake serials):
```
 rule_flags: {'impossible_travel': 18, 'scan_burst': 15}
 unknown_clusters: [{'cell': '25.2,55.3', 'unknown_scans': 34}, ...]
 recall: 1.0   precision: 0.667
```

## 🔐 Security model

See [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md). Every control has a regression test in [`tests/test_security.py`](tests/test_security.py):

| OWASP API 2023 | Test |
|---|---|
| API1 BOLA / IDOR | can't transfer a unit you don't hold; rival can't mint on your GTIN |
| API2 Broken auth | forged role, wrong key, expired, malformed tokens rejected |
| API5 Function-level auth | pharmacy can't approve drugs; manufacturer can't read audit |
| Injection | classic SQLi payloads on public endpoint are inert |
| Integrity | modified / deleted ledger rows detected at exact `seq` |

## 📡 API

| Method | Path | Role |
|---|---|---|
| POST | `/auth/signup`, `/auth/login` | public (regulators provisioned out-of-band) |
| POST | `/drugs` | manufacturer |
| POST | `/drugs/{gtin}/approve` | regulator |
| POST | `/units` | owning manufacturer |
| POST | `/units/{uid}/transfer` | current custodian |
| POST | `/units/{uid}/dispense` | pharmacy custodian |
| GET | `/units/{uid}/history` | regulator |
| GET | `/verify/{uid}` | **public** |
| GET | `/ledger/verify`, `/analytics/report` | regulator |

## 🗺 Roadmap
- [ ] PostgreSQL + Alembic migrations, row-level security
- [ ] Rate limiting on `/verify` (anti-enumeration)
- [ ] Merkle-root anchoring of the ledger to a public timestamping service
- [ ] React dashboard for regulators (map of counterfeit clusters)
- [ ] EPCIS 2.0 event export

## 📁 Structure
```
pharmatrace/
  core/        security.py  identifiers.py  ledger.py  service.py
  analytics/   anomaly.py
  api/         main.py
n8n/           counterfeit_alert_workflow.json
scripts/       generate_synthetic_data.py  run_analysis.py
tests/         test_core.py  test_security.py  test_anomaly.py
docs/          THREAT_MODEL.md  PROPOSAL_FA.md
```

## License
MIT


### Quality Command Center
- Open the authenticated quality operations dashboard at `/quality/dashboard`.
- Sign in with an existing organization account. Dashboard API requests use the issued bearer token; the browser retains it only for the current tab session.
- The recall register supports search and status/severity filters, per-recall response coverage and outstanding customer/batch counts, detail inspection, and CSV reconciliation download.
- Dashboard page assets use a restrictive same-origin Content Security Policy and `Cache-Control: no-store`. The dashboard API remains tenant-scoped and requires `recall:read`.
- The dashboard summarizes up to 200 recent recall records. Customer-reported quarantine, returns and destruction are not independently verified evidence of physical disposition or regulatory closure.


### Supplier & Procurement Intelligence
- `GET /business/procurement/supplier-intelligence` returns an organization-scoped supplier register with qualification status, purchase-order status counts, ordered/received/outstanding units, receipt batch-status snapshots and same-product/same-currency weighted purchase-price comparisons.
- The endpoint requires the read-only `procurement:read` permission. It does not expose another organization's supplier or procurement data.
- Delivery-timeliness scoring uses only purchase orders with recorded expected delivery dates and past-due reporting dates. Undated legacy orders are excluded. No supplier rejection rate is fabricated: receipt-level quality disposition history is not yet available. Batch status is shown only as a current snapshot, not as a supplier quality verdict.
- Price benchmarks compare quantity-weighted PO line prices only for the same product and currency. No FX conversion or opaque composite supplier score is inferred.


### Procurement Intelligence Dashboard
- `GET /procurement/dashboard` serves the authenticated Persian procurement dashboard; its local JavaScript and CSS assets are served under `/procurement/dashboard.js` and `/procurement/dashboard.css`.
- The dashboard uses the existing organization login flow and keeps the bearer token in tab-scoped session storage. It calls `GET /business/procurement/supplier-intelligence` and provides supplier search, qualification filters, purchase-order status summaries, receipt/batch status snapshots and same-product/same-currency price comparisons.
- Procurement dashboard routes use restrictive Content Security Policy and `Cache-Control: no-store`. The UI uses DOM text nodes for supplier-provided values.
- Price amounts are displayed in the API's minor currency units; no conversion or FX assumptions are made. Delivery timeliness and supplier rejection rates remain explicitly unscored until the required source data is captured.

 
### Purchase-order delivery performance
- Purchase orders now accept optional `expected_delivery_date` in strict `YYYY-MM-DD` format. Existing databases are migrated additively when the business core initializes; existing purchase orders remain undated and are excluded from delivery scoring.
- Added organization-authenticated supplier and procurement workflow routes: `POST /business/suppliers`, `PUT /business/suppliers/{supplier_id}/qualification`, `POST /business/purchase-orders`, `GET /business/purchase-orders/{order_id}`, `POST /business/purchase-orders/{order_id}/approve`, and `POST /business/purchase-orders/{order_id}/lines/{line_id}/receipts`.
- Supplier delivery performance is calculated only for approved/non-cancelled orders whose expected date is earlier than the UTC reporting date. On-time units are receipt quantities timestamped on or before the expected date; outstanding units on past-due open orders are reported separately. Orders without a due date are excluded, not treated as late.

 
### Saleable-stock and shortage early warning
- `GET /business/procurement/stock-risk` exposes the existing replenishment baseline under `procurement:read` for procurement users; the finance replenishment route remains protected by `finance:read`.
- Saleable availability now includes only released, unexpired batches and subtracts reservations on those batches. Quarantined, recalled, blocked and expired quantities are reported separately and excluded from saleable stock.
- The report also exposes physical on-hand/reserved quantities, saleable on-hand/reserved quantities, excluded quantities, and released units expiring within 30 days. Product-level alerts flag excluded stock and potential saleable-stock shortages.
- Demand remains based on fulfilled units over the selected trailing window. The output is a transparent operational baseline, not a statistical forecast or automatic purchase instruction.
- The Procurement Intelligence dashboard includes an early-warning panel for reorder candidates, excluded stock and near-expiry stock.

- Shortage risk now offsets projected demand with only outstanding quantities on approved/partially received purchase orders from currently approved suppliers whose expected delivery dates fall on or before the configured lead-time cutoff. Overdue, undated and orders from suppliers no longer approved are disclosed separately and never counted as dependable inbound stock.
- The replenishment response reports confirmed incoming units due within lead time, projected available units after those receipts, and projected days of cover. Suggested reorder quantity is calculated after this conservative inbound adjustment; this is still a deterministic planning baseline, not a forecast of delivery certainty.

 
### Product sourcing concentration intelligence
- `GET /business/procurement/supplier-concentration?window_days=365` reports product-level sourcing concentration for a tenant-scoped 30–730 day window and requires `procurement:read`.
- Concentration is calculated from ordered units on approved, non-draft/non-cancelled purchase orders from currently approved suppliers. The response identifies single-source products, high/moderate concentration, the leading supplier's share, and alternative suppliers that also have approved status and recent order history.
- An alternative's historical order record does not prove present capacity, availability, delivery performance, product equivalence or regulatory interchangeability. This is a sourcing-exposure indicator, not a composite supplier risk score.
- The Procurement Intelligence dashboard displays single-source exposure and evidence-backed alternative suppliers. No cross-currency price comparisons or inferred supplier capacity are used.

### Explainable procurement decision engine
- `GET /business/procurement/decision-engine` provides organization-scoped purchase recommendations under `procurement:read`.
- Reuses the saleable-stock replenishment baseline, subtracting only approved inbound quantities from currently approved suppliers with delivery dates inside the configured lead-time horizon.
- For products below their reorder point, supplier candidates are drawn only from currently approved suppliers with recorded purchase orders for the exact same product.
- Quantity-weighted historical purchase prices are compared only within one currency. If multiple currencies exist, the engine deliberately withholds a ranked supplier candidate rather than inferring FX.
- Delivery evidence is shown only where expected dates and receipt timestamps exist; missing delivery history remains explicitly unknown.
- The dashboard displays proposed quantity, projected stock, reorder point, historical price candidate and delivery evidence. It does not create purchase orders or claim current supplier capacity, quality, availability or landed cost.
- The recommendation is deterministic operational decision support based on fulfilled-unit run rate, not an ML forecast. Review seasonality, promotions, stock-outs, supplier capacity, product equivalence and final landed cost before placing an order.

### RFQ supplier quotation workflow
- Added organization-scoped RFQ records and invitations for 1–100 currently approved suppliers, with product, requested quantity, currency and closing date.
- Added internal staff-entered supplier quote capture: one quote per invited supplier per RFQ, exact RFQ currency, non-negative minor-unit price, minimum order quantity, lead-time days, validity date and notes.
- Quote comparison exposes eligibility based on current supplier qualification, matching currency, unexpired quote and minimum order quantity not exceeding the RFQ quantity. No FX conversion or landed-cost assumptions are made.
- Awarding a quote creates a **draft** purchase order with the quoted unit price and a lead-time-derived expected delivery date. The existing independent second-person PO approval remains mandatory; the RFQ workflow never auto-approves or places an order.
- Every RFQ creation, quote submission and award is written to the tamper-evident audit ledger. All records and routes are organization-scoped and use existing procurement permissions.
- Dashboard includes RFQ creation, invited-supplier selection, internal quote entry, quote comparison and draft-PO award.
- No supplier-facing portal, outbound email, external quotation delivery or supplier identity verification is claimed in this increment. The UI clearly identifies quote entry as internal staff recording.
- Price comparisons exclude undocumented freight, tax, rebates and other landed costs; quote prices are not represented as final landed cost.


### Live executive overview
After organization sign-in, the workspace queries the existing quality command center, procurement decision engine, receivables aging, and profitability APIs independently. The cards are role-aware: forbidden modules remain unavailable rather than showing zero. Finance values are not combined across currencies; profitability only counts products with comparable same-currency cost evidence. Procurement suggestions do not create orders, and customer-reported recall dispositions are not treated as verified physical outcomes.


### Sales & Finance Command Center
- Add a dedicated Persian RTL commercial dashboard at `/commercial/dashboard`, linked from the organization workspace.
- Add a tenant-scoped, read-only `GET /business/sales/command-center` endpoint protected by `sales:read`; it reports customer counts, order status counts, currency-separated ordered value and fulfilled revenue, plus the 50 most recent orders.
- The sales snapshot defines revenue as fulfilled units multiplied by sales-order line prices; it does not represent paid invoices or cash receipts.
- The dashboard independently loads sales, receivables aging and profitability APIs, so role-specific permission failures in one section do not fabricate values in another.
- Show invoice aging buckets and outstanding amounts by currency without FX conversion; show gross margin only where cost coverage and currency comparability are complete.
- Add order detail and customer statement drill-down using existing tenant-scoped read endpoints. No new order, invoice or payment writes are initiated by the dashboard.
- Add restrictive CSP and `Cache-Control: no-store` for commercial dashboard assets, plus tests for asset security headers, workspace navigation, sales summary semantics, tenant isolation and permission enforcement.
- Financial values are displayed in the stored minor currency units, explicitly labelled; this dashboard is operational reporting, not statutory accounting or a general ledger.
