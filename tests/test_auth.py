"""Anmeldung: Passwort, Sitzungen, Bremse, Passkey-Voraussetzungen."""
import pytest
from fastapi.testclient import TestClient

from rctcontrol import auth as auth_mod
from rctcontrol.api import create_app
from rctcontrol.auth import AuthError, AuthManager
from rctcontrol.service import Controller
from rctcontrol.storage import Store

H = {"X-RCT-Control": "1"}


@pytest.fixture(autouse=True)
def fast_scrypt(monkeypatch):
    monkeypatch.setattr(auth_mod, "_SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})


def make(tmp_path, password="richtig-geheim", base="http://127.0.0.1:8765", bind="127.0.0.1"):
    a = AuthManager(tmp_path, initial_password=password)
    app = create_app(Controller(Store(tmp_path)), auth=a, bind_host=bind)
    return a, TestClient(app, base_url=base)


def test_password_hash_and_files(tmp_path):
    a = AuthManager(tmp_path, initial_password="richtig-geheim")
    assert a.enabled and a.verify_password("richtig-geheim") and not a.verify_password("falsch")
    raw = (tmp_path / "auth.json").read_text()
    assert "richtig-geheim" not in raw
    with pytest.raises(AuthError):
        a.set_password("kurz")
    # Startpasswort überschreibt kein gespeichertes Passwort
    b = AuthManager(tmp_path, initial_password="anderes-passwort")
    assert b.verify_password("richtig-geheim")


def test_login_flow_and_protection(tmp_path):
    a, c = make(tmp_path)
    with c:
        assert c.get("/api/state").status_code == 401
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert c.get("/login").status_code == 200
        assert c.get("/api/health").status_code == 200
        assert c.get("/api/auth/status").json() == {
            "enabled": True, "logged_in": False, "passkeys_possible": False,   # per IP: keine Passkeys
            "passkey_count": 0, "min_password_length": 8}
        assert c.post("/api/auth/login", json={"password": "falsch"}, headers=H).status_code == 401
        r = c.post("/api/auth/login", json={"password": "richtig-geheim", "remember": True}, headers=H)
        assert r.status_code == 200
        cookie = r.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=" in cookie
        assert c.get("/api/state").status_code == 200
        # Sitzungen liegen nur gehasht auf der Platte
        token = c.cookies.get("rct_session")
        assert token and token not in (tmp_path / "sessions.json").read_text()
        assert c.post("/api/auth/logout", headers=H).status_code == 200
        assert c.get("/api/state").status_code == 401


def test_login_needs_csrf_header(tmp_path):
    _a, c = make(tmp_path)
    with c:
        assert c.post("/api/auth/login", json={"password": "richtig-geheim"}).status_code == 403


def test_bruteforce_is_throttled(tmp_path):
    _a, c = make(tmp_path)
    with c:
        for _ in range(5):
            c.post("/api/auth/login", json={"password": "falsch"}, headers=H)
        r = c.post("/api/auth/login", json={"password": "richtig-geheim"}, headers=H)
        assert r.status_code == 429


def test_change_password_logs_out_elsewhere(tmp_path):
    a, c = make(tmp_path)
    other = a.create_session(True, "password")[0]
    with c:
        c.post("/api/auth/login", json={"password": "richtig-geheim"}, headers=H)
        bad = c.post("/api/auth/password", json={"current": "falsch", "new": "neues-passwort"}, headers=H)
        assert bad.status_code == 401
        ok = c.post("/api/auth/password", json={"current": "richtig-geheim", "new": "neues-passwort"}, headers=H)
        assert ok.status_code == 200
        assert c.get("/api/state").status_code == 200        # eigene Sitzung bleibt
    assert not a.check_session(other) and a.verify_password("neues-passwort")


def test_open_local_mode_can_set_first_password(tmp_path):
    a = AuthManager(tmp_path)
    app = create_app(Controller(Store(tmp_path)), auth=a)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/state").status_code == 200          # lokal ohne Passwort offen
        r = c.post("/api/auth/password", json={"new": "erstes-passwort"}, headers=H)
        assert r.status_code == 200 and r.json()["first"] is True
        assert c.get("/api/state").status_code == 200          # direkt angemeldet
    assert a.enabled


@pytest.mark.parametrize("scheme,host,ok", [
    ("http", "10.0.0.5:8765", False),         # IP: nie
    ("https", "10.0.0.5", False),
    ("http", "rct.example.de", False),        # ohne HTTPS: nein
    ("https", "rct.example.de", True),
    ("http", "localhost:8765", True),
    ("https", "[::1]:8765", False),
])
def test_passkey_origin_rules(scheme, host, ok):
    assert (AuthManager.passkey_origin(scheme, host) is not None) is ok


def test_passkey_registration_refused_over_ip(tmp_path):
    _a, c = make(tmp_path, base="http://10.0.0.5:8765", bind="0.0.0.0")
    with c:
        c.post("/api/auth/login", json={"password": "richtig-geheim"}, headers=H)
        r = c.post("/api/auth/passkey/register/options", headers=H)
        assert r.status_code == 409 and "HTTPS" in r.json()["detail"]


def test_passkey_options_on_localhost(tmp_path):
    _a, c = make(tmp_path, base="http://localhost:8765")
    with c:
        c.post("/api/auth/login", json={"password": "richtig-geheim"}, headers=H)
        r = c.post("/api/auth/passkey/register/options", headers=H)
        assert r.status_code == 200
        opts = r.json()["options"]
        assert opts["rp"]["id"] == "localhost" and opts["authenticatorSelection"]["residentKey"] == "required"
        bad = c.post("/api/auth/passkey/register/verify",
                     json={"challenge_id": "x", "credential": {"id": "abc"}}, headers=H)
        assert bad.status_code == 400
