from fastapi.testclient import TestClient

from pharmatrace.api.main import app


def test_unified_workspace_assets_are_served_with_restrictive_headers():
    client = TestClient(app)
    page = client.get("/workspace")
    script = client.get("/workspace/app.js")
    styles = client.get("/workspace/app.css")

    assert page.status_code == 200
    assert "مرکز عملیات PharmaTrace" in page.text
    assert "procurement/dashboard" in page.text
    assert "quality/dashboard" in page.text
    assert script.status_code == 200
    assert "/auth/login" in script.text
    assert "/ledger/verify" in script.text
    assert "/verify/" in script.text
    assert styles.status_code == 200
    for response in (page, script, styles):
        assert response.headers["cache-control"] == "no-store"
        assert "default-src 'none'" in response.headers["content-security-policy"]
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
