# Änderungen

## 1.3.0

- Netzladen lädt jetzt auch dann mit der eingestellten Leistung, wenn der Ladestand unter dem minimalen
  Ladezustand (Reserve) liegt. Bisher lud der Wechselrichter in diesem Fall nur mit der Erhaltungsladung
  (Werkseinstellung 100 W). Die Reserve wird dafür während des Ladens vorübergehend auf 5 % gesenkt und
  danach wiederhergestellt – auch nach einem Neustart oder Absturz.
- Übersicht und Einstellungen zeigen während des Ladens weiter die eigene Reserve.
- Verlauf: Der Ladestand wird wieder genau gespeichert (bisher nur in 10-%-Stufen).

## 1.2.0

- Erste Version als Home-Assistant-App: RCT Control erscheint als eigene Seite in Home Assistant
  (Ingress), angemeldet wird über Home Assistant.
- Optionen der App: Wechselrichter-Adresse, Nur-Lese-Modus, ausführliches Protokoll.
- Die Oberfläche funktioniert unter einem Pfad-Präfix (relative Adressen).
