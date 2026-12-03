from fastapi.testclient import TestClient

from pharmatrace.api.main import app


def test_procurement_dashboard_assets_are_served_with_restrictive_headers():
    client = TestClient(app)
    page = client.get("/procurement/dashboard")
    script = client.get("/procurement/dashboard.js")
    styles = client.get("/procurement/dashboard.css")

    assert page.status_code == 200
    assert "هوشمندی تأمین‌کنندگان" in page.text
    assert script.status_code == 200
    assert "business/procurement/supplier-intelligence" in script.text
    assert "delivery_performance" in script.text
    assert "business/procurement/stock-risk" in script.text
    assert "excluded_from_saleable_stock" in script.text
    assert "business/procurement/supplier-concentration" in script.text
    assert "business/procurement/decision-engine" in script.text
    assert "alternative_suppliers_with_recent_order_history" in script.text
    assert "sessionStorage" in script.text
    schema = client.get("/openapi.json").json()
    assert "/business/procurement/stock-risk" in schema["paths"]
    assert "/business/procurement/supplier-concentration" in schema["paths"]
    assert "/business/procurement/decision-engine" in schema["paths"]
    assert "/business/procurement/rfqs" in schema["paths"]
    assert "/business/procurement/rfqs/{rfq_id}" in schema["paths"]
    assert "/business/procurement/rfqs/{rfq_id}/quotes/{supplier_id}" in schema["paths"]
    assert "/business/procurement/rfqs/{rfq_id}/award" in schema["paths"]
    assert "استعلام رسمی قیمت" in page.text
    assert "business/procurement/rfqs" in script.text
    assert "rfq-create-form" in page.text
    assert "rfq-quote-form" in page.text
    assert "rfq-award-form" in page.text
    assert "internal_staff_entry" in script.text


    schema = client.get("/openapi.json").json()
    assert "/business/purchase-orders" in schema["paths"]
    assert "expected_delivery_date" in schema["components"]["schemas"]["PurchaseOrderIn"]["properties"]
    assert styles.status_code == 200
    for response in (page, script, styles):
        assert response.headers["cache-control"] == "no-store"
        assert "default-src 'none'" in response.headers["content-security-policy"]
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
