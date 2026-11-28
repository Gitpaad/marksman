"""Update-Skript zum Kopieren (tools/update_skript.py) und die Skripte in updates/."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPDATES = ROOT / "updates"


def _werkzeug():
    spec = importlib.util.spec_from_file_location("update_skript", ROOT / "tools" / "update_skript.py")
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


WERKZEUG = _werkzeug()
GIT = shutil.which("git")


def _git(repo: Path, *args: str) -> str:
    umgebung = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
                    GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, env=umgebung,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()


def _stand(ordner: Path) -> dict[str, bytes]:
    return {p.relative_to(ordner).as_posix(): p.read_bytes() for p in ordner.rglob("*")
            if p.is_file() and ".git" not in p.parts and ".update-sicherung" not in p.parts}


class TestDelta(unittest.TestCase):
    """Die Änderung im Werkzeug und ihr Anwenden im Skript passen zusammen."""

    @classmethod
    def setUpClass(cls):
        namen: dict = {}
        code = WERKZEUG.VORLAGE
        anfang = code.index("def _delta_anwenden")
        ende = code.index("\ndef ", anfang + 1)
        exec(code[anfang:ende], namen)
        cls.anwenden = staticmethod(namen["_delta_anwenden"])

    def test_hin_und_zurueck(self):
        faelle = [
            (b"", b""), (b"", b"a\n"), (b"a\n", b""), (b"a", b"a\n"), (b"a\n", b"a"),
            (b"a\nb\nc\n", b"a\nx\nc\n"), (b"a\nb\nc\n", b"a\nc\n"), (b"a\nb\n", b"z\na\nb\ny\n"),
            (b"a\r\nb\r\n", b"a\r\nc\r\n"), (b"\n\n\n", b"\n"), (b"x\n\ny", b"x\n\n\ny\n"),
            ("Grüsse\nä\n".encode(), "Grüsse\nö\n".encode()), (bytes(range(256)), bytes(range(255, -1, -1))),
        ]
        for alt, neu in faelle:
            with self.subTest(alt=alt, neu=neu):
                self.assertEqual(self.anwenden(alt, WERKZEUG.delta(alt, neu)), neu)


@unittest.skipUnless(GIT, "git fehlt")
class TestUpdateSkript(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        (self.repo / "static").mkdir(parents=True)
        _git(self.repo, "init", "-q", "-b", "main")
        lang = "".join(f"Zeile {i}\n" for i in range(400))
        self.dateien_vorher = {
            "server.py": '__version__ = "1.0.0"\n',
            "static/lang.js": lang,
            "docs/weg.md": "fällt weg\n",
            "docs/kurz.txt": "a\n",
            "start.sh": "#!/bin/sh\necho alt\n",
        }
        for pfad, text in self.dateien_vorher.items():
            self._schreiben(pfad, text)
        os.chmod(self.repo / "start.sh", 0o755)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Basis")
        self.basis = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "zweig")
        self._schreiben("server.py", '__version__ = "1.0.1"\n')
        self._schreiben("static/lang.js", lang.replace("Zeile 200\n", "Zeile 200 neu\n"))
        self._schreiben("static/neu/modul.js", "x = 'ü'\n")
        self._schreiben("docs/kurz.txt", "b\n")
        self._schreiben("start.sh", "#!/bin/sh\necho neu\n")
        (self.repo / "docs" / "weg.md").unlink()
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Änderung")
        self.soll = _stand(self.repo)

        # Der Zielrechner: Stand der Basis, ohne Git.
        self.ziel = self.tmp / "ziel"
        self.ziel.mkdir()
        for pfad, text in self.dateien_vorher.items():
            ziel = self.ziel / pfad
            ziel.parent.mkdir(parents=True, exist_ok=True)
            ziel.write_text(text, encoding="utf-8")
        os.chmod(self.ziel / "start.sh", 0o644)  # Kopie ohne x-Bit, das Update setzt es

    def tearDown(self):
        self._tmp.cleanup()

    def _schreiben(self, pfad: str, text: str) -> None:
        ziel = self.repo / pfad
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_text(text, encoding="utf-8")

    def _erzeugen(self, **kw) -> Path:
        ausgabe = self.tmp / "update.py"
        with contextlib.redirect_stdout(io.StringIO()):
            pfad, _k = WERKZEUG.erzeugen(self.repo, von=self.basis, ausgabe=ausgabe, **kw)
        return pfad

    def _lauf(self, skript: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(skript), *args], cwd=self.ziel,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_einspielen_ergibt_den_stand_und_ist_wiederholbar(self):
        skript = self._erzeugen()
        text = skript.read_bytes()
        text.decode("ascii")  # reines ASCII
        self.assertIn(b"'delta'", text)
        self.assertIn(b"'loeschen', 'docs/weg.md'", text)
        lauf = self._lauf(skript)
        self.assertEqual(lauf.returncode, 0, lauf.stdout)
        self.assertIn("Version jetzt: 1.0.1", lauf.stdout)
        self.assertEqual(_stand(self.ziel), self.soll)
        self.assertTrue(os.access(self.ziel / "start.sh", os.X_OK))
        self.assertFalse((self.ziel / "docs" / "weg.md").exists())
        nochmals = self._lauf(skript)
        self.assertEqual(nochmals.returncode, 0)
        self.assertIn("Schon auf dem Stand", nochmals.stdout)

    def test_pruefen_aendert_nichts(self):
        vorher = _stand(self.ziel)
        lauf = self._lauf(self._erzeugen(), "--pruefen")
        self.assertEqual(lauf.returncode, 0, lauf.stdout)
        self.assertIn("aendern         static/lang.js", lauf.stdout)
        self.assertEqual(_stand(self.ziel), vorher)
        self.assertFalse((self.ziel / ".update-sicherung").exists())

    def test_abweichung_bricht_ab_ohne_etwas_zu_aendern(self):
        (self.ziel / "static" / "lang.js").write_text("lokal geändert\n", encoding="utf-8")
        vorher = _stand(self.ziel)
        skript = self._erzeugen()
        lauf = self._lauf(skript)
        self.assertEqual(lauf.returncode, 2, lauf.stdout)
        self.assertIn("abweichend      static/lang.js", lauf.stdout)
        self.assertEqual(_stand(self.ziel), vorher)
        # Als Änderung mitgegeben: auch --trotzdem überschreibt nicht.
        lauf = self._lauf(skript, "--trotzdem")
        self.assertEqual(lauf.returncode, 2, lauf.stdout)
        self.assertIn("--voll", lauf.stdout)
        self.assertEqual(_stand(self.ziel), vorher)

    def test_trotzdem_mit_ganzem_inhalt_sichert_und_nimmt_zurueck(self):
        (self.ziel / "static" / "lang.js").write_text("lokal geändert\n", encoding="utf-8")
        vorher = _stand(self.ziel)
        skript = self._erzeugen(voll=True)
        self.assertEqual(self._lauf(skript).returncode, 2)
        lauf = self._lauf(skript, "--trotzdem")
        self.assertEqual(lauf.returncode, 0, lauf.stdout)
        self.assertEqual(_stand(self.ziel), self.soll)
        sicherungen = list((self.ziel / ".update-sicherung").iterdir())
        self.assertEqual(len(sicherungen), 1)
        self.assertEqual((sicherungen[0] / "dateien" / "static" / "lang.js").read_text(encoding="utf-8"),
                         "lokal geändert\n")
        lauf = self._lauf(skript, "--zurueck", str(sicherungen[0].relative_to(self.ziel)))
        self.assertEqual(lauf.returncode, 0, lauf.stdout)
        self.assertEqual(_stand(self.ziel), vorher)
        self.assertFalse((self.ziel / "static" / "neu").exists())

    def test_fehlende_datei(self):
        (self.ziel / "docs" / "kurz.txt").unlink()   # klein: ganz mitgegeben
        (self.ziel / "static" / "lang.js").unlink()  # gross: nur die Änderung
        lauf = self._lauf(self._erzeugen())
        self.assertEqual(lauf.returncode, 2, lauf.stdout)
        self.assertIn("anlegen         docs/kurz.txt (fehlte)", lauf.stdout)
        self.assertIn("fehlt           static/lang.js", lauf.stdout)
        lauf = self._lauf(self._erzeugen(voll=True))
        self.assertEqual(lauf.returncode, 0, lauf.stdout)
        self.assertEqual(_stand(self.ziel), self.soll)

    def test_beschaedigter_text_wird_erkannt(self):
        skript = self._erzeugen()
        text = skript.read_text(encoding="ascii")
        ende = text.rindex('"""')
        skript.write_text(text[:ende - 10] + "A" + text[ende - 9:], encoding="ascii")
        vorher = _stand(self.ziel)
        lauf = self._lauf(skript)
        self.assertEqual(lauf.returncode, 1)
        self.assertIn("beschaedigt", lauf.stdout)
        self.assertEqual(_stand(self.ziel), vorher)

    def test_eingefuegt_mit_einrueckung_und_crlf(self):
        """Ein Editor rückt die Zeilen des Inhalts ein, Windows setzt CRLF: geht trotzdem."""
        skript = self._erzeugen()
        text = skript.read_text(encoding="ascii")
        anfang = text.index('PAKET = """') + len('PAKET = """')
        ende = text.rindex('"""')
        inhalt = "\n".join("    " + z for z in text[anfang:ende].split("\n"))
        skript.write_bytes((text[:anfang] + inhalt + text[ende:]).replace("\n", "\r\n").encode())
        lauf = self._lauf(skript)
        self.assertEqual(lauf.returncode, 0, lauf.stdout)
        self.assertEqual(_stand(self.ziel), self.soll)

    def test_nicht_im_ordner_von_marksman(self):
        skript = self._erzeugen()
        lauf = subprocess.run([sys.executable, str(skript)], cwd=self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(lauf.returncode, 1)
        self.assertIn("nicht der Ordner von Marksman", lauf.stdout)

    def test_nummer(self):
        self.assertEqual(WERKZEUG._nummer(self.repo, self.basis), 1)
        (self.repo / "updates").mkdir()
        (self.repo / "updates" / "update_0007.py").write_text("", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Update 7")
        # Das Skript dieses Zweigs behält seine Nummer ...
        self.assertEqual(WERKZEUG._nummer(self.repo, self.basis), 7)
        # ... ein neuer Zweig nimmt die nächste.
        self.assertEqual(WERKZEUG._nummer(self.repo, "HEAD"), 8)
        # updates/ selbst gehört nicht zum Inhalt.
        with contextlib.redirect_stdout(io.StringIO()):
            _pfad, k = WERKZEUG.erzeugen(self.repo, von=self.basis, ausgabe=self.tmp / "u.py")
        self.assertEqual((k["neu"], k["aendern"], k["loeschen"]), (1, 4, 1))

    def test_pruefen_fuer_die_ci(self):
        fehler = WERKZEUG.pruefen(self.repo, von=self.basis)
        self.assertEqual(len(fehler), 1)
        self.assertIn("Kein Update-Skript", fehler[0])
        with contextlib.redirect_stdout(io.StringIO()):
            pfad, _k = WERKZEUG.erzeugen(self.repo, von=self.basis)
        self.assertEqual(pfad, self.repo / "updates" / "update_0001.py")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Update-Skript")
        self.assertEqual(WERKZEUG.pruefen(self.repo, von=self.basis), [])
        # Ein weiterer Commit ohne neues Skript fällt auf ...
        self._schreiben("docs/kurz.txt", "c\n")
        _git(self.repo, "commit", "-q", "-am", "Nachtrag")
        fehler = WERKZEUG.pruefen(self.repo, von=self.basis)
        self.assertTrue(any("docs/kurz.txt" in f for f in fehler), fehler)
        # ... neu erzeugt behält das Skript seine Nummer und passt wieder.
        with contextlib.redirect_stdout(io.StringIO()):
            pfad, _k = WERKZEUG.erzeugen(self.repo, von=self.basis)
        self.assertEqual(pfad.name, "update_0001.py")
        _git(self.repo, "commit", "-q", "-am", "Update-Skript neu")
        self.assertEqual(WERKZEUG.pruefen(self.repo, von=self.basis), [])


class TestSkripteImRepository(unittest.TestCase):
    def test_jedes_update_ist_vollstaendig_und_ascii(self):
        for skript in sorted(UPDATES.glob("update_*.py")):
            with self.subTest(skript=skript.name):
                skript.read_bytes().decode("ascii")
                lauf = subprocess.run([sys.executable, str(skript), "--selbsttest"],
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.assertEqual(lauf.returncode, 0, lauf.stdout)

    def test_nummern_lueckenlos(self):
        nummern = sorted(int(p.stem.split("_")[1]) for p in UPDATES.glob("update_*.py"))
        self.assertEqual(nummern, list(range(1, len(nummern) + 1)))


if __name__ == "__main__":
    unittest.main()
