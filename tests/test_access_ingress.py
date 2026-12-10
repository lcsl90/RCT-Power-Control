"""Betrieb als Home-Assistant-App: Zugriff nur über Ingress, Anmeldung macht Home Assistant."""
import pytest
from fastapi.testclient import TestClient

from rctcontrol import auth as auth_mod
from rctcontrol.access import IngressAccess
from rctcontrol.api import create_app
from rctcontrol.auth import AuthManager
from rctcontrol.service import Controller
from rctcontrol.storage import Store

H = {"X-RCT-Control": "1"}
PREFIX = "/api/hassio_ingress/Tok3n_abc"
ING = {"X-Forwarded-Prefix": PREFIX}
SUPERVISOR = ("172.30.32.2", 41000)
CONTAINER = "http://172.30.33.4:8765"


def ha_client(tmp_path, client=SUPERVISOR) -> TestClient:
    app = create_app(Controller(Store(tmp_path)), bind_host="0.0.0.0", access=IngressAccess())
    return TestClient(app, base_url=CONTAINER, client=client)


@pytest.fixture
def ha(tmp_path):
    with ha_client(tmp_path) as c:
        yield c


def test_ingress_requests_are_served(ha):
    r = ha.get("/", headers=ING)
    assert r.status_code == 200 and "RCT Control" in r.text
    assert ha.get("/api/state", headers=ING).status_code == 200
    assert ha.get("/static/app.js", headers=ING).status_code == 200
    assert ha.put("/api/schedules", json=[], headers={**ING, **H}).status_code == 200


def test_old_ingress_header_still_works(ha):
    assert ha.get("/api/state", headers={"X-Ingress-Path": PREFIX}).status_code == 200


def test_home_assistant_may_embed_the_page(ha):
    """Home Assistant zeigt die Oberfläche in einem iframe derselben Herkunft."""
    assert ha.get("/", headers=ING).headers["x-frame-options"] == "SAMEORIGIN"


def test_csrf_header_is_still_required(ha):
    assert ha.put("/api/schedules", json=[], headers=ING).status_code == 403


@pytest.mark.parametrize("path", ["/", "/api/state", "/static/app.js", "/login", "/api/auth/status"])
def test_requests_without_ingress_are_refused(tmp_path, path):
    with ha_client(tmp_path, client=("192.168.1.20", 50000)) as c:
        r = c.get(path, headers=ING, follow_redirects=False)
        assert r.status_code == 403
    with ha_client(tmp_path) as c:                       # Supervisor, aber ohne Ingress-Header
        assert c.get(path, follow_redirects=False).status_code == 403


def test_forwarded_for_cannot_fake_the_supervisor(tmp_path):
    with ha_client(tmp_path, client=("192.168.1.20", 50000)) as c:
        r = c.get("/api/state", headers={**ING, "X-Forwarded-For": "172.30.32.2", "X-Real-IP": "172.30.32.2"})
        assert r.status_code == 403


def test_health_stays_reachable_for_the_watchdog(tmp_path):
    with ha_client(tmp_path) as c:
        assert c.get("/api/health").status_code == 200


def test_auth_status_says_home_assistant_handles_login(ha):
    s = ha.get("/api/auth/status", headers=ING).json()
    assert s["ingress"] is True and s["enabled"] is False and s["logged_in"] is True
    assert s["passkeys_possible"] is False


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/auth/login"), ("POST", "/api/auth/password"), ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/passkeys"), ("POST", "/api/auth/passkey/register/options"),
])
def test_own_login_is_switched_off(ha, method, path):
    """Unter Home Assistant gibt es kein eigenes Passwort – es könnte sonst still eins gesetzt werden."""
    r = ha.request(method, path, json={"password": "irgendwas-langes", "new": "irgendwas-langes"},
                   headers={**ING, **H})
    assert r.status_code in (404, 405)


def test_login_page_leads_back_into_ingress(ha):
    r = ha.get("/login", headers=ING, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == PREFIX + "/"


# ---------------------------------------------------------------------------- eigenständiger Betrieb

def test_standalone_ignores_ingress_headers(tmp_path, monkeypatch):
    monkeypatch.setattr(auth_mod, "_SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})
    a = AuthManager(tmp_path, initial_password="richtig-geheim")
    app = create_app(Controller(Store(tmp_path)), auth=a, bind_host="0.0.0.0")
    with TestClient(app, base_url=CONTAINER, client=SUPERVISOR) as c:
        assert c.get("/api/state", headers=ING).status_code == 401
        r = c.get("/", headers=ING, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert c.get("/api/health").headers["x-frame-options"] == "DENY"
        assert "ingress" not in c.get("/api/auth/status").json()
