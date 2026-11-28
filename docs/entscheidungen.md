# Entscheidungen

Warum Marksman so gebaut ist. Neue Entscheidungen unten anfügen.

## Nur Standardbibliothek

Bis 1.x liefen FastAPI, Uvicorn und aiosqlite (aiosqlite wurde nie benutzt).
Seit 2.0 genügt `http.server` (`ThreadingHTTPServer`) mit `sqlite3`: kein
`pip install`, keine Lieferkette, läuft überall, wo Python 3.9+ läuft. Uploads
gehen als JSON (Datei im Browser gelesen), damit kein Multipart-Parser nötig
ist (`cgi` fehlt ab Python 3.13).

## Keine fremden Dienste

1.x holte Favicons über Googles Favicon-Dienst: jede gespeicherte Domain ging
an Google, ohne Netz gab es keine Icons. Jetzt:

- Browser-Exporte bringen Icons als `ICON="data:…"` mit; der Import übernimmt sie.
- Icons lassen sich je Lesezeichen hochladen.
- Sonst zeigt die Oberfläche einen farbigen Anfangsbuchstaben.

Der Server lädt bewusst keine Favicons von den Zielseiten nach: das wäre eine
Anfrage an beliebige, vom Benutzer bestimmte Adressen (SSRF) und verriete
die Lesezeichen an die Seiten.

Icons liegen in der Tabelle `icons` (BLOB, nach SHA-256 dedupliziert), der
Inhalt wird an den Magic Bytes erkannt. SVG ist erlaubt; der Server liefert
Icons mit `Content-Security-Policy: sandbox` und nur mit Token aus, die
Oberfläche zeigt sie per `<img>` (dort laufen keine Skripte).

## Zugangstoken und Herkunftsprüfung

1.x hatte keinen Schutz, band an `0.0.0.0` und erlaubte CORS für jede Herkunft:
jede Webseite im Browser konnte alle Lesezeichen lesen, ändern und löschen.
Jetzt:

- Standardbindung `127.0.0.1`; ins Netz nur ausdrücklich (`--host`), dann mit HTTPS.
- Token im Kopf `X-Marksman-Token` (kein Cookie, also kein CSRF), beim ersten
  Start erzeugt und neben der Datenbank abgelegt (Rechte `0600`), damit die
  Adresse über Neustarts gleich bleibt. Abschaltbar nur ausdrücklich
  (`--no-token`) für einen vorgeschalteten Proxy mit eigener Anmeldung.
- `Host`-Kopf geprüft (DNS-Rebinding), fremdes `Origin` abgewiesen, Schreiben
  nur als `application/json`, kein CORS.
- Die Oberfläche läuft unter strikter CSP (`script-src 'self'`, kein
  `unsafe-inline`); API-Daten kommen nur über `textContent` ins DOM.

## Eingaben

- URL-Schemata nur `http`, `https`, `ftp`, `mailto` (1.x speicherte
  `javascript:` und führte es beim Klick aus). Ohne Schema wird `https://` ergänzt.
- Suchbegriffe werden für FTS5 gequotet (1.x: Sonderzeichen wie `"` oder `-`
  lösten einen Serverfehler aus).
- Tags werden normalisiert gespeichert (`a,b`) und exakt gefiltert (1.x: `py`
  fand auch `python`, `%` fand alles).
- Obergrenzen für Anfrage (20 MB), Felder, Tags, Icons und `limit`.
