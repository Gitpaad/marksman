"""start-web.sh, dienst-einrichten.sh, dienst-stoppen.sh."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START = ROOT / "start-web.sh"
EINRICHTEN = ROOT / "dienst-einrichten.sh"
STOPPEN = ROOT / "dienst-stoppen.sh"
SKRIPTE = (START, EINRICHTEN, STOPPEN)
BASH = shutil.which("bash")


def _freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestSkripte(unittest.TestCase):
    def test_vorhanden_und_ausfuehrbar(self):
        for skript in SKRIPTE:
            with self.subTest(skript=skript.name):
                self.assertTrue(skript.is_file())
                self.assertTrue(os.access(skript, os.X_OK))

    @unittest.skipUnless(BASH, "bash fehlt")
    def test_syntax(self):
        for skript in SKRIPTE:
            with self.subTest(skript=skript.name):
                lauf = subprocess.run([BASH, "-n", str(skript)], capture_output=True, text=True)
                self.assertEqual(lauf.returncode, 0, lauf.stderr)

    def test_token_nur_ueber_geschuetzte_umgebungsdatei(self):
        # Argumente zeigt 'ps' allen; das Token kommt über die Umgebung, und
        # zwar aus einer Datei nur für den Benutzer.
        text = EINRICHTEN.read_text(encoding="utf-8")
        self.assertIn("EnvironmentFile=", text)
        self.assertIn("MARKSMAN_TOKEN=", text)
        self.assertIn('chmod 600 "$ENV_DATEI"', text)
        self.assertIn("read -rsp", text)
        befehl = text.split("BEFEHL=(", 1)[1].split("EXEC=", 1)[0]
        self.assertNotIn("TOKEN", befehl)
        start = START.read_text(encoding="utf-8")
        self.assertIn('MARKSMAN_TOKEN="${TOKEN}"', start)
        self.assertNotIn("--token", start)

    def test_startmeldung_nicht_ins_journal(self):
        # Die Startmeldung des Servers nennt das Token.
        self.assertIn("StandardOutput=null", EINRICHTEN.read_text(encoding="utf-8"))

    @unittest.skipUnless(BASH, "bash fehlt")
    def test_hilfe(self):
        for skript in (EINRICHTEN, STOPPEN):
            with self.subTest(skript=skript.name):
                lauf = subprocess.run([BASH, str(skript), "--hilfe"], capture_output=True, text=True)
                self.assertEqual(lauf.returncode, 0, lauf.stderr)
                self.assertIn("Aufruf", lauf.stdout)

    @unittest.skipUnless(BASH, "bash fehlt")
    def test_falsche_angaben_werden_abgewiesen(self):
        faelle = [
            (["--token", "geheim-geheim-geheim"], "Argumente zeigt 'ps'"),
            (["--token=geheim-geheim-geheim"], "Argumente zeigt 'ps'"),
            (["--unbekannt"], "unbekannte Option"),
            (["--port"], "braucht einen Wert"),
            (["--", "--no-token"], "nicht erlaubt"),
            (["--", "--db", "x.db"], "eigene Option"),
        ]
        for argumente, meldung in faelle:
            with self.subTest(argumente=argumente):
                lauf = subprocess.run([BASH, str(EINRICHTEN), *argumente], capture_output=True,
                                      text=True, stdin=subprocess.DEVNULL)
                self.assertNotEqual(lauf.returncode, 0)
                self.assertIn(meldung, lauf.stderr)


@unittest.skipUnless(BASH, "bash fehlt")
class TestStartWeb(unittest.TestCase):
    def test_startet_und_haelt_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = _freier_port()
            db = os.path.join(tmp, "daten", "marksman.db")
            umgebung = dict(os.environ, MARKSMAN_IN_TERM="1", MARKSMAN_PORT=str(port),
                            MARKSMAN_DB=db, XDG_CONFIG_HOME=os.path.join(tmp, "konfig"),
                            PATH=os.environ.get("PATH", ""))
            umgebung.pop("DISPLAY", None)
            prozess = subprocess.Popen([BASH, str(START)], env=umgebung, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            try:
                oeffner = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                basis = f"http://127.0.0.1:{port}"
                ende = time.time() + 15
                while True:
                    try:
                        with oeffner.open(basis + "/api/health", timeout=1) as r:
                            self.assertEqual(json.load(r)["app"], "marksman")
                        break
                    except OSError:
                        if time.time() > ende or prozess.poll() is not None:
                            self.fail("start-web.sh startet nicht")
                        time.sleep(0.2)
                datei = Path(tmp, "daten", "marksman.token")
                self.assertEqual(datei.stat().st_mode & 0o777, 0o600)
                token = datei.read_text(encoding="utf-8").strip()
                anfrage = urllib.request.Request(basis + "/api/tags",
                                                 headers={"X-Marksman-Token": token})
                with oeffner.open(anfrage, timeout=2) as r:
                    self.assertEqual(r.status, 200)
                # Zweiter Aufruf: erkennt den laufenden Server, startet keinen zweiten.
                zweiter = subprocess.run([BASH, str(START)], env=umgebung, stdin=subprocess.DEVNULL,
                                         capture_output=True, text=True, timeout=20)
                self.assertEqual(zweiter.returncode, 0, zweiter.stderr)
                self.assertIn("läuft Marksman bereits", zweiter.stdout)
            finally:
                os.killpg(prozess.pid, signal.SIGTERM)
                ausgabe = prozess.communicate(timeout=10)[0].decode("utf-8", "replace")
            self.assertIn(token, ausgabe)
            self.assertIn("Adresse", ausgabe)


# Ersatz für systemd: startet server.py mit der Umgebungsdatei wie der Dienst.
SYSTEMCTL = r"""#!/usr/bin/env bash
[[ "$1" == "--user" ]] && shift
pid_datei="$STUB_DIR/pid"
laeuft() { [[ -f "$pid_datei" ]] && kill -0 "$(cat "$pid_datei")" 2>/dev/null; }
stoppen() { if laeuft; then kill "$(cat "$pid_datei")"; sleep 0.3; fi; rm -f "$pid_datei"; }
echo "$*" >> "$STUB_DIR/aufrufe"
case "$1" in
    show-environment|daemon-reload|enable|reset-failed|status) exit 0 ;;
    restart)
        stoppen
        unit="${XDG_CONFIG_HOME}/systemd/user/marksman.service"
        set -a; . "${XDG_CONFIG_HOME}/marksman/dienst.env"; set +a
        cd "$(sed -n 's/^WorkingDirectory=//p' "$unit")"
        nohup python3 server.py >/dev/null 2>"$STUB_DIR/stderr" &
        echo $! > "$pid_datei" ;;
    disable) stoppen ;;
    is-active) laeuft ;;
    *) exit 1 ;;
esac
"""
LOGINCTL = "#!/usr/bin/env bash\necho yes\n"


@unittest.skipUnless(BASH, "bash fehlt")
@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                 "dienst-einrichten.sh lehnt root ab")
class TestDienstAblauf(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        stub = self.tmp / "bin"
        stub.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("loginctl", LOGINCTL)):
            (stub / name).write_text(text, encoding="utf-8")
            (stub / name).chmod(0o755)
        self.port = _freier_port()
        self.konfig = self.tmp / "konfig"
        self.umgebung = dict(os.environ, PATH=f"{stub}:{os.environ.get('PATH', '')}",
                             XDG_CONFIG_HOME=str(self.konfig), STUB_DIR=str(self.tmp),
                             USER=os.environ.get("USER", "test"))
        self.umgebung.pop("MARKSMAN_TOKEN", None)
        self.addCleanup(self._aufraeumen)

    def _aufraeumen(self):
        subprocess.run([BASH, str(STOPPEN)], env=self.umgebung, capture_output=True)
        self._tmp.cleanup()

    def _lauf(self, skript, *args, **env):
        return subprocess.run([BASH, str(skript), *args], env=dict(self.umgebung, **env),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def _get(self, pfad, token=None):
        oeffner = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        anfrage = urllib.request.Request(f"http://127.0.0.1:{self.port}{pfad}",
                                         headers={"X-Marksman-Token": token} if token else {})
        with oeffner.open(anfrage, timeout=2) as r:
            return r.status

    def test_einrichten_wiederholen_stoppen(self):
        token = "ein-langes-test-token-123456"
        db = self.tmp / "daten" / "marksman.db"
        lauf = self._lauf(EINRICHTEN, "--port", str(self.port), "--datenbank", str(db),
                          MARKSMAN_TOKEN=token)
        self.assertEqual(lauf.returncode, 0, lauf.stdout + lauf.stderr)
        self.assertIn("läuft", lauf.stdout)
        self.assertNotIn(token, lauf.stdout)
        env_datei = self.konfig / "marksman" / "dienst.env"
        unit = (self.konfig / "systemd" / "user" / "marksman.service").read_text(encoding="utf-8")
        self.assertEqual(env_datei.stat().st_mode & 0o777, 0o600)
        self.assertIn(f"MARKSMAN_TOKEN={token}", env_datei.read_text(encoding="utf-8"))
        self.assertNotIn(token, unit)
        self.assertIn("StandardOutput=null", unit)
        self.assertEqual(self._get("/api/tags", token), 200)
        with self.assertRaises(urllib.error.HTTPError):
            self._get("/api/tags")
        self.assertTrue(db.is_file())

        # Zweiter Aufruf ohne Angaben: Token, Port und Datenbank bleiben.
        lauf = self._lauf(EINRICHTEN)
        self.assertEqual(lauf.returncode, 0, lauf.stdout + lauf.stderr)
        self.assertIn(str(self.port), lauf.stdout)
        self.assertEqual(self._get("/api/tags", token), 200)

        lauf = self._lauf(STOPPEN)
        self.assertEqual(lauf.returncode, 0, lauf.stderr)
        self.assertIn("beendet", lauf.stdout)
        with self.assertRaises(OSError):
            self._get("/api/health")
        self.assertTrue(env_datei.exists())
        lauf = self._lauf(STOPPEN, "--entfernen")
        self.assertEqual(lauf.returncode, 0, lauf.stderr)
        self.assertFalse(env_datei.exists())
        self.assertTrue(db.is_file())   # Lesezeichen bleiben

    def test_neues_token_wird_erzeugt_und_angezeigt(self):
        lauf = self._lauf(EINRICHTEN, "--port", str(self.port),
                          "--datenbank", str(self.tmp / "m.db"))
        self.assertEqual(lauf.returncode, 0, lauf.stdout + lauf.stderr)
        self.assertIn("Neues Zugangstoken", lauf.stdout)
        text = (self.konfig / "marksman" / "dienst.env").read_text(encoding="utf-8")
        token = text.split("MARKSMAN_TOKEN=", 1)[1].split("\n", 1)[0]
        self.assertGreaterEqual(len(token), 32)
        self.assertIn(token, lauf.stdout)


if __name__ == "__main__":
    unittest.main()
