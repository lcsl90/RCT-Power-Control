"""Die Oberfläche muss unter einem Pfad-Präfix funktionieren (Home-Assistant-Ingress).

Home Assistant liefert sie unter ``/api/hassio_ingress/<token>/`` aus. Ein absoluter Pfad wie
``/api/state`` oder ``/static/app.js`` ginge dort an Home Assistant selbst statt an RCT Control –
deshalb sind in HTML und JavaScript nur relative Pfade erlaubt.
"""
import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "rctcontrol" / "web"
ASSETS = sorted([*WEB.glob("*.html"), *WEB.glob("*.js")])

# "/api…", '/static…', `/login…`
ABSOLUTE = re.compile(r"""["'`]/(?:api|static|login)\b""")
# href="/…", src="/…", action="/…"
ROOT_ATTR = re.compile(r"""\b(?:href|src|action)\s*=\s*["']/""")
# location = "/…", location.href = "/…", location.replace("/…"), location.assign("/…")
NAVIGATION = re.compile(r"""\blocation(?:\.href)?\s*(?:=(?!=)|\.(?:replace|assign)\()\s*["'`]/""")


def test_assets_are_found():
    assert {p.name for p in ASSETS} >= {"index.html", "login.html", "app.js", "login.js", "webauthn.js"}


@pytest.mark.parametrize("asset", ASSETS, ids=lambda p: p.name)
def test_no_absolute_paths(asset):
    text = asset.read_text(encoding="utf-8")
    hits = [f"{i}: {line.strip()}" for i, line in enumerate(text.splitlines(), 1)
            if ABSOLUTE.search(line) or ROOT_ATTR.search(line) or NAVIGATION.search(line)]
    assert not hits, "absolute Pfade brechen Home-Assistant-Ingress:\n" + "\n".join(hits)
