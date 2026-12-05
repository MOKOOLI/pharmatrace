from fastapi.testclient import TestClient

from pharmatrace.api.main import app


def test_commercial_dashboard_assets_are_served_with_restrictive_headers():
    client = TestClient(app)
    page = client.get("/commercial/dashboard")
    script = client.get("/commercial/dashboard.js")
    styles = client.get("/commercial/dashboard.css")

    assert page.status_code == 200
    assert "مرکز فرماندهی فروش و مالی" in page.text
    assert script.status_code == 200
    assert "/business/sales/command-center" in script.text
    assert "/business/finance/aging" in script.text
    assert "/business/finance/profitability" in script.text
    assert "/business/sales-orders/" in script.text
    assert "/approve" in script.text
    assert "/credit-position" in script.text
    assert "تأییدکننده باید شخصی غیر از ایجادکننده باشد" in script.text
    assert "موجودی قابل فروش و تخصیص بچ" in script.text
    assert "/business/customers/" in script.text
    assert "/business/invoices" in script.text
    assert "/business/payments" in script.text
    assert "/credit-terms" in script.text
    assert "idempotency_key" in script.text
    assert "فاکتور برای سفارش تحویل‌شده" in script.text
    assert "/business/sales/products" in script.text
    assert "/business/customers" in script.text
    assert "/business/sales-orders" in script.text
    assert "customer-create-form" in page.text
    assert "sales-order-create-form" in page.text
    assert "تأیید سفارش باید توسط کاربر دیگری انجام شود" in page.text
    assert "تأیید سفارش باید توسط کاربر دیگری انجام شود" in page.text
    assert styles.status_code == 200
    for response in (page, script, styles):
        assert response.headers["cache-control"] == "no-store"
        assert "default-src 'none'" in response.headers["content-security-policy"]
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"


def test_workspace_links_to_commercial_dashboard():
    client = TestClient(app)
    page = client.get("/workspace")
    assert page.status_code == 200
    assert 'href="/commercial/dashboard"' in page.text
    assert "مرکز فرماندهی فروش و مالی" in page.text
