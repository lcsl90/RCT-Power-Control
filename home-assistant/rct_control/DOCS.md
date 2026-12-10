# RCT Control

Lokale Steuerung für RCT-Power-Wechselrichter (Power Storage DC/AC) und RCT-Batterien – als eigene Seite
in Home Assistant, ohne Cloud: Netzladen nach Zeitplan und Strompreis, Übersicht mit Verlauf und
Batteriemodulen, Einstellungen des Wechselrichters und alle rund 830 Parameter zum Nachschlagen.

## Einrichten

1. RCT Control starten und auf **Öffnen der Weboberfläche** klicken – oder **In der Seitenleiste anzeigen**
   einschalten. Dann steht **RCT Control** dauerhaft in der Seitenleiste von Home Assistant, am Rechner wie in
   der Companion-App.
2. In RCT Control unter **System** die IP-Adresse des Wechselrichters eintragen und speichern. Alternativ die
   Adresse in der Konfiguration der App hinterlegen (siehe unten).
3. Unter **Netzladen** Zeitpläne, Strompreis (Tibber oder Börsenpreis) und PV-Prognose einrichten.

## Konfiguration

| Option | Bedeutung |
|---|---|
| `inverter_host` | IP-Adresse oder Hostname des Wechselrichters, z. B. `192.168.1.50`. Wird bei **jedem Start** der App übernommen. Leer lassen, um die Adresse in RCT Control unter *System* zu pflegen. |
| `read_only` | Nur lesen: Es wird garantiert nichts an den Wechselrichter geschrieben – Zeitpläne, Netzladen und Einstellungen sind abgeschaltet. |
| `debug_logging` | Ausführliches Protokoll im Reiter *Protokoll* der App, etwa für die Fehlersuche. |

Alles andere – Zeitpläne, Strompreis, PV-Prognose, Abfrageintervall – stellst du direkt in RCT Control ein.

## Gut zu wissen

- **Anmeldung:** Die Seite ist nur über Home Assistant erreichbar und nur für Administratoren sichtbar. Ein
  eigenes Passwort gibt es in der App nicht, und es wird kein Port ins Heimnetz geöffnet.
- **Zeitpläne laufen in der App**, nicht im Wechselrichter. Da Home Assistant ohnehin dauerhaft läuft, ist das
  ideal. Wird die App gestoppt oder aktualisiert, stellt sie laufendes Netzladen vorher sauber zurück.
- **Gerätesuche:** Apps laufen in einem eigenen Netz, die Suche nach dem Wechselrichter findet ihn dort nicht.
  Bitte die IP-Adresse eintragen – am besten im Router eine feste IP für den Wechselrichter vergeben.
- **Datensicherung:** Einstellungen, Zeitpläne, Verlauf und Protokoll liegen im Datenordner der App und sind in
  den Backups von Home Assistant enthalten (nur die Logdateien nicht).
- **Zeitzone:** Die Zeitpläne laufen in der Zeitzone, die in Home Assistant eingestellt ist.
- **Nur ein Programm steuert:** Möglichst keine andere Integration (RCT-App, evcc, Automationen mit
  Schreibzugriff) gleichzeitig die Batterie steuern lassen – sie würden sich gegenseitig überschreiben. Lesen
  parallel ist unproblematisch.
- Es wird nie in den Flash-Speicher des Wechselrichters geschrieben; Einstellungen gelten bis zu dessen nächstem
  Neustart. Mehr dazu im [README](https://github.com/lcsl90/RCT-Power-Control#readme).

## Fehlersuche

- **„Nicht verbunden“:** IP-Adresse und Port (Standard 8899) unter *System* prüfen. Der Wechselrichter muss
  von Home Assistant aus im Netz erreichbar sein.
- **Meldung „nur über Home Assistant erreichbar“:** Die Oberfläche wurde direkt über eine IP-Adresse
  aufgerufen. Bitte über die Seitenleiste bzw. „Öffnen der Weboberfläche“ öffnen.
- Für Details `debug_logging` einschalten, die App neu starten und den Reiter *Protokoll* ansehen.

Nutzung auf eigenes Risiko. RCT Power ist eine Marke der RCT Power GmbH; diese App ist kein offizielles Produkt.
