#!/usr/bin/env python3
"""Update-Skript zum Kopieren: alle Änderungen eines PR in einer .py-Datei.

Auf einen Rechner ohne Git (oder ohne Dateitransfer, nur mit Zwischenablage,
etwa über Remote-Desktop) kommt ein Update so in einer einzigen Datei: Text
kopieren, dort als .py-Datei einfügen, im Ordner von Marksman ausführen --
die Dateien sind auf dem Stand des PR. Dieses Werkzeug schreibt je PR ein
eigenständiges Skript ``updates/update_NNNN.py``.

Das erzeugte Skript

- braucht nur die Standardbibliothek (Python 3.6+) und ist reines ASCII
  (übersteht die Zwischenablage);
- trägt je Datei die Prüfsumme vorher und nachher und den neuen Inhalt
  (ZIP, Base64);
- ändert nichts, solange eine Datei vom erwarteten Stand abweicht (lokal
  geändert, oder ein früheres Update fehlt), ausser mit ``--trotzdem``;
- sichert jede Datei, die es überschreibt oder löscht, nach
  ``.update-sicherung/`` und nimmt das Update mit ``--zurueck`` wieder zurück.

Aufruf am Ende jedes PR (nach dem letzten Commit, dann das Skript committen):

    git fetch origin main
    python3 tools/update_skript.py

Basis ist der Abzweig vom Hauptzweig (``git merge-base origin/main HEAD``),
Stand der letzte Commit. ``updates/`` selbst gehört nicht zum Inhalt. Hat der
Zweig schon ein Update-Skript, wird es mit derselben Nummer neu geschrieben;
sonst bekommt es die nächste freie Nummer.
"""

from __future__ import annotations

import argparse
import ast
import base64
import difflib
import hashlib
import io
import re
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

ORDNER = "updates"
#: Ab dieser Grösse warnen: Zwischenablagen (Remote-Desktop) sind oft begrenzt;
#: grosse Texte vorher ausprobieren.
WARNGROESSE = 1_000_000
_ZEILE = 76
_VERSION = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.M)
#: Version 1.x stand nur im Aufruf FastAPI(..., version="1.0.0").
_VERSION_ALT = re.compile(r'\bversion="([^"]+)"')
_NAME = re.compile(r"^update_(\d{4})\.py$")


class Fehler(RuntimeError):
    pass


def delta(alt: bytes, neu: bytes) -> bytes:
    """Änderung zeilenweise (an b"\\n" getrennt): je Block ``i1 i2 n bytes`` und der neue Text.

    Ersetzt die Zeilen ``alt[i1:i2]`` durch ``n`` neue Zeilen. Gegenstück:
    ``_delta_anwenden`` im erzeugten Skript (gleicher Code, siehe VORLAGE).
    """
    a, b = alt.split(b"\n"), neu.split(b"\n")
    teile = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        text = b"\n".join(b[j1:j2])
        teile.append(b"%d %d %d %d\n" % (i1, i2, j2 - j1, len(text)) + text)
    return b"".join(teile)


def _git(repo: Path, *args: str) -> bytes:
    lauf = subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    if lauf.returncode != 0:
        raise Fehler(f"git {' '.join(args)}: {lauf.stderr.decode(errors='replace').strip()}")
    return lauf.stdout


def _text(repo: Path, *args: str) -> str:
    return _git(repo, *args).decode("utf-8").strip()


def _basis(repo: Path) -> str:
    for haupt in ("origin/main", "main"):
        try:
            _git(repo, "rev-parse", "--verify", "--quiet", haupt)
        except Fehler:
            continue
        return _text(repo, "merge-base", haupt, "HEAD")
    raise Fehler("Kein Hauptzweig (origin/main oder main) gefunden: --von angeben.")


def _version(repo: Path, commit: str) -> str:
    try:
        quelle = _git(repo, "show", f"{commit}:server.py").decode("utf-8")
    except Fehler:
        return "?"
    treffer = _VERSION.search(quelle) or _VERSION_ALT.search(quelle)
    return treffer.group(1) if treffer else "?"


def _aenderungen(repo: Path, von: str, bis: str) -> list[tuple[str, str]]:
    """(Status A/M/D/T, Pfad) aller Dateien ausser ``updates/``, ohne Umbenennungen."""
    roh = _git(repo, "diff", "--no-renames", "--name-status", "-z", von, bis, "--",
               ".", f":(exclude){ORDNER}")
    teile = [t.decode("utf-8") for t in roh.split(b"\0") if t]
    return list(zip(teile[0::2], teile[1::2]))


def _modus(repo: Path, commit: str, pfad: str) -> str:
    zeile = _text(repo, "ls-tree", commit, "--", pfad)
    return zeile.split()[0] if zeile else ""


def _blob(repo: Path, commit: str, pfad: str) -> bytes:
    return _git(repo, "show", f"{commit}:{pfad}")


def _eigene(repo: Path, von: str, bis: str | None = None) -> list[str]:
    """Update-Skripte, die der Zweig seit der Basis neu angelegt hat.

    Ohne ``bis`` gegen das Arbeitsverzeichnis (auch noch nicht committete).
    Nur neu angelegte zählen: ein Skript, das schon im Hauptzweig liegt, gehört
    einem anderen PR und wird nie überschrieben.
    """
    eigene = set(_text(repo, "diff", "--name-only", "--diff-filter=A", von,
                       *([bis] if bis else []), "--", ORDNER).splitlines())
    if not bis:
        eigene |= set(_text(repo, "ls-files", "--others", "--exclude-standard", "--",
                            ORDNER).splitlines())
    return sorted(p for p in eigene if _NAME.match(Path(p).name))


def _nummer(repo: Path, von: str) -> int:
    """Nummer des Update-Skripts dieses Zweigs, sonst die nächste freie."""
    eigene_nr = [int(Path(p).stem.split("_")[1]) for p in _eigene(repo, von)]
    if len(eigene_nr) > 1:
        raise Fehler(f"Der Zweig hat mehrere Update-Skripte ({eigene_nr}); eins ist genug, "
                     "--nummer angeben.")
    if eigene_nr:
        return eigene_nr[0]
    ordner = repo / ORDNER
    alle = [int(m.group(1)) for p in ordner.glob("update_*.py") if (m := _NAME.match(p.name))] \
        if ordner.is_dir() else []
    return max(alle, default=0) + 1


def _ascii(wert: str) -> str:
    """Python-Literal, nur ASCII (Pfade mit Umlauten als Escape)."""
    return ascii(wert)


def _sammeln(repo: Path, von: str, bis: str, voll: bool = False
             ) -> tuple[list[tuple[str, str, str, str, bool, str]], str]:
    """(Einträge für DATEIEN, Inhalt als Base64-ZIP) für die Änderungen von ``von`` nach ``bis``."""
    aenderungen = _aenderungen(repo, von, bis)
    if not aenderungen:
        raise Fehler("Keine Änderungen zwischen Basis und Stand (ausser updates/).")
    dateien: list[tuple[str, str, str, str, bool, str]] = []
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for status, pfad in sorted(aenderungen, key=lambda e: e[1]):
            modus_alt = _modus(repo, von, pfad) if status != "A" else ""
            modus_neu = _modus(repo, bis, pfad) if status != "D" else ""
            for modus in (modus_alt, modus_neu):
                if modus and modus not in ("100644", "100755"):
                    raise Fehler(f"{pfad}: Modus {modus} (Link oder Untermodul) kann das "
                                 "Update-Skript nicht übertragen.")
            alt = _blob(repo, von, pfad) if modus_alt else b""
            vorher = hashlib.sha256(alt).hexdigest() if modus_alt else ""
            if status == "D":
                dateien.append(("loeschen", pfad, vorher, "", False, ""))
                continue
            inhalt = _blob(repo, bis, pfad)
            art, daten = "voll", inhalt
            if modus_alt and not voll:
                # Delta nur, wenn es deutlich kleiner ist; sonst der ganze Inhalt
                # (der hilft auch, wenn die Datei auf dem Zielrechner fehlt oder abweicht).
                d = delta(alt, inhalt)
                if len(zlib.compress(d, 9)) * 2 < len(zlib.compress(inhalt, 9)):
                    art, daten = "delta", d
            info = zipfile.ZipInfo(pfad, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, daten)
            dateien.append(("neu" if status == "A" else "aendern", pfad, vorher,
                            hashlib.sha256(inhalt).hexdigest(), modus_neu == "100755", art))
    return dateien, base64.b64encode(puffer.getvalue()).decode("ascii")


def erzeugen(repo: Path, von: str | None = None, bis: str = "HEAD", nummer: int | None = None,
             ausgabe: Path | None = None, voll: bool = False) -> tuple[Path, dict]:
    """Schreibt das Update-Skript und gibt (Pfad, Kennzahlen) zurück."""
    repo = Path(_text(repo, "rev-parse", "--show-toplevel"))
    von = _text(repo, "rev-parse", "--verify", (von or _basis(repo)) + "^{commit}")
    bis = _text(repo, "rev-parse", "--verify", bis + "^{commit}")
    dateien, paket = _sammeln(repo, von, bis, voll)
    nr = nummer if nummer is not None else _nummer(repo, von)

    kennzahlen = {
        "nummer": nr,
        "von": von[:10], "bis": bis[:10],
        "version_von": _version(repo, von), "version_bis": _version(repo, bis),
        "datum": _text(repo, "log", "-1", "--format=%cs", bis),
        "zweig": _text(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "neu": sum(1 for d in dateien if d[0] == "neu"),
        "aendern": sum(1 for d in dateien if d[0] == "aendern"),
        "loeschen": sum(1 for d in dateien if d[0] == "loeschen"),
        "delta": sum(1 for d in dateien if d[5] == "delta"),
    }
    text = _skript(kennzahlen, dateien, paket)
    ziel = ausgabe or repo / ORDNER / f"update_{nr:04d}.py"
    ziel.parent.mkdir(parents=True, exist_ok=True)
    ziel.write_bytes(text.encode("ascii"))
    kennzahlen["groesse"] = len(text.encode("ascii"))
    return ziel, kennzahlen


def pruefen(repo: Path, von: str | None = None, bis: str = "HEAD") -> list[str]:
    """Abweichungen zwischen dem Update-Skript des Zweigs und seinen Änderungen (leer: passt).

    Verglichen werden je Datei Aktion, Pfad, Prüfsummen und x-Bit, nicht Kopf
    und Inhalt: so passt das Skript auch zum Merge-Commit der CI, solange der
    Hauptzweig keine der Dateien inzwischen selbst geändert hat.
    """
    repo = Path(_text(repo, "rev-parse", "--show-toplevel"))
    von = _text(repo, "rev-parse", "--verify", (von or _basis(repo)) + "^{commit}")
    bis = _text(repo, "rev-parse", "--verify", bis + "^{commit}")
    eigene = _eigene(repo, von, bis)
    hinweis = ("Erzeugen: git fetch origin main && python3 tools/update_skript.py "
               "(vorher main in den Zweig holen, wenn main weiter ist), dann committen.")
    if not _aenderungen(repo, von, bis):
        return [f"Der Zweig ändert nichts ausser {ORDNER}/, braucht also kein Update-Skript: "
                f"{', '.join(eigene)}"] if eigene else []
    if not eigene:
        return [f"Kein Update-Skript in {ORDNER}/ für die Änderungen dieses Zweigs. {hinweis}"]
    if len(eigene) > 1:
        return [f"Mehrere Update-Skripte im Zweig: {', '.join(eigene)}; eins ist genug."]
    soll, _paket = _sammeln(repo, von, bis)
    quelle = _git(repo, "show", f"{bis}:{eigene[0]}").decode("ascii", "replace")
    baum = ast.parse(quelle)
    ist: list = []
    for knoten in baum.body:
        if isinstance(knoten, ast.Assign) and any(
                isinstance(z, ast.Name) and z.id == "DATEIEN" for z in knoten.targets):
            ist = ast.literal_eval(knoten.value)
    soll_satz = {d[:5] for d in soll}
    ist_satz = {tuple(d[:5]) for d in ist}
    fehler = [f"{eigene[0]}: fehlt oder veraltet: {d[0]} {d[1]}" for d in sorted(soll_satz - ist_satz)]
    fehler += [f"{eigene[0]}: zu viel oder veraltet: {d[0]} {d[1]}"
               for d in sorted(ist_satz - soll_satz)]
    if fehler:
        fehler.append(f"Das Update-Skript passt nicht zu den Änderungen des Zweigs. {hinweis}")
    return fehler


def _skript(k: dict, dateien: list[tuple[str, str, str, str, bool, str]], paket: str) -> str:
    zeilen = [f"    ({_ascii(a)}, {_ascii(p)},\n     {_ascii(v)},\n     {_ascii(n)}, {x}, {_ascii(art)}),"
              for a, p, v, n, x, art in dateien]
    ersetzen = {
        "@@NR@@": f"{k['nummer']:04d}",
        "@@VON@@": k["von"], "@@BIS@@": k["bis"],
        "@@VERSION_VON@@": k["version_von"], "@@VERSION_BIS@@": k["version_bis"],
        "@@DATUM@@": k["datum"],
        "@@ZWEIG@@": k["zweig"].encode("ascii", "replace").decode("ascii"),
        "@@ANZAHL@@": f"{k['neu']} neu, {k['aendern']} geaendert, {k['loeschen']} geloescht",
        "@@DATEIEN@@": "\n".join(zeilen),
        "@@PAKET_SHA256@@": hashlib.sha256(paket.encode("ascii")).hexdigest(),
        "@@PAKET@@": "\n".join(paket[i:i + _ZEILE] for i in range(0, len(paket), _ZEILE)),
    }
    text = VORLAGE
    for marke, wert in ersetzen.items():
        text = text.replace(marke, wert)
    return text


# Das erzeugte Skript. Reines ASCII (Umlaute als ae/oe/ue), Python 3.6+.
VORLAGE = '''#!/usr/bin/env python3
"""Update @@NR@@ fuer Marksman.

Basis:  Commit @@VON@@, Version @@VERSION_VON@@
Stand:  Commit @@BIS@@, Version @@VERSION_BIS@@ (@@DATUM@@, Zweig @@ZWEIG@@)
Inhalt: @@ANZAHL@@

Voraussetzung: der Ordner von Marksman ist auf dem Stand der Basis, d. h.
das vorige Update ist eingespielt. Sonst bricht das Skript ab, ohne etwas zu
aendern, und nennt die Dateien, die abweichen.

Anwenden, im Ordner von Marksman (dort, wo server.py liegt):

    python3 update_@@NR@@.py --pruefen     nur pruefen, nichts aendern
    python3 update_@@NR@@.py               einspielen

Weitere Optionen:
    --ziel ORDNER      Ordner von Marksman, wenn nicht der aktuelle
    --trotzdem         auch Dateien ueberschreiben, die abweichen
                       (die alte Fassung kommt in die Sicherung)
    --zurueck ORDNER   Update aus seiner Sicherung zuruecknehmen
                       (.update-sicherung/update_@@NR@@_<Zeit>)

Einfuegen ohne Editor, damit nichts eingerueckt wird:
    cat > update_@@NR@@.py     Enter, einfuegen, Enter, dann Strg+D

Erzeugt mit tools/update_skript.py. Nur Standardbibliothek.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

UPDATE = "@@NR@@"
BASIS = "@@VON@@"
BASIS_VERSION = "@@VERSION_VON@@"
STAND = "@@BIS@@"
STAND_VERSION = "@@VERSION_BIS@@"

#: (Aktion, Pfad, SHA-256 vorher, SHA-256 nachher, ausfuehrbar, Inhalt ganz/Aenderung)
DATEIEN = [
@@DATEIEN@@
]

PAKET_SHA256 = "@@PAKET_SHA256@@"


def _sha(daten):
    return hashlib.sha256(daten).hexdigest()


def _abbruch(text):
    print("FEHLER: " + text)
    sys.exit(1)


def _paket():
    """Inhalt je Pfad: ganze Datei ("voll") oder Aenderung ("delta")."""
    text = "".join(PAKET.split())
    if _sha(text.encode("ascii", "replace")) != PAKET_SHA256:
        _abbruch("Der Inhalt ist beim Kopieren beschaedigt oder unvollstaendig "
                 "(Pruefsumme stimmt nicht). Das Skript neu und ganz kopieren.")
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(text))) as zf:
        return {e[1]: zf.read(e[1]) for e in DATEIEN if e[0] != "loeschen"}


def _delta_anwenden(alt, delta):
    """Je Block 'i1 i2 n bytes' und Text: Zeilen alt[i1:i2] durch n neue ersetzen."""
    zeilen = alt.split(b"\\n")
    neu, bis, pos = [], 0, 0
    while pos < len(delta):
        ende = delta.index(b"\\n", pos)
        i1, i2, anzahl, laenge = (int(x) for x in delta[pos:ende].split())
        text = delta[ende + 1:ende + 1 + laenge]
        pos = ende + 1 + laenge
        neu.extend(zeilen[bis:i1])
        if anzahl:
            neu.extend(text.split(b"\\n"))
        bis = i2
    neu.extend(zeilen[bis:])
    return b"\\n".join(neu)


def _pfad(wurzel, pfad):
    teile = pfad.split("/")
    if pfad.startswith("/") or "" in teile or ".." in teile or ":" in pfad:
        _abbruch("Unzulaessiger Pfad: %s" % pfad)
    return wurzel.joinpath(*teile)


def _version(ziel):
    try:
        text = (ziel / "server.py").read_text(encoding="utf-8")
    except OSError:
        return "?"
    treffer = (re.search(r'^__version__\\s*=\\s*"([^"]+)"', text, re.M)
               or re.search(r'\\bversion="([^"]+)"', text))
    return treffer.group(1) if treffer else "?"


def _planen(ziel, paket):
    """Je Datei ein Eintrag: was zu tun ist und der neue Inhalt.

    Zustand: aktuell, schon weg, anlegen, aendern, loeschen (zu tun);
    abweichend, fehlt (Konflikt; mit --trotzdem nur, wenn 'erzwingbar').
    """
    plan = []
    for aktion, pfad, vorher, nachher, ausf, art in DATEIEN:
        datei = _pfad(ziel, pfad)
        e = {"aktion": aktion, "pfad": pfad, "ausf": ausf, "neu": None, "hinweis": "",
             "erzwingbar": aktion == "loeschen" or art == "voll"}
        plan.append(e)
        if aktion != "loeschen" and art == "voll":
            e["neu"] = paket[pfad]
        if datei.is_symlink() or (datei.exists() and not datei.is_file()):
            e["zustand"], e["erzwingbar"] = "abweichend", False
            continue
        alt = datei.read_bytes() if datei.is_file() else None
        jetzt = _sha(alt) if alt is not None else None
        if aktion == "loeschen":
            e["zustand"] = ("schon weg" if jetzt is None else
                            "loeschen" if jetzt == vorher else "abweichend")
        elif jetzt == nachher:
            e["zustand"] = "aktuell"
        elif jetzt is None:
            e["zustand"] = "anlegen" if art == "voll" else "fehlt"
            e["hinweis"] = " (fehlte)" if aktion == "aendern" else ""
        elif jetzt == vorher:
            e["zustand"] = "aendern"
            if art == "delta":
                e["neu"] = _delta_anwenden(alt, paket[pfad])
            if _sha(e["neu"]) != nachher:
                _abbruch("Neuer Inhalt von %s stimmt nicht (Pruefsumme)." % pfad)
        else:
            e["zustand"] = "abweichend"
    return plan


def _leere_ordner_weg(ziel, datei):
    ordner = datei.parent
    while ordner != ziel and ziel in ordner.parents:
        try:
            ordner.rmdir()
        except OSError:
            return
        ordner = ordner.parent


def _schreiben(datei, daten, ausf):
    datei.parent.mkdir(parents=True, exist_ok=True)
    modus = (datei.stat().st_mode & 0o777) if datei.is_file() else 0o644
    if ausf:
        modus |= 0o755
    neu = datei.with_name(datei.name + ".update-neu")
    neu.write_bytes(daten)
    os.chmod(str(neu), modus)
    os.replace(str(neu), str(datei))


ZU_TUN = ("anlegen", "aendern", "loeschen", "abweichend")


def _einspielen(ziel, plan):
    zu_tun = [e for e in plan if e["zustand"] in ZU_TUN]
    sicherung = ziel / ".update-sicherung" / ("update_%s_%s" % (UPDATE, time.strftime("%Y%m%d-%H%M%S")))
    protokoll = {"update": UPDATE, "stand": STAND, "gesichert": [], "angelegt": []}
    for e in zu_tun:
        datei = _pfad(ziel, e["pfad"])
        if datei.is_file():
            kopie = _pfad(sicherung / "dateien", e["pfad"])
            kopie.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(datei), str(kopie))
            protokoll["gesichert"].append(e["pfad"])
        else:
            protokoll["angelegt"].append(e["pfad"])
    sicherung.mkdir(parents=True, exist_ok=True)
    (sicherung / "zurueck.json").write_text(json.dumps(protokoll, indent=1), encoding="utf-8")

    for e in zu_tun:
        datei = _pfad(ziel, e["pfad"])
        if e["aktion"] == "loeschen":
            if datei.is_file():
                datei.unlink()
                _leere_ordner_weg(ziel, datei)
        else:
            _schreiben(datei, e["neu"], e["ausf"])
    for e in plan:
        datei = _pfad(ziel, e["pfad"])
        if e["ausf"] and datei.is_file() and not os.access(str(datei), os.X_OK):
            os.chmod(str(datei), (datei.stat().st_mode & 0o777) | 0o755)

    for aktion, pfad, _vorher, nachher, _ausf, _art in DATEIEN:
        datei = _pfad(ziel, pfad)
        stimmt = (not datei.exists() if aktion == "loeschen" else
                  datei.is_file() and _sha(datei.read_bytes()) == nachher)
        if not stimmt:
            _abbruch("Nach dem Einspielen stimmt %s nicht. Zuruecknehmen mit --zurueck %s"
                     % (pfad, sicherung))
    return sicherung


def _zurueck(ziel, ordner):
    ordner = Path(ordner)
    if not ordner.is_absolute() and not ordner.is_dir():
        ordner = ziel / ordner
    try:
        protokoll = json.loads((ordner / "zurueck.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _abbruch("Keine Sicherung eines Updates in %s (zurueck.json fehlt)." % ordner)
    for pfad in protokoll["angelegt"]:
        datei = _pfad(ziel, pfad)
        if datei.is_file():
            datei.unlink()
            _leere_ordner_weg(ziel, datei)
            print("  entfernt        %s" % pfad)
    for pfad in protokoll["gesichert"]:
        datei = _pfad(ziel, pfad)
        datei.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(_pfad(ordner / "dateien", pfad)), str(datei))
        print("  zurueckgeholt   %s" % pfad)
    print("Update %s zurueckgenommen. Version jetzt: %s" % (protokoll["update"], _version(ziel)))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Update %s fuer Marksman (Version %s -> %s)."
                    % (UPDATE, BASIS_VERSION, STAND_VERSION))
    parser.add_argument("--ziel", default=".", help="Ordner von Marksman (Standard: aktueller)")
    parser.add_argument("--pruefen", action="store_true", help="nur pruefen, nichts aendern")
    parser.add_argument("--trotzdem", action="store_true",
                        help="auch abweichende Dateien ueberschreiben (mit Sicherung)")
    parser.add_argument("--zurueck", metavar="ORDNER", help="Update aus der Sicherung zuruecknehmen")
    parser.add_argument("--selbsttest", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    ziel = Path(args.ziel).resolve()
    if not args.selbsttest and not ((ziel / "server.py").is_file() and (ziel / "static").is_dir()):
        _abbruch("%s ist nicht der Ordner von Marksman (server.py oder static/ fehlt). "
                 "Im Ordner von Marksman ausfuehren oder --ziel angeben." % ziel)
    if args.zurueck:
        return _zurueck(ziel, args.zurueck)
    paket = _paket()
    if args.selbsttest:
        print("Update %s: Inhalt vollstaendig (%d Dateien)." % (UPDATE, len(DATEIEN)))
        return 0

    print("Update %s: Version %s -> %s (Commit %s -> %s)"
          % (UPDATE, BASIS_VERSION, STAND_VERSION, BASIS, STAND))
    print("Ordner: %s (Version jetzt %s)" % (ziel, _version(ziel)))
    plan = _planen(ziel, paket)
    for e in plan:
        print("  %-15s %s%s" % (e["zustand"], e["pfad"], e["hinweis"]))

    konflikte = [e for e in plan if e["zustand"] in ("abweichend", "fehlt")]
    if konflikte and (not args.trotzdem or not all(e["erzwingbar"] for e in konflikte)):
        print("")
        print("Nichts geaendert: %d Datei(en) weichen vom erwarteten Stand ab (oben"
              " 'abweichend' oder 'fehlt')." % len(konflikte))
        print("Erwartet ist der Stand von Commit %s (Version %s). Fehlt ein frueheres"
              % (BASIS, BASIS_VERSION))
        print("Update, zuerst dieses einspielen.")
        if all(e["erzwingbar"] for e in konflikte):
            print("Sind die Dateien lokal geaendert und darf das weg: mit --trotzdem")
            print("nochmals (die alte Fassung kommt in die Sicherung).")
        else:
            print("Einige davon bringt dieses Update nur als Aenderung mit, nicht ganz:")
            for e in konflikte:
                if not e["erzwingbar"]:
                    print("  %s" % e["pfad"])
            print("Fuer einen anderen Ausgangsstand ein Update mit ganzem Inhalt erzeugen")
            print("lassen (tools/update_skript.py --voll --von <Commit des Stands hier>).")
        return 2
    if all(e["zustand"] in ("aktuell", "schon weg") for e in plan):
        print("Schon auf dem Stand, nichts zu tun.")
        return 0
    if args.pruefen:
        print("Nur geprueft, nichts geaendert. Einspielen: ohne --pruefen.")
        return 0

    sicherung = _einspielen(ziel, plan)
    print("")
    print("Fertig. Version jetzt: %s" % _version(ziel))
    print("Sicherung: %s" % sicherung)
    print("Zuruecknehmen: python3 %s --zurueck %s" % (Path(sys.argv[0]).name, sicherung))
    print("Laeuft der Dienst, ihn neu starten: systemctl --user restart marksman")
    print("(oder ./dienst-stoppen.sh, dann ./dienst-einrichten.sh). Laeuft ./start-web.sh,")
    print("es mit Strg+C beenden und neu starten.")
    return 0


PAKET = """
@@PAKET@@
"""

if __name__ == "__main__":
    sys.exit(main())
'''


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--von", help="Basis (Standard: Abzweig von origin/main)")
    parser.add_argument("--bis", default="HEAD", help="Stand (Standard: HEAD)")
    parser.add_argument("--nummer", type=int, help="Nummer des Skripts (Standard: automatisch)")
    parser.add_argument("--ausgabe", type=Path, help="Datei (Standard: updates/update_NNNN.py)")
    parser.add_argument("--voll", action="store_true",
                        help="jede Datei ganz mitgeben, keine Änderungen (grösser; für einen "
                             "abweichenden Ausgangsstand)")
    parser.add_argument("--pruefen", action="store_true",
                        help="nur prüfen, ob das Update-Skript des Zweigs zu seinen Änderungen "
                             "passt (CI)")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)
    try:
        if args.pruefen:
            fehler = pruefen(args.repo, args.von, args.bis)
            for zeile in fehler:
                print(f"FEHLER: {zeile}", file=sys.stderr)
            if not fehler:
                print("Update-Skript passt zu den Änderungen des Zweigs.")
            return 1 if fehler else 0
        if args.bis == "HEAD":
            offen = _text(args.repo, "status", "--porcelain", "--untracked-files=no", "--",
                          ".", f":(exclude){ORDNER}")
            if offen:
                raise Fehler("Nicht committete Änderungen; erst committen, dann das "
                             f"Update-Skript erzeugen:\n{offen}")
        ziel, k = erzeugen(args.repo, args.von, args.bis, args.nummer, args.ausgabe, args.voll)
    except Fehler as fehler:
        print(f"FEHLER: {fehler}", file=sys.stderr)
        return 1
    print(f"{ziel}: Update {k['nummer']:04d}, Version {k['version_von']} -> {k['version_bis']}, "
          f"Commit {k['von']} -> {k['bis']}")
    print(f"  {k['neu']} neu, {k['aendern']} geändert ({k['delta']} als Änderung), "
          f"{k['loeschen']} gelöscht; {k['groesse'] / 1024:.0f} KB")
    if k["groesse"] > WARNGROESSE:
        print(f"  WARNUNG: über {WARNGROESSE // 1_000_000} MB; ob die Zwischenablage das "
              "ganz überträgt, vorher ausprobieren.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
