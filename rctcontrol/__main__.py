"""Start: python -m rctcontrol [--inverter 192.168.1.50] [--simulate]

Alle Optionen gibt es auch als Umgebungsvariablen (für Docker), z. B.
RCTCONTROL_INVERTER, RCTCONTROL_BIND, RCTCONTROL_PORT, RCTCONTROL_DATA,
RCTCONTROL_PASSWORD, RCTCONTROL_READ_ONLY, RCTCONTROL_PUBLIC_URL, RCTCONTROL_TRUSTED_PROXIES,
RCTCONTROL_HOMEASSISTANT.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

import uvicorn

from .access import AccessPolicy, IngressAccess
from .api import create_app
from .auth import AuthError, AuthManager
from .homeassistant import OPTIONS_FILE, AppOptions, OptionsError
from .service import Controller
from .storage import InverterConfig, Store

ROOT = Path(__file__).resolve().parent.parent
HA_DATA_DIR = Path("/data")     # Datenordner einer Home-Assistant-App (wird mitgesichert)


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(f"RCTCONTROL_{name}")
    return v if v not in (None, "") else default


def _env_flag(name: str) -> bool:
    return (_env(name) or "").strip().lower() in ("1", "true", "yes", "ja", "on")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="rctcontrol", description="Lokale Steuerung für RCT-Power-Wechselrichter")
    p.add_argument("--inverter", default=_env("INVERTER"), help="IP-Adresse/Hostname des Wechselrichters (wird gespeichert)")
    p.add_argument("--inverter-port", type=int, default=_env("INVERTER_PORT"), help="RCT-Port (Standard 8899)")
    p.add_argument("--bind", default=_env("BIND"),
                   help="Adresse der Weboberfläche (Standard 127.0.0.1). 0.0.0.0 = im ganzen Netz erreichbar "
                        "(dann ist ein Passwort Pflicht)")
    p.add_argument("--port", type=int, default=int(_env("PORT", "8765")), help="Port der Weboberfläche (Standard 8765)")
    p.add_argument("--data", type=Path, default=_env("DATA"), help="Datenordner (Standard: ./data)")
    p.add_argument("--password", default=_env("PASSWORD"),
                   help="Erst-Passwort, falls noch keins gespeichert ist (oder RCTCONTROL_PASSWORD)")
    p.add_argument("--reset-password", action="store_true",
                   help="Passwort neu setzen (aus RCTCONTROL_PASSWORD oder Eingabe), alle Sitzungen beenden, Ende")
    p.add_argument("--public-url", default=_env("PUBLIC_URL"),
                   help="Öffentliche Adresse, z. B. https://rct.example.de (für Passkeys hinter einem Proxy)")
    p.add_argument("--trusted-proxies", default=_env("TRUSTED_PROXIES", "127.0.0.1"),
                   help="IPs von Reverse Proxies, deren X-Forwarded-Header vertraut wird (Komma-getrennt)")
    p.add_argument("--read-only", action="store_true", default=_env_flag("READ_ONLY"),
                   help="Nur-Lese-Modus: nichts wird je an den Wechselrichter geschrieben")
    p.add_argument("--homeassistant", action="store_true", default=_env_flag("HOMEASSISTANT"),
                   help="Als Home-Assistant-App laufen: Zugriff nur über Ingress, Optionen aus /data/options.json")
    p.add_argument("--simulate", action="store_true", default=_env_flag("SIMULATE"),
                   help="Mit simuliertem Wechselrichter starten (gefahrlos)")
    p.add_argument("--sim-speed", type=float, default=30.0, help="Zeitraffer des Simulators (Standard 30x)")
    p.add_argument("--open", action="store_true", help="Browser automatisch öffnen")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    if args.homeassistant:
        data_dir = Path(args.data) if args.data else HA_DATA_DIR
        _apply_app_options(args, data_dir)
        # Angemeldet hat Home Assistant; der Supervisor kommt über das Docker-Netz der Apps
        args.bind = args.bind or "0.0.0.0"
        asyncio.run(_run(args, data_dir, None, IngressAccess()))
        return

    args.bind = args.bind or "127.0.0.1"
    data_dir = Path(args.data) if args.data else ROOT / ("data-simulation" if args.simulate else "data")
    if args.reset_password:
        _reset_password(data_dir)
        return

    auth = AuthManager(data_dir, initial_password=args.password)
    exposed = args.bind not in ("127.0.0.1", "localhost", "::1")
    if exposed and not auth.enabled:
        sys.exit("Fehler: Wer die Oberfläche im Netzwerk freigibt (--bind), muss ein Passwort setzen "
                 "(--password oder RCTCONTROL_PASSWORD, mindestens 8 Zeichen).")
    asyncio.run(_run(args, data_dir, auth, None))


def _apply_app_options(args: argparse.Namespace, data_dir: Path) -> None:
    """Optionen der Home-Assistant-App übernehmen. Nur-Lesen und ausführliches Protokoll lassen sich
    so nur einschalten – nie abschalten, was beim Start schon verlangt wurde."""
    try:
        opts = AppOptions.load(data_dir / OPTIONS_FILE)
    except OptionsError as exc:
        sys.exit(f"Fehler in der App-Konfiguration: {exc}")
    args.inverter = opts.inverter_host or args.inverter
    args.read_only = args.read_only or opts.read_only
    args.verbose = args.verbose or opts.debug_logging


def _reset_password(data_dir: Path) -> None:
    pw = _env("PASSWORD")
    if not pw:
        if not sys.stdin or not sys.stdin.isatty():
            sys.exit("Fehler: Neues Passwort über RCTCONTROL_PASSWORD übergeben")
        pw = getpass.getpass("Neues Passwort: ")
        if pw != getpass.getpass("Wiederholen: "):
            sys.exit("Fehler: Die Eingaben stimmen nicht überein")
    auth = AuthManager(data_dir)
    try:
        auth.set_password(pw)
    except AuthError as exc:
        sys.exit(f"Fehler: {exc}")
    auth.drop_other_sessions(None)
    print("Passwort gesetzt, alle Sitzungen beendet.")


def _setup_logging(data_dir: Path, verbose: bool) -> None:
    """Konsole (falls vorhanden) + rotierende Logdatei im Datenordner.
    Unter pythonw (Autostart) gibt es keine Konsole – dann nur die Datei."""
    data_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    handlers: list[logging.Handler] = [
        RotatingFileHandler(data_dir / "rctcontrol.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for h in handlers:
        h.setFormatter(fmt)
        root.addHandler(h)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _server_config(app, args: argparse.Namespace) -> uvicorn.Config:
    # log_config=None: uvicorn nutzt unser Logging (wichtig unter pythonw ohne Konsole).
    # Als App keine Proxy-Header auswerten: Die Ingress-Prüfung braucht die echte Absenderadresse.
    return uvicorn.Config(app, host=args.bind, port=args.port, log_config=None,
                          proxy_headers=not args.homeassistant, forwarded_allow_ips=args.trusted_proxies)


async def _run(args: argparse.Namespace, data_dir: Path, auth: AuthManager | None,
               access: AccessPolicy | None) -> None:
    sim = None
    _setup_logging(data_dir, args.verbose)
    store = Store(data_dir)
    if args.simulate:
        from .sim import SimInverter
        sim = SimInverter(speed=args.sim_speed)
        sim_port = await sim.start("127.0.0.1", 0)
        cfg = store.load_config()
        cfg.inverter = InverterConfig(host="127.0.0.1", port=sim_port)
        store.save_config(cfg)
        logging.getLogger("rctcontrol").warning("SIMULATION aktiv – es wird KEIN echter Wechselrichter angesprochen")
    else:
        cfg = store.load_config()
        if args.inverter or args.inverter_port:
            cfg.inverter = InverterConfig(host=args.inverter or cfg.inverter.host,
                                          port=int(args.inverter_port or cfg.inverter.port))
            store.save_config(cfg)

    controller = Controller(store, read_only=args.read_only)
    if args.read_only:
        logging.getLogger("rctcontrol").warning("NUR-LESE-MODUS – es wird nichts an den Wechselrichter geschrieben")
    app = create_app(controller, bind_host=args.bind, auth=auth, public_url=args.public_url, access=access)
    if args.homeassistant:
        print("\n  RCT Control läuft als Home-Assistant-App – zu öffnen über die Seitenleiste\n", flush=True)
    else:
        url = f"http://{'127.0.0.1' if args.bind in ('0.0.0.0', '::') else args.bind}:{args.port}/"
        print(f"\n  RCT Control läuft: {url}\n  Beenden mit Strg+C (stellt laufendes Netzladen sauber zurück)\n",
              flush=True)
        if args.open:
            asyncio.get_running_loop().call_later(1.5, webbrowser.open, url)
    server = uvicorn.Server(_server_config(app, args))
    try:
        await server.serve()
    finally:
        if sim:
            await sim.stop()


if __name__ == "__main__":
    main()
