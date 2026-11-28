# Projektkontext

Marksman ist ein selbst gehosteter Lesezeichen-Manager: Lesezeichen mit Tags,
Volltextsuche, Favoriten, Import (Browser-HTML, eigener JSON-Export) und
Export (JSON mit Icons). Backend `server.py` (ein Prozess, SQLite),
Oberfläche unter `static/`.

Die Programmversion steht in `server.py` (`__version__`).

Das Repository ist öffentlich. In Code, Commits, Issues, PRs und Doku stehen
keine persönlichen Daten, keine internen Namen, Hosts, Adressen, Tokens oder
Hinweise auf andere (private) Projekte. Beispiele nutzen `example.com`.

## Grenzen

- Python 3.9+ und nur die Standardbibliothek (`http.server`, `sqlite3`,
  `json`, `html.parser`, `hmac`, `secrets`, `unittest`). Keine Fremdpakete,
  kein `pip install`, kein Build-Schritt. Eine neue Abhängigkeit nur mit
  Begründung in `docs/entscheidungen.md`.
- Keine Anfragen an fremde Dienste, weder vom Server noch aus dem Browser:
  kein Google (Favicon-Dienst, Fonts), kein CDN, keine Analyse. Icons kommen
  aus dem Import (`ICON=` der Browser-Exporte) oder werden hochgeladen;
  sonst zeichnet die Oberfläche ein Buchstaben-Icon. Der Server holt keine
  URLs ab (kein SSRF).
- Die Oberfläche lädt nur eigene Dateien. CSP ohne `unsafe-inline`: kein
  Inline-Skript, keine `onclick`-Attribute, kein `style=` im HTML; Ereignisse
  über `addEventListener`. Daten aus der API nie per `innerHTML` einsetzen,
  sondern über `textContent`/DOM-Knoten.
- Zugriff nur mit Zugangstoken (Kopf `X-Marksman-Token`), Vergleich mit
  `hmac.compare_digest`. Schreibende Anfragen nur als `application/json`
  mit eigenem `Origin`; der `Host`-Kopf wird geprüft (DNS-Rebinding). Kein
  CORS. Standardbindung `127.0.0.1`.
- URLs nur mit `http`, `https`, `ftp` oder `mailto`. Hochgeladene Icons
  werden am Inhalt (Magic Bytes) geprüft, nicht an der Endung; Grösse
  begrenzt. SVG wird mit eigener, sandboxender CSP ausgeliefert.
- Jede Eingabe hat eine Obergrenze (Anfragegrösse, Feldlängen, `limit`).
  SQL nur mit Platzhaltern; Suchbegriffe für FTS5 werden gequotet.
- Bestehende Datenbanken bleiben lesbar: Schemaänderungen als Migration in
  `Store._migrate` (Spalte prüfen, dann `ALTER TABLE`), nie Daten verwerfen.
- Start und Betrieb über die Skripte im Wurzelverzeichnis: `start-web.sh`
  (Vordergrund, öffnet den Browser), `dienst-einrichten.sh` /
  `dienst-stoppen.sh` (systemd-User-Dienst mit Linger). Das Token nie als
  Argument (Prozessliste), nur über Umgebung bzw. die Datei
  `~/.config/marksman/dienst.env` (`0600`); die Startmeldung mit Token nicht
  ins Journal (`StandardOutput=null`).
- Jeder PR bringt ein Update-Skript mit (eine Datei, Kopieren und Einfügen
  statt Git): nach dem letzten Commit `git fetch origin main` und
  `python3 tools/update_skript.py`, dann `updates/update_NNNN.py` committen;
  nach weiteren Commits neu erzeugen (gleiche Nummer). Die CI prüft es
  (`--pruefen`). Siehe `updates/LIESMICH.md`.

## Wo die Wahrheit steht

- Bedienung, Start, Dienst, Docker: `README.md`
- Start- und Dienstskripte: `start-web.sh`, `dienst-einrichten.sh`,
  `dienst-stoppen.sh` (Tests `tests/test_skripte.py`)
- Update-Skripte: Werkzeug `tools/update_skript.py`, Skripte und Bedienung
  `updates/` (Tests `tests/test_update_skript.py`)
- Warum es so ist: `docs/entscheidungen.md`
- Server, API, Schema, Sicherheitsprüfungen: `server.py`
- Oberfläche: `static/index.html`, `static/app.js`, `static/style.css`
- Tests: `python3 -m unittest discover -s tests -t .`
  (`tests/test_server.py` startet den Server mit temporärer Datenbank)
- CI: `.github/workflows/tests.yml` (Python 3.9 und aktuell)

## Token sparen

Grosses Kontextfenster ist kein Budget. Diese Datei ist das
Inhaltsverzeichnis; eine Datei wird nur geöffnet, wenn der Auftrag diese
Stelle braucht.

- Erst die kleinste Stelle: Suche mit Pfad und Muster, dann nur den Treffer
  lesen. Ganze Dateien nur unter etwa 200 Zeilen oder wenn der Auftrag die
  Datei selbst ist.
- Was schon im Kontext steht, nicht erneut lesen. Kein Subagent für eine
  Frage, die eine Suche beantwortet.
- Nur die betroffenen Tests ausführen, ohne `-v`. Bei einem Fehler nur
  Testname und Meldung lesen.
- Shell-Ausgaben begrenzen. Datenbanken, Exporte und `updates/update_*.py`
  (Base64-Inhalt) nicht in den Kontext.
- Antworten kurz: geänderte Stelle und Ergebnis. Eine Datei nicht neu
  schreiben, um eine lokale Stelle zu ändern.

## Wenn der Chat voll ist

Diese Datei liegt im nächsten Chat schon vor. Den bisherigen Verlauf
übernimmt sie nicht. Für den letzten Auftrag einen Satz, woran
weitergearbeitet wird, oder den offenen Diff zeigen.
