"""FastAPI layer. Run: uvicorn pharmatrace.api.main:app --reload"""
from __future__ import annotations

import os
from dataclasses import asdict

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, constr

from pharmatrace.core.business import BusinessCore, BusinessError
from pharmatrace.core.identity import IdentityStore
from pharmatrace.core.security import AuthError, Role, TokenSigner
from pharmatrace.core.service import DomainError, TraceService

app = FastAPI(title="PharmaTrace", version="0.1.0",
              description="Tamper-evident pharmaceutical traceability API")
svc = TraceService(os.getenv("PHARMATRACE_DB", "pharmatrace.db"))
signer = TokenSigner(os.getenv("PHARMATRACE_SECRET"), ttl_seconds=3600)
identity = IdentityStore(svc.conn, signer)
business = BusinessCore(svc.conn, svc.ledger)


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
    resp.headers.update({
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    })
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

class GoodsReceiptIn(BaseModel):
    warehouse_id: Str
    batch_id: Str
    lot: Str
    expiry: constr(pattern=r'^\\d{4}-\\d{2}-\\d{2}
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

@app.post("/business/suppliers/{supplier_id}/qualification")
def qualify_supplier(supplier_id: str, body: SupplierQualificationIn, c: dict = Depends(claims)):
    business.qualify_supplier(c, c["org"], supplier_id, body.status)
    return {"ok": True}

@app.post("/business/purchase-orders", status_code=201)
def create_purchase_order(body: PurchaseOrderIn, c: dict = Depends(claims)):
    business.create_purchase_order(
        c, c["org"], body.order_id, body.supplier_id,
        [line.model_dump() for line in body.lines], body.currency,
    )
    return {"ok": True}

@app.post("/business/purchase-orders/{order_id}/approve")
def approve_purchase_order(order_id: str, c: dict = Depends(claims)):
    business.approve_purchase_order(c, c["org"], order_id)
    return {"ok": True}

@app.post("/business/purchase-orders/{order_id}/lines/{line_id}/receipts", status_code=201)
def receive_purchase_order_line(order_id: str, line_id: str, body: GoodsReceiptIn,
                                c: dict = Depends(claims)):
    receipt_id = business.receive_purchase_order_line(
        c, c["org"], order_id, line_id, body.warehouse_id, body.batch_id,
        body.lot, body.expiry, body.quantity, body.idempotency_key,
    )
    return {"receipt_id": receipt_id}

@app.get("/business/purchase-orders/{order_id}")
def get_purchase_order(order_id: str, c: dict = Depends(claims)):
    return business.purchase_order(c, c["org"], order_id)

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
)
    quantity: int = Field(ge=1, le=1_000_000)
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
