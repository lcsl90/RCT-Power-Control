# RCT Control

Lokale Steuerung für RCT-Power-Wechselrichter (Power Storage DC/AC) und RCT-Batterien – im Browser, ohne Cloud.

- **Ladeplanung**: Zeitfenster wöchentlich oder an einem bestimmten Datum, jeweils mit Strategie
  *Sofort ab Fensterbeginn*, *Fertig bis Fensterende* (startet so spät wie möglich) oder *Günstigste Zeiten*
  (dynamischer Tarif, optional mit Preisgrenze) – dazu reine **Entladesperren** und eine **PV-Schwelle**, ab der das
  Laden entfällt
- **Strompreise**: Tibber (echte Endpreise, Viertelstunden) oder Börsenpreis von Energy-Charts plus eigene Aufschläge
- **PV-Prognose**: forecast.solar, bis zu vier Dachflächen
- **Wochenplan**: Vorschau der nächsten 7 Tage mit Zeitfenstern, geplanten Ladezeiten, Strompreisen und PV-Prognose
- **Sofort steuern**: „Jetzt laden bis X %“, „Entladen sperren“, „Zeitplan überspringen“
- **Übersicht**: Ladezustand, Batterieleistung, PV, Hausverbrauch, Netz, Tageswerte, **zoombarer Verlauf** (bis 7 Tage,
  Fadenkreuz mit allen Werten), Kapazität (Ist und Nennwert) und **Batteriemodule**: Zellspannungen, Temperaturen und
  Innenwiderstände je Modul – ein Modul, das deutlich unter den anderen liegt, wird markiert
- **Einstellungen**: SOC-Grenzen, Erhaltungsladung, Notstrom-Reserve, Einspeisebegrenzung u. a. – mit Prüfung und Rücklesen
- **Alle Parameter**: rund 830 bekannte Werte des Wechselrichters durchsuchen und live auslesen
- **Anmeldung** mit Passwort und Passkeys, **Docker**-Image für den Heimserver
- **Home-Assistant-App**: die komplette Oberfläche als eigene Seite in Home Assistant, angemeldet über Home Assistant

## So sieht es aus

![Übersicht: Ladezustand, Leistungen, Verlauf der letzten 24 Stunden und Zellspannungen je Batteriemodul](docs/screenshots/uebersicht.png)

<p>
  <img src="docs/screenshots/netzladen.png" width="49%" alt="Netzladen: sofort laden oder Entladen sperren, Ladeplan mit Strompreis und Wochenvorschau">
  <img src="docs/screenshots/einstellungen.png" width="49%" alt="Einstellungen des Wechselrichters mit aktuellem Wert, Werkseinstellung und Prüfung vor dem Schreiben">
</p>

## Starten

Voraussetzung: Python 3.10 oder neuer. Im Projektordner in PowerShell:

```powershell
.\start.ps1
```

Beim ersten Start wird die Python-Umgebung eingerichtet. Danach öffnet sich die Oberfläche unter
<http://127.0.0.1:8765>. Unter **System** die IP des Wechselrichters eintragen oder „Im Netzwerk suchen“
klicken.

| Befehl | Zweck |
|---|---|
| `.\start.ps1 -ReadOnly` | Nur-Lese-Modus: es wird garantiert nichts an den Wechselrichter geschrieben |
| `.\start.ps1 -Simulate` | Mit simuliertem Wechselrichter ausprobieren (läuft im 30-fachen Zeitraffer) |
| `.\autostart.ps1` | Bei der Windows-Anmeldung unsichtbar im Hintergrund starten |
| `.\autostart.ps1 -Remove` | Autostart wieder entfernen |

**Wichtig:** Die Zeitpläne werden vom Programm ausgeführt, nicht vom Wechselrichter. Das Programm muss zu den
Ladezeiten laufen – am besten per Docker auf dem Server (siehe unten), sonst Autostart einrichten und den PC nachts
nicht in den Energiesparmodus schicken.

## So funktioniert das Netzladen

Das Verfahren ist dasselbe, das evcc und die Home-Assistant-Community seit Jahren nutzen:

1. Zu Beginn des Zeitfensters liest das Tool die aktuellen Werte und speichert sie (`data/state.json`).
2. Es setzt `power_mng.use_grid_power_enable = true`, `power_mng.battery_power_extern = −<Leistung>`,
   `power_mng.soc_min = 5 %` und zuletzt `power_mng.soc_strategy = 2` (Extern). Der Wechselrichter lädt dann mit
   dieser Leistung aus dem Netz. Das Absenken von `soc_min` ist nötig: Liegt der Ladestand unter dem minimalen
   Ladezustand, gilt die Batterie als leer – der Wechselrichter lädt dann nur mit der Erhaltungsladung
   (`soc_charge_power`, Werk 100 W) nach und ignoriert die externe Sollleistung. Die eigene Reserve wird vorher
   gesichert und gilt beim Halten und nach dem Laden wieder; in der Übersicht wird sie weiter angezeigt.
3. Ist der Ziel-Ladezustand erreicht, wird die Batterie bis Fensterende gehalten (Sollleistung 0 W) oder – je nach
   Einstellung – an die Automatik zurückgegeben. Im selben Fenster wird nicht erneut gestartet (kein Pendeln).
4. Am Ende werden die gesicherten Originalwerte zurückgeschrieben und zur Kontrolle zurückgelesen.

Sicherheitsnetze:

- Jeder Schreibzugriff wird zurückgelesen; Abweichungen landen im Protokoll.
- Startet der Wechselrichter während des Ladens neu (Werte fallen zurück), setzt das Tool sie erneut.
- Beim Beenden (Strg+C) wird sauber zurückgestellt. Nach einem Absturz oder Stromausfall des PCs erkennt das Tool
  beim nächsten Start den offenen Zustand und stellt zurück.
- Läuft eine Batterie-Inbetriebnahme oder Kalibrierung (z. B. über die RCT-App), greift RCT Control nicht ein: Zeitpläne und manuelles Laden sind ausgesetzt, die Oberfläche zeigt einen Hinweis. Erkannt wird das am Sonderzustand der Batterie, an einer Kalibrierladung aus dem Netz (Ladeziel über dem eingestellten Maximum, Batterie lädt, Strom kommt aus dem Netz) oder daran, dass die Batterie im Kalibrier-Zustand auf das erzwungene Ladeziel geregelt wird. Beginnt eine Kalibrierung, während RCT Control lädt, gibt es die Steuerung sofort zurück.
- Ladeleistung ist auf „Maximale Ladeleistung“ und die Nennleistung des Wechselrichters begrenzt; das Ziel auf den
  maximalen Ladezustand.
- „System → Normalbetrieb sofort herstellen“ setzt SOC-Strategie „Intern“ und Sollleistung 0 W.

Alle Werte landen nur im Arbeitsspeicher des Wechselrichters. Das Tool schreibt **nie** nach `com_service`
(dauerhaftes Speichern im Flash) – der Flash-Speicher verschleißt dadurch nicht. Einstellungen gelten deshalb bis zum
nächsten Neustart des Wechselrichters.

## Welche Einstellungen änderbar sind – und warum nicht alle

Das RCT-Protokoll prüft geschriebene Werte nicht. Ein falscher Wert wird einfach übernommen und kann Wechselrichter
oder Batterie beschädigen. Änderbar sind daher nur Parameter, die etablierte Projekte (evcc, rctpower_writesupport,
mlnoga/rct) im Alltag schreiben – jeweils mit festen Grenzen und Plausibilitätsprüfung:

| Parameter | Bedeutung | Grenzen |
|---|---|---|
| `power_mng.soc_min` | Minimaler Ladezustand (Reserve) | 5–95 %, < max − 5 % |
| `power_mng.soc_max` | Maximaler Ladezustand | 30–100 %, > min + 5 % |
| `power_mng.soc_charge` | Erhaltungsladung ab | 0–94 %, < min |
| `power_mng.soc_charge_power` | Leistung der Erhaltungsladung | 0–3000 W |
| `power_mng.soc_min_island` | Minimaler Ladezustand im Inselbetrieb | 5–95 % |
| `power_mng.use_grid_power_enable` | Energie externer Wechselrichter nutzen | an/aus |
| `buf_v_control.power_reduction` | Einspeisebegrenzung | 0–100 % |
| `p_rec_lim[1]` | Max. Entladeleistung Batterie → Netz | 0 W bis Nennleistung |

Netzschutz-Parameter (Spannungs-/Frequenzgrenzen, NSM, FRT, Zuschaltbedingungen) sind nach VDE-AR-N 4105 Sache des
Installateurs und bleiben lesbar, aber gesperrt.

## Auf dem Server mit Docker

```bash
cp .env.example .env        # IP des Wechselrichters und ein Erst-Passwort eintragen
docker compose up -d --build
```

Die Oberfläche läuft dann unter `http://<server-ip>:8765`. Daten (Einstellungen, Verlauf, Passwort-Hash, Sitzungen)
liegen im Volume `rct-data`. Der Container läuft ohne Root-Rechte mit schreibgeschütztem Dateisystem und meldet
seinen Zustand über `/api/health`.

- **Zeitzone**: `TZ` (Standard `Europe/Berlin`) – die Zeitpläne laufen in dieser Ortszeit.
- **Erst-Passwort**: `RCT_PASSWORD` wird nur beim allerersten Start übernommen und gehasht gespeichert. Danach in der
  Oberfläche unter *System* ändern.
- **Passwort vergessen**:
  `docker compose run --rm -e RCTCONTROL_PASSWORD='neues-passwort' rct-control python -m rctcontrol --reset-password`
- **Gerätesuche** im Heimnetz klappt aus dem Container nur mit `network_mode: host` (Linux) – die IP direkt einzutragen
  reicht aber völlig.

Alle Startoptionen gibt es auch als Umgebungsvariablen: `RCTCONTROL_INVERTER`, `RCTCONTROL_BIND`, `RCTCONTROL_PORT`,
`RCTCONTROL_DATA`, `RCTCONTROL_PASSWORD`, `RCTCONTROL_READ_ONLY`, `RCTCONTROL_PUBLIC_URL`, `RCTCONTROL_TRUSTED_PROXIES`.

## In Home Assistant als App

RCT Control lässt sich als App (früher „Add-on“) in Home Assistant OS bzw. Supervised installieren. Die komplette
Oberfläche erscheint dann als eigene Seite in der Seitenleiste – am Rechner wie in der Companion-App.

[![Repository in Home Assistant hinzufügen](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Flcsl90%2FRCT-Power-Control)

1. Den Knopf oben nutzen – oder in Home Assistant unter *Einstellungen → Apps → App installieren → ⋮ →
   Repositories* die Adresse `https://github.com/lcsl90/RCT-Power-Control` eintragen.
2. **RCT Control** installieren, starten und **In der Seitenleiste anzeigen** einschalten.
3. In RCT Control unter *System* die IP des Wechselrichters eintragen (oder in der Konfiguration der App).

Angemeldet wird über Home Assistant (nur Administratoren sehen die Seite); RCT Control nimmt dort nur Anfragen über
den Ingress-Proxy des Supervisors an und öffnet keinen Port ins Heimnetz. Eigenes Passwort und Passkeys entfallen.
Daten liegen im Datenordner der App und sind in den Backups von Home Assistant enthalten. Optionen und Hinweise
stehen im Reiter *Dokumentation* der App ([DOCS.md](home-assistant/rct_control/DOCS.md)).

Die App braucht Home Assistant auf **amd64** oder **aarch64** (z. B. Raspberry Pi 4/5, Home Assistant Green/Yellow).

**Für Entwickler – neue Version veröffentlichen:** Version in `home-assistant/rct_control/config.yaml`,
`pyproject.toml` und `rctcontrol/__init__.py` erhöhen und in `home-assistant/rct_control/CHANGELOG.md` beschreiben (ein
Test prüft, dass alles zusammenpasst). Nach dem Merge auf `main` baut die CI das Image für beide Architekturen und
legt es unter `ghcr.io/lcsl90/rct-control-homeassistant:<version>` ab; Home Assistant bietet dann das Update an. Eine
bereits veröffentlichte Version wird nie überschrieben. Nach dem allerersten Build einmalig auf GitHub unter
*Packages → rct-control-homeassistant → Package settings* die Sichtbarkeit auf **Public** stellen – sonst kann
Home Assistant das Image nicht laden.

## Anmeldung: Passwort und Passkeys

Sobald die Oberfläche im Netzwerk erreichbar ist (`--bind 0.0.0.0`, im Docker-Container immer), ist ein Passwort
Pflicht. Es wird mit scrypt gehasht gespeichert, Sitzungen laufen per Cookie (12 Stunden bzw. 30 Tage mit
„angemeldet bleiben“), Fehlversuche werden pro IP gebremst. Beim Ändern des Passworts werden alle anderen Geräte
abgemeldet.

**Passkeys** (Fingerabdruck, Face ID, Windows Hello) lassen die Browser nur über **HTTPS mit einem Hostnamen** zu –
nicht über eine IP-Adresse wie `http://10.0.0.5:8765`. Wer Passkeys nutzen will, stellt einen Reverse Proxy mit
Zertifikat davor, z. B. Caddy:

```
rct.example.de {
    reverse_proxy 127.0.0.1:8765
}
```

und setzt `RCT_PUBLIC_URL=https://rct.example.de` (sowie `RCT_TRUSTED_PROXIES` auf die IP des Proxys, falls er nicht auf
demselben Rechner läuft). Danach unter *System → Passkeys* einen Passkey anlegen. Ohne HTTPS funktioniert die
Anmeldung weiterhin mit Passwort.

## Ladeplanung und Strompreise

| Strategie | Verhalten |
|---|---|
| Sofort ab Fensterbeginn | lädt zu Fensterbeginn los, bis das Ziel erreicht ist |
| Fertig bis Fensterende | rechnet aus Ladestand, Kapazität und Leistung (inkl. 8 % Ladeverlust, 15 % und 15 min Reserve) den spätesten Start aus |
| Günstigste Zeiten | wählt die billigsten Viertel-/Stunden im Fenster, die für das Ziel nötig sind; optional nur unter einer Preisgrenze. Ohne Preisdaten wird wie „Fertig bis Fensterende“ geladen |

Die Planung wird bei jeder Abfrage des Wechselrichters neu bewertet; ein einmal begonnener Abschnitt wird nicht abgebrochen (kein Pendeln).
Eine **PV-Schwelle** lässt das Fenster ausfallen, wenn für den Tag des Fensterendes mehr Ertrag vorhergesagt ist.
Laufen mehrere Fenster gleichzeitig, gewinnt Laden vor Entladesperre.

**Tibber**: Token unter <https://developer.tibber.com/settings/access-token> erzeugen und unter *Netzladen → Strompreis*
eintragen. Er bleibt auf dem Server und wird nie wieder an die Oberfläche geschickt. Tibber veröffentlicht die Preise
für morgen gegen 13 Uhr; das Tool fragt bis dahin regelmäßig nach.

**Börsenpreis**: Day-Ahead-Preise der Gebotszone von [Energy-Charts](https://www.energy-charts.info) (Fraunhofer ISE),
umgerechnet als `Börsenpreis × (1 + MwSt.) + Aufschlag`.

**PV-Prognose**: [forecast.solar](https://forecast.solar) (kostenlos, max. 12 Abrufe pro Stunde). Dafür werden der
Standort (auf zwei Nachkommastellen ≈ 1 km gerundet) und die Anlagendaten übertragen.

## Zugriff aus dem Heimnetz ohne Docker

Standardmäßig ist die Oberfläche nur auf diesem PC erreichbar. Für den Zugriff vom Handy:

```powershell
.\.venv\Scripts\python.exe -m rctcontrol --bind 0.0.0.0 --password "dein-langes-passwort"
```

Ohne Passwort verweigert das Programm diesen Modus. Das Passwort wird beim ersten Start übernommen und danach in der
Oberfläche geändert. Die Windows-Firewall fragt beim ersten Start nach.

## Dateien

- `rctcontrol/` – Programm (Protokoll, Netzlade-Logik, Webserver, Oberfläche, Simulator)
- `data/` – Einstellungen (`config.json`), Laufzeitzustand (`state.json`), Protokoll, Verlauf, Strompreise,
  Anmeldung (`auth.json`, `sessions.json` – nur Hashes), Logdatei
- `Dockerfile` (Ziele `standalone` und `homeassistant`), `docker-compose.yml`, `.env.example` – Betrieb auf dem Server
- `repository.yaml`, `home-assistant/rct_control/` – Home-Assistant-App (Beschreibung, Doku, Icon, Übersetzungen)
- `.github/workflows/` – Tests und Image der App
- `tests/` – automatische Tests gegen den simulierten Wechselrichter: `.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt` und dann `.\.venv\Scripts\python.exe -m pytest`

## Hinweise

- Möglichst keine anderen Programme (RCT-App, Home Assistant, evcc) gleichzeitig die Batterie **steuern** lassen –
  sie würden sich gegenseitig überschreiben. Lesen parallel ist unproblematisch.
- Nutzung auf eigenes Risiko. RCT Power ist eine Marke der RCT Power GmbH; dieses Tool ist kein offizielles Produkt.
- Protokoll-Bibliothek: [rctclient](https://github.com/svalouch/python-rctclient) (GPL-3.0).
