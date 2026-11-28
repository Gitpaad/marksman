# Update-Skripte (eine Datei je Update)

Jeder PR bringt ein Skript `update_NNNN.py` mit: reiner Text (ASCII), alle
Änderungen des PR darin. Auf dem Rechner, auf dem Marksman läuft, einmal
einfügen oder hinkopieren und ausführen: die Dateien sind auf dem Stand des
PR. Dafür braucht es dort weder Git noch Netz; Kopieren und Einfügen genügt
(z. B. über eine Remote-Desktop-Zwischenablage).

## Auf dem Rechner mit Marksman

Die Skripte der Reihe nach einspielen, jedes genau einmal (die Nummer steht im
Namen, Basis und Stand im Kopf des Skripts).

1. Auf GitHub `updates/update_NNNN.py` öffnen, «Raw», alles markieren, kopieren
   (oder die Datei herunterladen).
2. Im Terminal, im Ordner von Marksman (dort, wo `server.py` liegt):

   ```bash
   cat > ~/update_NNNN.py
   ```

   Einfügen, Enter, dann Strg+D. (Ein Editor kann beim Einfügen einrücken;
   `cat` nicht. Beim Inhalt am Ende schadet Einrücken nicht.)

3. Erst prüfen, dann einspielen:

   ```bash
   python3 ~/update_NNNN.py --pruefen
   ```

   ```bash
   python3 ~/update_NNNN.py
   ```

4. Läuft der Dienst: `systemctl --user restart marksman` (oder
   `./dienst-stoppen.sh`, dann `./dienst-einrichten.sh`). Läuft
   `./start-web.sh`: mit Strg+C beenden und neu starten.

Die Datenbank (`marksman.db`) und das Token gehören nicht zum Update und
bleiben unberührt. Vor grossen Updates trotzdem den Export (📤) sichern.

Was das Skript tut:

- Es prüft zuerst den Text selbst (Prüfsumme): fehlt beim Kopieren etwas,
  bricht es ab, ohne etwas zu ändern.
- Es prüft jede Datei gegen den erwarteten Stand (Prüfsumme vorher). Weicht eine
  ab (lokal geändert, oder ein früheres Update fehlt), ändert es **nichts** und
  nennt die Dateien. Fehlt ein früheres Update, zuerst dieses einspielen.
- Es sichert jede Datei, die es überschreibt oder löscht, nach
  `.update-sicherung/update_NNNN_<Zeit>/`. Zurück:
  `python3 ~/update_NNNN.py --zurueck .update-sicherung/update_NNNN_<Zeit>`
- Zweimal ausgeführt: «Schon auf dem Stand, nichts zu tun.»
- `--trotzdem` überschreibt abweichende Dateien (alte Fassung in der
  Sicherung). Das geht nur bei Dateien, die das Skript ganz mitbringt; kleine
  Änderungen an grossen Dateien bringt es nur als Änderung mit (sonst würde
  der Text zu lang).

Ist der Rechner auf einem anderen Stand (mehrere Updates verpasst, oder lokal
geändert), lässt sich ein Skript von genau diesem Stand aus erzeugen:
`python3 tools/update_skript.py --von <Commit> --voll --ausgabe ~/nachholen.py`
(mit `--voll` jede Datei ganz, dann greift auch `--trotzdem`).

## Im PR (Entwicklung)

Am Ende jedes PR, nach dem letzten Commit:

```bash
git fetch origin main
```

```bash
python3 tools/update_skript.py
```

Dann `updates/update_NNNN.py` committen. Basis ist der Abzweig von `main`,
`updates/` selbst gehört nicht zum Inhalt. Kommen danach Commits dazu, das
Skript neu erzeugen: es behält seine Nummer. Ist `main` inzwischen weiter
(anderer PR gemergt), zuerst `main` in den Zweig holen, dann neu erzeugen; so
setzt das Skript auf dem Stand nach dem vorigen Update auf und bekommt die
nächste Nummer. Die CI prüft im PR mit `python tools/update_skript.py --pruefen`,
ob das Skript zu den Änderungen passt.

Grösse: das Skript bringt neue und stark geänderte Dateien ganz, sonst nur die
geänderten Zeilen. Über 1 MB warnt das Werkzeug: ob die Zwischenablage das
ganz überträgt, vorher ausprobieren (die Prüfsumme meldet es sonst).
