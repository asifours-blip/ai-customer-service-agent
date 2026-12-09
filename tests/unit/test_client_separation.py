"""前后端分离阶段 1：SERVE_CLIENT 开关与 CORS 配置的单元测试。

用 TestClient 但不进 lifespan 上下文：页面托管与跨域只依赖装配期配置，不碰数据库。
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _settings(**overrides: object) -> Settings:
    # _env_file=None：不受仓库根 .env 影响，保证测试 hermetic
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def _client_dir(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<html>客服工作台</html>", encoding="utf-8")
    js_dir = tmp_path / "js"
    js_dir.mkdir()
    (js_dir / "app.js").write_text("export {};", encoding="utf-8")
    return tmp_path


def test_serve_client_on_serves_index_and_static(tmp_path: Path) -> None:
    app = create_app(_settings(serve_client=True, client_dir=str(_client_dir(tmp_path))))
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "客服工作台" in resp.text
    js = client.get("/static/js/app.js")
    assert js.status_code == 200
    assert js.headers["content-type"].startswith("text/javascript")  # ES module 需要正确的 MIME


def test_serve_client_off_is_api_only() -> None:
    app = create_app(_settings(serve_client=False))
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/").status_code == 404
    assert client.get("/static/js/app.js").status_code == 404
    assert client.get("/health").status_code == 200  # API 本体不受影响


def test_serve_client_missing_dir_skips_hosting(tmp_path: Path) -> None:
    app = create_app(_settings(serve_client=True, client_dir=str(tmp_path / "nope")))
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/").status_code == 404
    assert client.get("/health").status_code == 200


def test_cors_preflight_allowed_for_configured_origin() -> None:
    app = create_app(_settings(cors_allow_origins="http://localhost:8080"))
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.options(
        "/api/auth/login",
        headers={
            "Origin": "http://localhost:8080",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "http://localhost:8080"


def test_cors_not_open_by_default() -> None:
    app = create_app(_settings())
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.options(
        "/api/auth/login",
        headers={
            "Origin": "http://localhost:8080",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in resp.headers


def test_cors_origins_parsing() -> None:
    assert _settings(cors_allow_origins="").cors_origins == []
    assert _settings(cors_allow_origins=" http://a.example , http://b.example ,").cors_origins == [
        "http://a.example",
        "http://b.example",
    ]
