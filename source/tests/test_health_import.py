from fastapi.testclient import TestClient

from app.main import app, create_app


def test_app_import() -> None:
    assert app.title


def test_health_summary_endpoint() -> None:
    with TestClient(create_app(enable_lifespan=False)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["checks"]["live"] == "/health/live"


def test_dashboard_page_renders_html() -> None:
    """`/dashboard` 是 P10 退役的监控总览别名，现 307 到 /context。

    2026-11-18 P10 退役后本测试仍断言旧页标记 `data-page="monitoring-overview"`，
    而该页已不再渲染。改为验证重定向目标确实是一个能出 HTML 的真实页面。
    """
    with TestClient(create_app(enable_lifespan=False)) as client:
        response = client.get("/dashboard", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "/context"
        landed = client.get("/context")

    assert landed.status_code == 200
    assert "text/html" in landed.headers["content-type"]
    assert 'data-page="market-context"' in landed.text
