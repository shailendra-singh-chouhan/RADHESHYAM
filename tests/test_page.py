"""The lock and the page."""
import re

import pytest


@pytest.fixture()
def client(monkeypatch):
    from fastapi.testclient import TestClient
    import breakout
    import main
    from database import engine
    from models import Base
    Base.metadata.create_all(engine)
    monkeypatch.setattr(breakout, "contexts", lambda **k: {})
    monkeypatch.setattr(main.auth, "_fails", [])
    return TestClient(main.app, base_url="https://testserver", follow_redirects=False)


PRIVATE = ("/", "/api/data", "/api/virtual", "/api/indicators", "/api/virtual/journal", "/api/lab", "/api/candles", "/api/trades", "/api/lock", "/api/special", "/api/markets")


def test_without_password_read_only(client, monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    for u in PRIVATE + ("/health", "/api/report"):
        assert client.get(u).status_code == 200, u
    for u in ("/api/lab/run", "/api/lab/deep/run", "/api/lab/research/run", "/api/brief/rebuild"):
        assert client.post(u).status_code == 403, u
    assert client.get("/api/lock").json() == {"locked": False, "logged_in": False}


def test_with_password(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "only-for-this-test")
    assert client.get("/").headers["location"] == "/login"
    for u in PRIVATE[1:]:
        assert client.get(u).status_code == 401, u
    assert client.post("/api/lab/run").status_code == 401
    assert client.get("/health").status_code == client.get("/api/report").status_code == client.get("/login").status_code == 200
    assert client.post("/login", data={"password": "wrong-password"}).status_code == 401
    assert client.get("/", cookies={"goat_login": "9999999999." + "0" * 64}).status_code == 303
    client.cookies.clear()
    r = client.post("/login", data={"password": "only-for-this-test"})
    assert r.status_code == 303 and "HttpOnly" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]
    assert client.get("/").status_code == client.get("/api/virtual").status_code == 200
    monkeypatch.setenv("APP_PASSWORD", "changed-afterwards")
    assert client.get("/api/virtual").status_code == 401


def test_guessing_is_slowed_down(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "only-for-this-test")
    codes = [client.post("/login", data={"password": "x"}).status_code for _ in range(32)]
    assert codes[0] == 401 and codes[-1] == 429


def test_public_report_has_no_prices(client, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "only-for-this-test")
    text = client.get("/api/report").text
    assert not re.search(r'"(spot|nifty|vix|premium|strike|entry_index)"', text)


def test_docs_and_manual_trades_are_gone(client, monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    assert client.get("/docs").status_code == client.get("/openapi.json").status_code == 404
    import main
    assert not {"/api/execute_trade", "/api/close_trade"} & {getattr(r, "path", "") for r in main.app.routes}


def test_page_ids():
    import routes
    h = routes.load_dashboard_html()
    ids = re.findall(r'id="(\w+)"', h)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r"getElementById\('(\w+)'\)", h)) <= set(ids)
    assert "1000%" not in h


def test_live_checks_count_each_index_apart(factory):
    import config
    import simple
    import virtual
    from models import IndicatorCheck
    db, now = factory(), virtual._utc(config.get_ist_now())
    for tags, rebuilt in (('["morning"]', False), ('["morning"]', False), ('["morning"]', True), ('["morning", "sym_banknifty"]', False)):
        db.add(IndicatorCheck(ts=now, spot=25000.0, votes="{}", situation=tags, rebuilt=rebuilt))
    db.commit()
    x = simple.report(db)
    assert x["live_checks_today"] == 2 and x["live_checks_others"] == {"banknifty": 1, "sensex": 0}
