from fastapi.testclient import TestClient

from pharmatrace.api.main import app


def test_quality_dashboard_assets_are_served_with_restrictive_headers():
    client = TestClient(app)
    page = client.get("/quality/dashboard")
    script = client.get("/quality/dashboard.js")
    styles = client.get("/quality/dashboard.css")

    assert page.status_code == 200
    assert "مرکز فرماندهی کیفیت" in page.text
    assert script.status_code == 200
    assert "business/quality/command-center" in script.text
    assert styles.status_code == 200
    for response in (page, script, styles):
        assert response.headers["cache-control"] == "no-store"
        assert "default-src 'none'" in response.headers["content-security-policy"]
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
