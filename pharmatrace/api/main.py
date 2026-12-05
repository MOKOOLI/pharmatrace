"""FastAPI layer. Run: uvicorn pharmatrace.api.main:app --reload"""
from __future__ import annotations

import csv
import io
import os
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, constr

from pharmatrace.core.business import BusinessCore, BusinessError
from pharmatrace.core.finance import FinanceCore
from pharmatrace.core.identity import IdentityStore
from pharmatrace.core.quality import QualityCore
from pharmatrace.core.sales import SalesCore
from pharmatrace.core.security import AuthError, Role, TokenSigner
from pharmatrace.core.service import DomainError, TraceService

app = FastAPI(title="PharmaTrace", version="0.1.0",
              description="Tamper-evident pharmaceutical traceability API")
svc = TraceService(os.getenv("PHARMATRACE_DB", "pharmatrace.db"))
signer = TokenSigner(os.getenv("PHARMATRACE_SECRET"), ttl_seconds=3600)
identity = IdentityStore(svc.conn, signer)
business = BusinessCore(svc.conn, svc.ledger)
sales = SalesCore(svc.conn, svc.ledger, business)
quality = QualityCore(svc.conn, svc.ledger, business)
finance = FinanceCore(svc.conn, svc.ledger, business)


@app.exception_handler(AuthError)
async def _auth(_: Request, exc: AuthError):
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(DomainError)
async def _domain(_: Request, exc: DomainError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(BusinessError)
async def _business(_: Request, exc: BusinessError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})

@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    csp = "default-src 'none'; frame-ancestors 'none'"
    if request.url.path in {"/portal/recalls", "/workspace"} or request.url.path.startswith(("/quality/", "/procurement/", "/workspace/", "/commercial/")):
        csp = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    resp.headers.update({
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": csp,
        "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    })
    if request.url.path in {"/portal/recalls", "/workspace"} or request.url.path.startswith(("/quality/", "/procurement/", "/workspace/", "/commercial/")):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def claims(authorization: str = Header(...)) -> dict:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    try:
        token_claims = signer.verify(authorization[7:])
        return identity.validate_claims(token_claims)
    except AuthError as e:
        raise HTTPException(401, str(e))


Str = constr(strip_whitespace=True, min_length=1, max_length=128)


class SignupIn(BaseModel):
    invitation_token: constr(min_length=20, max_length=256)
    username: Str
    password: constr(min_length=10, max_length=256)


class InvitationIn(BaseModel):
    role: Role
    ttl_seconds: int = Field(default=86400, ge=300, le=604800)


class LoginIn(BaseModel):
    username: Str
    password: str
    org_id: Str


class SupplierIn(BaseModel):
    supplier_id: Str
    legal_name: constr(min_length=1, max_length=200)
    license_ref: constr(max_length=120) | None = None

class SupplierQualificationIn(BaseModel):
    status: str

class PurchaseOrderLineIn(BaseModel):
    product_id: Str
    quantity: int = Field(ge=1, le=1_000_000)
    unit_price_minor: int = Field(ge=0, le=1000000000000)

class PurchaseOrderIn(BaseModel):
    order_id: Str
    supplier_id: Str
    lines: list[PurchaseOrderLineIn] = Field(min_length=1, max_length=200)
    currency: str = 'EUR'
    expected_delivery_date: constr(pattern=r"^\d{4}-\d{2}-\d{2}$") | None = None

class ProcurementRFQIn(BaseModel):
    rfq_id: Str
    product_id: Str
    requested_quantity: int = Field(ge=1, le=1_000_000)
    currency: str = "EUR"
    closing_date: constr(pattern=r"^\d{4}-\d{2}-\d{2}$")
    supplier_ids: list[Str] = Field(min_length=1, max_length=100)


class ProcurementRFQQuoteIn(BaseModel):
    unit_price_minor: int = Field(ge=0, le=1_000_000_000_000)
    currency: str = "EUR"
    minimum_order_quantity: int = Field(ge=1, le=1_000_000)
    lead_time_days: int = Field(ge=1, le=730)
    valid_until: constr(pattern=r"^\d{4}-\d{2}-\d{2}$")
    notes: constr(max_length=1000) = ""


class ProcurementRFQAwardIn(BaseModel):
    quote_id: Str
    order_id: Str


class GoodsReceiptIn(BaseModel):
    warehouse_id: Str
    batch_id: Str
    lot: Str
    expiry: Str
    quantity: int = Field(ge=1, le=1_000_000)
    idempotency_key: Str

class CustomerIn(BaseModel):
    customer_id: Str
    legal_name: constr(min_length=1, max_length=200)
    customer_type: str = "pharmacy"


class SalesOrderLineIn(BaseModel):
    product_id: Str
    quantity: int = Field(ge=1, le=1_000_000)
    unit_price_minor: int = Field(ge=0, le=1000000000000)


class SalesOrderIn(BaseModel):
    order_id: Str
    customer_id: Str
    lines: list[SalesOrderLineIn] = Field(min_length=1, max_length=200)
    currency: str = "EUR"


class SalesFulfillmentIn(BaseModel):
    warehouse_id: Str
    idempotency_key: Str


class RecallIn(BaseModel):
    recall_id: Str
    batch_ids: list[Str] = Field(min_length=1, max_length=500)
    reason: constr(min_length=1, max_length=1000)
    severity: str = "high"


class RecallPortalLinkIn(BaseModel):
    customer_id: Str
    batch_id: Str
    ttl_seconds: int = Field(default=259200, ge=300, le=604800)


class RecallPortalAccessIn(BaseModel):
    token: constr(min_length=32, max_length=128)


class RecallPortalResponseIn(BaseModel):
    token: constr(min_length=32, max_length=128)
    response_status: constr(pattern=r"^(acknowledged|unable_to_contact|no_stock|quarantined|return_initiated|reported_destroyed)$")
    quantity_on_hand: int = Field(default=0, ge=0, le=1_000_000)
    quantity_quarantined: int = Field(default=0, ge=0, le=1_000_000)
    quantity_return_initiated: int = Field(default=0, ge=0, le=1_000_000)
    quantity_reported_destroyed: int = Field(default=0, ge=0, le=1_000_000)
    evidence_reference: constr(max_length=160) | None = None
    notes: constr(max_length=1000) = ""
    idempotency_key: Str


class RecallCustomerResponseIn(BaseModel):
    customer_id: Str
    batch_id: Str
    response_status: constr(pattern=r"^(acknowledged|unable_to_contact|no_stock|quarantined|return_initiated|reported_destroyed)$")
    quantity_on_hand: int = Field(default=0, ge=0, le=1_000_000)
    quantity_quarantined: int = Field(default=0, ge=0, le=1_000_000)
    quantity_return_initiated: int = Field(default=0, ge=0, le=1_000_000)
    quantity_reported_destroyed: int = Field(default=0, ge=0, le=1_000_000)
    evidence_reference: constr(max_length=160) | None = None
    notes: constr(max_length=1000) = ""
    idempotency_key: Str


class CustomerReturnIn(BaseModel):
    return_id: Str
    sales_order_id: Str
    sales_order_line_id: Str
    batch_id: Str
    quantity: int = Field(ge=1, le=1_000_000)
    reason: constr(min_length=1, max_length=500)


class ReturnReviewIn(BaseModel):
    decision: str


class CreditTermsIn(BaseModel):
    credit_limit_minor: int = Field(ge=0, le=1000000000000000)
    payment_terms_days: int = Field(ge=0, le=365)
    currency: str = "EUR"


class InvoiceIssueIn(BaseModel):
    invoice_id: Str
    invoice_number: Str
    sales_order_id: Str


class PaymentIn(BaseModel):
    payment_id: Str
    invoice_id: Str
    amount_minor: int = Field(gt=0, le=1000000000000000)
    payment_reference: constr(min_length=1, max_length=120)
    idempotency_key: Str


class LandedCostIn(BaseModel):
    category: str
    amount_minor: int = Field(gt=0, le=1000000000000000)
    currency: str
    reference: constr(min_length=1, max_length=120)
    description: constr(min_length=1, max_length=500)
    idempotency_key: Str


class DrugIn(BaseModel):
    gtin: constr(pattern=r"^\d{8}$|^\d{12,14}$")
    name: Str


class UnitsIn(BaseModel):
    gtin: constr(pattern=r"^\d{8}$|^\d{12,14}$")
    lot: Str
    expiry: constr(pattern=r"^\d{4}-\d{2}-\d{2}$")
    count: int = Field(ge=1, le=10_000)


class TransferIn(BaseModel):
    to_org: Str


@app.post("/org/invitations", status_code=201)
def create_invitation(body: InvitationIn, c: dict = Depends(claims)):
    token = identity.create_invitation(c, body.role, body.ttl_seconds)
    return {"invitation_token": token, "expires_in": body.ttl_seconds}


@app.post("/auth/signup", status_code=201)
def signup(body: SignupIn):
    # Public signup only consumes a single-use invitation. Role and org are never client-selected.
    identity.accept_invitation(body.invitation_token, body.username, body.password)
    return {"ok": True}


@app.post("/auth/login")
def login(body: LoginIn):
    try:
        token = identity.authenticate(body.username, body.password, body.org_id)
    except AuthError:
        raise HTTPException(401, "invalid credentials")
    return {"access_token": token, "token_type": "bearer"}


@app.post("/business/suppliers", status_code=201)
def register_supplier(body: SupplierIn, c: dict = Depends(claims)):
    business.register_supplier(c, c["org"], body.supplier_id, body.legal_name, body.license_ref)
    return {"ok": True}


@app.put("/business/suppliers/{supplier_id}/qualification")
def qualify_supplier(supplier_id: str, body: SupplierQualificationIn, c: dict = Depends(claims)):
    business.qualify_supplier(c, c["org"], supplier_id, body.status)
    return {"ok": True}


@app.post("/business/purchase-orders", status_code=201)
def create_purchase_order(body: PurchaseOrderIn, c: dict = Depends(claims)):
    business.create_purchase_order(
        c, c["org"], body.order_id, body.supplier_id,
        [line.model_dump() for line in body.lines], body.currency,
        body.expected_delivery_date,
    )
    return {"ok": True}


@app.get("/business/purchase-orders/{order_id}")
def get_purchase_order(order_id: str, c: dict = Depends(claims)):
    return business.purchase_order(c, c["org"], order_id)


@app.post("/business/purchase-orders/{order_id}/approve")
def approve_purchase_order(order_id: str, c: dict = Depends(claims)):
    business.approve_purchase_order(c, c["org"], order_id)
    return {"ok": True}


@app.post("/business/purchase-orders/{order_id}/lines/{line_id}/receipts", status_code=201)
def receive_purchase_order_line(order_id: str, line_id: str, body: GoodsReceiptIn, c: dict = Depends(claims)):
    receipt_id = business.receive_purchase_order_line(
        c, c["org"], order_id, line_id, body.warehouse_id, body.batch_id,
        body.lot, body.expiry, body.quantity, body.idempotency_key,
    )
    return {"receipt_id": receipt_id}


@app.post("/business/procurement/rfqs", status_code=201)
def create_procurement_rfq(body: ProcurementRFQIn, c: dict = Depends(claims)):
    business.create_rfq(
        c, c["org"], body.rfq_id, body.product_id, body.requested_quantity,
        body.currency, body.closing_date, body.supplier_ids,
    )
    return {"ok": True, "rfq_id": body.rfq_id}


@app.get("/business/procurement/rfqs/{rfq_id}")
def get_procurement_rfq(rfq_id: str, c: dict = Depends(claims)):
    return business.rfq_detail(c, c["org"], rfq_id)


@app.post("/business/procurement/rfqs/{rfq_id}/quotes/{supplier_id}", status_code=201)
def submit_procurement_rfq_quote(
    rfq_id: str, supplier_id: str, body: ProcurementRFQQuoteIn,
    c: dict = Depends(claims),
):
    quote_id = business.submit_rfq_quote(
        c, c["org"], rfq_id, supplier_id, body.unit_price_minor, body.currency,
        body.minimum_order_quantity, body.lead_time_days, body.valid_until, body.notes,
    )
    return {"quote_id": quote_id, "recording_mode": "internal_staff_entry"}


@app.post("/business/procurement/rfqs/{rfq_id}/award", status_code=201)
def award_procurement_rfq(rfq_id: str, body: ProcurementRFQAwardIn, c: dict = Depends(claims)):
    order_id = business.award_rfq_quote(c, c["org"], rfq_id, body.quote_id, body.order_id)
    return {"purchase_order_id": order_id, "purchase_order_status": "draft", "approval_required": True}


@app.get("/business/procurement/stock-risk")
def procurement_stock_risk(
    window_days: int = 90,
    lead_time_days: int = 30,
    safety_stock_days: int = 14,
    c: dict = Depends(claims),
):
    """Procurement-scoped inventory risk using released, unexpired saleable stock."""
    return finance.replenishment_report(
        c, c["org"], window_days, lead_time_days, safety_stock_days,
        permission="procurement:read",
    )


@app.get("/business/procurement/supplier-intelligence")
def supplier_intelligence(c: dict = Depends(claims)):
    """Tenant-scoped supplier scorecards based on recorded procurement evidence."""
    return business.supplier_intelligence(c, c["org"])

@app.get("/business/procurement/decision-engine")
def procurement_decision_engine(
    window_days: int = 90,
    lead_time_days: int = 30,
    safety_stock_days: int = 14,
    c: dict = Depends(claims),
):
    """Explainable purchase planning; never creates a purchase order."""
    return finance.procurement_decision_engine(
        c, c["org"], window_days, lead_time_days, safety_stock_days,
    )


@app.get("/business/procurement/supplier-concentration")
def supplier_concentration(window_days: int = 365, c: dict = Depends(claims)):
    """Evidence-based product sourcing concentration and qualified alternatives."""
    return business.supplier_concentration_risk(c, c["org"], window_days=window_days)


@app.post("/business/customers", status_code=201)
def register_customer(body: CustomerIn, c: dict = Depends(claims)):
    sales.register_customer(c, c["org"], body.customer_id, body.legal_name, body.customer_type)
    return {"ok": True}


@app.post("/business/sales-orders", status_code=201)
def create_sales_order(body: SalesOrderIn, c: dict = Depends(claims)):
    sales.create_sales_order(
        c, c["org"], body.order_id, body.customer_id,
        [line.model_dump() for line in body.lines], body.currency,
    )
    return {"ok": True}


@app.post("/business/sales-orders/{order_id}/approve")
def approve_sales_order(order_id: str, c: dict = Depends(claims)):
    sales.approve_sales_order(c, c["org"], order_id)
    return {"ok": True}


@app.post("/business/sales-orders/{order_id}/fulfill", status_code=201)
def fulfill_sales_order(order_id: str, body: SalesFulfillmentIn, c: dict = Depends(claims)):
    fulfillment_id = sales.fulfill_sales_order(
        c, c["org"], order_id, body.warehouse_id, body.idempotency_key,
    )
    return {"fulfillment_id": fulfillment_id}


@app.get("/business/sales-orders/{order_id}")
def get_sales_order(order_id: str, c: dict = Depends(claims)):
    return sales.sales_order(c, c["org"], order_id)


@app.get("/business/sales/command-center")
def sales_command_center(c: dict = Depends(claims)):
    return sales.command_center(c, c["org"])


@app.get("/business/sales/products")
def sales_product_catalog(c: dict = Depends(claims)):
    return {"products": sales.active_product_catalog(c, c["org"])}


@app.post("/business/recalls", status_code=201)
def create_recall(body: RecallIn, c: dict = Depends(claims)):
    quality.create_recall(c, c["org"], body.recall_id, body.batch_ids, body.reason, body.severity)
    return {"ok": True}


@app.get("/business/recalls/{recall_id}")
def get_recall_report(recall_id: str, c: dict = Depends(claims)):
    return quality.recall_report(c, c["org"], recall_id)


@app.get("/business/quality/command-center")
def quality_command_center(c: dict = Depends(claims)):
    """Tenant-scoped operational overview; reported dispositions are not independently verified."""
    from pharmatrace.core.security import require

    require(c, "recall:read")
    recall_rows = svc.conn.execute(
        """SELECT id,reason,severity,status,created_at
           FROM recall_cases WHERE org_id=? ORDER BY created_at DESC,id DESC LIMIT 200""",
        (c["org"],),
    ).fetchall()

    recalls = []
    totals = {
        "recalls_total": len(recall_rows),
        "recalls_open": 0,
        "critical_open": 0,
        "affected_customer_batches": 0,
        "pending_customer_batches": 0,
        "reported_quarantined_units": 0,
        "reported_return_initiated_units": 0,
        "reported_destroyed_units": 0,
    }
    for row in recall_rows:
        report = quality.recall_report(c, c["org"], row[0])
        coverage = report["response_coverage"]
        open_status = str(row[3]).lower() not in {"closed", "completed", "resolved"}
        if open_status:
            totals["recalls_open"] += 1
            if str(row[2]).lower() == "critical":
                totals["critical_open"] += 1
        totals["affected_customer_batches"] += coverage["affected_customer_batches"]
        totals["pending_customer_batches"] += len(coverage["pending_customer_batches"])
        for response in report["customer_responses"]:
            totals["reported_quarantined_units"] += response["quantity_quarantined"]
            totals["reported_return_initiated_units"] += response["quantity_return_initiated"]
            totals["reported_destroyed_units"] += response["quantity_reported_destroyed"]
        recalls.append({
            "recall_id": row[0],
            "reason": row[1],
            "severity": row[2],
            "status": row[3],
            "created_at": row[4],
            "batches_count": len(report["batches"]),
            "affected_customer_batches": coverage["affected_customer_batches"],
            "response_recorded_customer_batches": coverage["response_recorded_customer_batches"],
            "pending_customer_batches": len(coverage["pending_customer_batches"]),
            "response_coverage_percent": coverage["coverage_percent"],
            "latest_status_counts": coverage["latest_status_counts"],
        })
    totals["coverage_percent"] = (
        round(
            (totals["affected_customer_batches"] - totals["pending_customer_batches"])
            * 100 / totals["affected_customer_batches"], 1
        ) if totals["affected_customer_batches"] else None
    )
    return {
        "totals": totals,
        "recalls": recalls,
        "scope_note": (
            "The dashboard covers the latest 200 recall records for this organization. "
            "Customer-reported quarantine, returns and destruction are unverified reports, "
            "not proof of physical recovery, destruction or regulatory closure."
        ),
    }


@app.get("/business/recalls/{recall_id}/export.csv")
def export_recall_report_csv(recall_id: str, c: dict = Depends(claims)):
    """Download a tenant-scoped recall reconciliation CSV for operational follow-up."""
    report = quality.recall_report(c, c["org"], recall_id)
    response_by_pair = {
        (item["customer_id"], item["batch_id"]): item
        for item in report["customer_responses"]
    }

    def safe_cell(value):
        if value is None:
            return ""
        if isinstance(value, str) and value[:1] in {"=", "+", "-", "@", "\t", "\r"}:
            return "'" + value
        return value

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "recall_id", "severity", "recall_status", "reason",
        "customer_id", "sales_order_id", "batch_id", "lot", "expiry",
        "quantity_shipped", "response_status", "quantity_on_hand",
        "quantity_quarantined", "quantity_return_initiated",
        "quantity_reported_destroyed", "evidence_reference",
        "response_recorded_at",
    ])
    for shipment in report["affected_shipments"]:
        response = response_by_pair.get((shipment["customer_id"], shipment["batch_id"]), {})
        writer.writerow([
            safe_cell(report["id"]), safe_cell(report["severity"]),
            safe_cell(report["status"]), safe_cell(report["reason"]),
            safe_cell(shipment["customer_id"]), safe_cell(shipment["sales_order_id"]),
            safe_cell(shipment["batch_id"]), safe_cell(shipment["lot"]),
            safe_cell(shipment["expiry"]), shipment["quantity_shipped"],
            safe_cell(response.get("response_status")),
            response.get("quantity_on_hand", ""),
            response.get("quantity_quarantined", ""),
            response.get("quantity_return_initiated", ""),
            response.get("quantity_reported_destroyed", ""),
            safe_cell(response.get("evidence_reference")),
            response.get("recorded_at", ""),
        ])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="recall-{recall_id}-reconciliation.csv"',
            "Cache-Control": "no-store",
        },
    )


@app.post("/business/recalls/{recall_id}/portal-links", status_code=201)
def create_recall_portal_link(
    recall_id: str, body: RecallPortalLinkIn, c: dict = Depends(claims)
):
    return quality.create_recall_portal_link(
        c, c["org"], recall_id, body.customer_id, body.batch_id, body.ttl_seconds
    )


@app.post("/business/recall-portal-links/{link_id}/revoke")
def revoke_recall_portal_link(link_id: str, c: dict = Depends(claims)):
    quality.revoke_recall_portal_link(c, c["org"], link_id)
    return {"revoked": True}


_PORTAL_ASSETS = Path(__file__).resolve().parents[2] / "web"


@app.get("/workspace", include_in_schema=False)
def workspace_page():
    return FileResponse(_PORTAL_ASSETS / "workspace.html", media_type="text/html")


@app.get("/workspace/app.js", include_in_schema=False)
def workspace_script():
    return FileResponse(_PORTAL_ASSETS / "workspace.js", media_type="application/javascript")


@app.get("/workspace/app.css", include_in_schema=False)
def workspace_styles():
    return FileResponse(_PORTAL_ASSETS / "workspace.css", media_type="text/css")


@app.get("/quality/dashboard", include_in_schema=False)
def quality_dashboard_page():
    return FileResponse(_PORTAL_ASSETS / "quality-dashboard.html", media_type="text/html")


@app.get("/quality/dashboard.js", include_in_schema=False)
def quality_dashboard_script():
    return FileResponse(_PORTAL_ASSETS / "quality-dashboard.js", media_type="application/javascript")


@app.get("/quality/dashboard.css", include_in_schema=False)
def quality_dashboard_styles():
    return FileResponse(_PORTAL_ASSETS / "quality-dashboard.css", media_type="text/css")


@app.get("/procurement/dashboard", include_in_schema=False)
def procurement_dashboard_page():
    return FileResponse(_PORTAL_ASSETS / "procurement-dashboard.html", media_type="text/html")


@app.get("/procurement/dashboard.js", include_in_schema=False)
def procurement_dashboard_script():
    return FileResponse(_PORTAL_ASSETS / "procurement-dashboard.js", media_type="application/javascript")


@app.get("/procurement/dashboard.css", include_in_schema=False)
def procurement_dashboard_styles():
    return FileResponse(_PORTAL_ASSETS / "procurement-dashboard.css", media_type="text/css")


@app.get("/commercial/dashboard", include_in_schema=False)
def commercial_dashboard_page():
    return FileResponse(_PORTAL_ASSETS / "commercial-dashboard.html", media_type="text/html")


@app.get("/commercial/dashboard.js", include_in_schema=False)
def commercial_dashboard_script():
    return FileResponse(_PORTAL_ASSETS / "commercial-dashboard.js", media_type="application/javascript")


@app.get("/commercial/dashboard.css", include_in_schema=False)
def commercial_dashboard_styles():
    return FileResponse(_PORTAL_ASSETS / "commercial-dashboard.css", media_type="text/css")


@app.get("/portal/recalls", include_in_schema=False)
def recall_portal_page():
    return FileResponse(_PORTAL_ASSETS / "recall-portal.html", media_type="text/html")


@app.get("/portal/recalls/app.js", include_in_schema=False)
def recall_portal_script():
    return FileResponse(_PORTAL_ASSETS / "recall-portal.js", media_type="application/javascript")


@app.get("/portal/recalls/app.css", include_in_schema=False)
def recall_portal_styles():
    return FileResponse(_PORTAL_ASSETS / "recall-portal.css", media_type="text/css")


@app.post("/portal/recalls/access")
def recall_portal_access(body: RecallPortalAccessIn):
    return quality.recall_portal_summary(body.token)


@app.post("/portal/recalls/respond", status_code=201)
def submit_recall_portal_response(body: RecallPortalResponseIn):
    return quality.submit_recall_portal_response(
        body.token, body.response_status, body.quantity_on_hand,
        body.quantity_quarantined, body.quantity_return_initiated,
        body.quantity_reported_destroyed, body.evidence_reference,
        body.notes, body.idempotency_key,
    )


@app.post("/business/recalls/{recall_id}/customer-responses", status_code=201)
def record_recall_customer_response(
    recall_id: str, body: RecallCustomerResponseIn, c: dict = Depends(claims)
):
    response_id = quality.record_customer_recall_response(
        c, c["org"], recall_id, body.customer_id, body.batch_id,
        body.response_status, body.quantity_on_hand, body.quantity_quarantined,
        body.quantity_return_initiated, body.quantity_reported_destroyed,
        body.evidence_reference, body.notes, body.idempotency_key,
    )
    return {"response_id": response_id}


@app.get("/business/recalls/{recall_id}/customer-responses")
def get_recall_customer_response_history(recall_id: str, c: dict = Depends(claims)):
    return quality.recall_customer_response_history(c, c["org"], recall_id)


@app.post("/business/customer-returns", status_code=201)
def register_customer_return(body: CustomerReturnIn, c: dict = Depends(claims)):
    quality.register_customer_return(
        c, c["org"], body.return_id, body.sales_order_id,
        body.sales_order_line_id, body.batch_id, body.quantity, body.reason,
    )
    return {"ok": True}


@app.post("/business/customer-returns/{return_id}/review")
def review_customer_return(return_id: str, body: ReturnReviewIn, c: dict = Depends(claims)):
    quality.review_customer_return(c, c["org"], return_id, body.decision)
    return {"ok": True}


@app.get("/business/customer-returns/{return_id}")
def get_customer_return(return_id: str, c: dict = Depends(claims)):
    return quality.return_record(c, c["org"], return_id)


@app.put("/business/customers/{customer_id}/credit-terms")
def set_customer_credit_terms(customer_id: str, body: CreditTermsIn, c: dict = Depends(claims)):
    finance.set_credit_terms(
        c, c["org"], customer_id, body.credit_limit_minor,
        body.payment_terms_days, body.currency,
    )
    return finance.credit_position(c, c["org"], customer_id)


@app.get("/business/customers/{customer_id}/credit-position")
def get_customer_credit_position(customer_id: str, c: dict = Depends(claims)):
    return finance.credit_position(c, c["org"], customer_id)


@app.post("/business/invoices", status_code=201)
def issue_invoice(body: InvoiceIssueIn, c: dict = Depends(claims)):
    finance.issue_invoice(c, c["org"], body.invoice_id, body.invoice_number, body.sales_order_id)
    return {"ok": True}


@app.get("/business/invoices/{invoice_id}")
def get_invoice(invoice_id: str, c: dict = Depends(claims)):
    return finance.invoice_record(c, c["org"], invoice_id)


@app.post("/business/payments", status_code=201)
def record_payment(body: PaymentIn, c: dict = Depends(claims)):
    payment_id = finance.record_payment(
        c, c["org"], body.payment_id, body.invoice_id, body.amount_minor,
        body.payment_reference, body.idempotency_key,
    )
    return {"payment_id": payment_id}


@app.get("/business/customers/{customer_id}/statement")
def get_customer_statement(customer_id: str, c: dict = Depends(claims)):
    return finance.customer_statement(c, c["org"], customer_id)


@app.get("/business/finance/aging")
def get_receivables_aging(as_of: str | None = None, c: dict = Depends(claims)):
    return finance.aging_report(c, c["org"], as_of)


@app.post("/business/finance/goods-receipts/{receipt_id}/landed-costs", status_code=201)
def record_landed_cost(receipt_id: str, body: LandedCostIn, c: dict = Depends(claims)):
    adjustment_id = finance.record_landed_cost(
        c, c["org"], receipt_id, body.category, body.amount_minor,
        body.currency, body.reference, body.description, body.idempotency_key,
    )
    return {"adjustment_id": adjustment_id}


@app.get("/business/finance/goods-receipts/{receipt_id}/landed-costs")
def get_receipt_landed_costs(receipt_id: str, c: dict = Depends(claims)):
    return finance.landed_costs_for_receipt(c, c["org"], receipt_id)


@app.get("/business/finance/profitability")
def get_profitability_report(c: dict = Depends(claims)):
    return finance.profitability_report(c, c["org"])


@app.get("/business/finance/inventory-capital")
def get_inventory_capital_report(c: dict = Depends(claims)):
    return finance.inventory_capital_report(c, c["org"])


@app.get("/business/finance/replenishment")
def get_replenishment_report(
    window_days: int = 90,
    lead_time_days: int = 30,
    safety_stock_days: int = 14,
    c: dict = Depends(claims),
):
    return finance.replenishment_report(
        c, c["org"], window_days, lead_time_days, safety_stock_days,
    )


@app.post("/drugs", status_code=201)
def register_drug(body: DrugIn, c: dict = Depends(claims)):
    svc.register_drug(c, body.gtin, body.name)
    return {"ok": True}


@app.post("/drugs/{gtin}/approve")
def approve(gtin: str, c: dict = Depends(claims)):
    svc.approve_drug(c, gtin)
    return {"ok": True}


@app.post("/units", status_code=201)
def create_units(body: UnitsIn, c: dict = Depends(claims)):
    return {"uids": svc.create_units(c, body.gtin, body.lot, body.expiry, body.count)}


@app.post("/units/{uid}/transfer")
def transfer(uid: str, body: TransferIn, c: dict = Depends(claims)):
    svc.transfer(c, uid, body.to_org)
    return {"ok": True}


@app.post("/units/{uid}/dispense")
def dispense(uid: str, c: dict = Depends(claims)):
    svc.dispense(c, uid)
    return {"ok": True}


@app.get("/units/{uid}/history")
def history(uid: str, c: dict = Depends(claims)):
    return svc.history(c, uid)


@app.get("/verify/{uid}")
def public_verify(uid: str, lat: float | None = None, lon: float | None = None):
    """Public endpoint for patients (scan the QR on the box)."""
    return asdict(svc.verify_unit(uid[:64], lat, lon))


@app.get("/ledger/verify")
def ledger_verify(c: dict = Depends(claims)):
    from pharmatrace.core.security import require
    require(c, "ledger:verify")
    return asdict(svc.ledger.verify())


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/analytics/report")
def analytics_report(c: dict = Depends(claims)):
    """Anomaly report over public scans; consumed by the n8n alert workflow."""
    import pandas as pd

    from pharmatrace.analytics.anomaly import model_scores, rule_flags, unknown_clusters
    from pharmatrace.core.security import require

    require(c, "anomaly:read")
    scans = pd.DataFrame(svc.scans(), columns=["uid", "ts", "lat", "lon"])
    known = {r[0] for r in svc.conn.execute("SELECT uid FROM units")}
    k = scans[scans.uid.isin(known)]
    flags = rule_flags(k) if not k.empty else pd.DataFrame(columns=["uid", "rule", "detail"])
    clusters = unknown_clusters(scans, known)
    suspects = model_scores(k).query("is_anomaly") if not k.empty else pd.DataFrame()
    return {
        "alerts": len(flags) + len(clusters) + len(suspects),
        "rule_flags": flags.to_dict(orient="records"),
        "counterfeit_clusters": clusters.to_dict(orient="records"),
        "model_suspects": suspects.reset_index()[["uid", "anomaly_score"]].to_dict(orient="records") if len(suspects) else [],
    }
