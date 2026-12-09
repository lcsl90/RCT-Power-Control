"""HTTP-Schnittstelle inkl. Schutzmechanismen."""
import pytest
from fastapi.testclient import TestClient

from rctcontrol.api import create_app
from rctcontrol.service import Controller
from rctcontrol.storage import Store

H = {"X-RCT-Control": "1"}


@pytest.fixture
def client(tmp_path):
    ctl = Controller(Store(tmp_path))   # ohne Wechselrichter
    app = create_app(ctl)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


def test_index_and_state(client):
    assert "RCT Control" in client.get("/").text
    s = client.get("/api/state").json()
    assert s["connected"] is False and s["control"]["managed"] is False


def test_writes_need_csrf_header(client):
    r = client.put("/api/schedules", json=[])
    assert r.status_code == 403
    assert client.put("/api/schedules", json=[], headers=H).status_code == 200


def test_foreign_host_header_rejected(client):
    r = client.get("/api/state", headers={"Host": "evil.example"})
    assert r.status_code == 403


def test_schedule_validation(client):
    bad = [{"name": "x", "days": [], "start": "02:00", "end": "05:00"}]
    assert client.put("/api/schedules", json=bad, headers=H).status_code == 400
    bad = [{"name": "x", "days": [0], "start": "2:00", "end": "05:00"}]
    assert client.put("/api/schedules", json=bad, headers=H).status_code == 400
    ok = [{"name": "Nacht", "days": [0, 1], "start": "22:00", "end": "06:00", "target_soc": 70, "power_w": 2500}]
    r = client.put("/api/schedules", json=ok, headers=H)
    assert r.status_code == 200 and r.json()[0]["id"]
    st = client.get("/api/state").json()
    assert st["schedules"][0]["next_start"]


def test_setting_write_without_connection_is_conflict(client):
    r = client.put("/api/settings", json={"name": "power_mng.soc_min", "value": 0.2}, headers=H)
    assert r.status_code == 409


def test_catalog_has_all_parameters(client):
    cat = client.get("/api/catalog").json()
    names = {c["name"] for c in cat}
    assert "battery.soc" in names and len(cat) > 800
    assert {c["name"] for c in cat if c["writable"]} == {
        "power_mng.soc_min", "power_mng.soc_max", "power_mng.soc_charge", "power_mng.soc_charge_power",
        "power_mng.soc_min_island", "power_mng.use_grid_power_enable", "buf_v_control.power_reduction",
        "p_rec_lim[1]"}


def test_tariff_token_is_never_returned(client):
    r = client.put("/api/tariff", json={"source": "tibber", "tibber_token": "geheimer-token"}, headers=H)
    assert r.status_code == 200
    body = r.json()
    assert body["has_token"] is True and "tibber_token" not in body and "geheimer-token" not in r.text
    # Ohne Token-Feld bleibt der gespeicherte Token erhalten
    r = client.put("/api/tariff", json={"source": "tibber"}, headers=H)
    assert r.json()["has_token"] is True
    assert "geheimer-token" not in client.get("/api/state").text
    assert client.put("/api/tariff", json={"source": "bogus"}, headers=H).status_code == 400


def test_new_schedule_fields_roundtrip(client):
    items = [{"name": "Einmalig", "date": "2026-12-24", "days": [], "start": "01:00", "end": "05:00",
              "strategy": "cheapest", "max_price_ct": 25.5, "pv_skip_kwh": 8},
             {"name": "Sperre", "action": "hold", "days": [0, 1, 2, 3, 4], "start": "17:00", "end": "21:00"}]
    r = client.put("/api/schedules", json=items, headers=H)
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved[0]["date"] == "2026-12-24" and saved[0]["strategy"] == "cheapest"
    assert saved[1]["action"] == "hold"
    plan = client.get("/api/plan").json()
    assert {"items", "prices", "pv_kwh", "now"} <= set(plan)
    bad = [{"name": "x", "days": [], "start": "01:00", "end": "02:00"}]
    assert client.put("/api/schedules", json=bad, headers=H).status_code == 400
