"""Home-Assistant-Ingress: Erkennen, ob eine Anfrage über das Supervisor-Gateway kommt."""
import pytest

from rctcontrol.ingress import SUPERVISOR_GATEWAY, IngressGate, ingress_prefix

TOKEN_PATH = "/api/hassio_ingress/AbC-123_xyz"


def test_supervisor_gateway_is_the_documented_address():
    assert SUPERVISOR_GATEWAY == "172.30.32.2"


@pytest.mark.parametrize("headers, expected", [
    ({"x-forwarded-prefix": TOKEN_PATH}, TOKEN_PATH),                  # ab HA 2026.12
    ({"x-ingress-path": TOKEN_PATH}, TOKEN_PATH),                      # ältere Versionen
    ({"x-forwarded-prefix": TOKEN_PATH + "/"}, TOKEN_PATH),            # Schrägstrich am Ende egal
    ({"x-forwarded-prefix": f"  {TOKEN_PATH} "}, TOKEN_PATH),
    ({}, None),
])
def test_prefix_from_headers(headers, expected):
    assert ingress_prefix(headers) == expected


def test_new_header_wins_and_is_never_combined_with_old_one():
    headers = {"x-forwarded-prefix": TOKEN_PATH, "x-ingress-path": "/api/hassio_ingress/alt"}
    assert ingress_prefix(headers) == TOKEN_PATH
    # Ist der neue Header da, aber unbrauchbar, wird NICHT auf den alten ausgewichen
    headers = {"x-forwarded-prefix": "https://evil.example", "x-ingress-path": TOKEN_PATH}
    assert ingress_prefix(headers) is None


@pytest.mark.parametrize("value", [
    "", "/", "relative/path", "//evil.example", "/a//b", "/a/../b", "/a/./b", "https://evil.example/x",
    "/a b", "/a?x=1", "/a#x", "/a\\b", "/a\r\nSet-Cookie: x=1", "/" + "a" * 300,
])
def test_unsafe_prefixes_are_rejected(value):
    """Der Präfix landet in Weiterleitungen – er darf nie auf fremde Seiten zeigen."""
    assert ingress_prefix({"x-forwarded-prefix": value}) is None


def test_gate_trusts_only_the_supervisor():
    gate = IngressGate()
    headers = {"x-forwarded-prefix": TOKEN_PATH}
    assert gate.prefix_for("172.30.32.2", headers) == TOKEN_PATH
    assert gate.prefix_for("172.30.32.1", headers) is None             # Home Assistant Core
    assert gate.prefix_for("172.30.33.7", headers) is None             # andere App
    assert gate.prefix_for("192.168.1.20", headers) is None            # Heimnetz
    assert gate.prefix_for(None, headers) is None
    assert gate.prefix_for("172.30.32.2", {}) is None                  # Supervisor, aber kein Ingress


def test_gate_address_is_configurable_for_tests():
    assert IngressGate("10.0.0.2").prefix_for("10.0.0.2", {"x-ingress-path": TOKEN_PATH}) == TOKEN_PATH
