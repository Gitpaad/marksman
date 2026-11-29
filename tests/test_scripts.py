"""start-web.sh, service-install.sh, service-stop.sh."""

from __future__ import annotations

import json
import os
import pty
import select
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
INSTALL = ROOT / "service-install.sh"
STOP = ROOT / "service-stop.sh"
SCRIPTS = (START, INSTALL, STOP)
BASH = shutil.which("bash")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestScripts(unittest.TestCase):
    def test_present_and_executable(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                self.assertTrue(script.is_file())
                self.assertTrue(os.access(script, os.X_OK))

    @unittest.skipUnless(BASH, "bash is missing")
    def test_syntax(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                run = subprocess.run([BASH, "-n", str(script)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)

    def test_token_only_via_protected_environment_file(self):
        # 'ps' shows arguments to everyone; the token comes via the environment,
        # from a file readable only by the user.
        text = INSTALL.read_text(encoding="utf-8")
        self.assertIn("EnvironmentFile=", text)
        self.assertIn("MARKSMAN_TOKEN=", text)
        self.assertIn('chmod 600 "$ENV_FILE"', text)
        self.assertIn("read -rsp", text)
        command = text.split("COMMAND=(", 1)[1].split("EXEC=", 1)[0]
        self.assertNotIn("TOKEN", command)
        start = START.read_text(encoding="utf-8")
        self.assertIn('MARKSMAN_TOKEN="${TOKEN}"', start)
        self.assertNotIn("--token", start)

    def test_start_message_not_in_journal(self):
        # The server's start message contains the token.
        self.assertIn("StandardOutput=null", INSTALL.read_text(encoding="utf-8"))

    @unittest.skipUnless(BASH, "bash is missing")
    def test_help(self):
        for script in (INSTALL, STOP):
            with self.subTest(script=script.name):
                run = subprocess.run([BASH, str(script), "--help"], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn("Usage", run.stdout)

    @unittest.skipUnless(BASH, "bash is missing")
    def test_wrong_options_are_rejected(self):
        cases = [
            (["--token", "secret-secret-secret"], "'ps' shows arguments"),
            (["--token=secret-secret-secret"], "'ps' shows arguments"),
            (["--unknown"], "unknown option"),
            (["--admin-password", "secret-secret-secret"], "'ps' shows arguments"),
            (["--port"], "needs a value"),
            (["--", "--no-token"], "its own option"),
            (["--", "--db", "x.db"], "its own option"),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                run = subprocess.run([BASH, str(INSTALL), *args], capture_output=True,
                                     text=True, stdin=subprocess.DEVNULL)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(message, run.stderr)


@unittest.skipUnless(BASH, "bash is missing")
class TestStartWeb(unittest.TestCase):
    def test_starts_and_keeps_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = _free_port()
            db = os.path.join(tmp, "data", "marksman.db")
            env = dict(os.environ, MARKSMAN_IN_TERM="1", MARKSMAN_PORT=str(port),
                       MARKSMAN_DB=db, XDG_CONFIG_HOME=os.path.join(tmp, "config"),
                       PATH=os.environ.get("PATH", ""))
            env.pop("DISPLAY", None)
            process = subprocess.Popen([BASH, str(START)], env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                base = f"http://127.0.0.1:{port}"
                deadline = time.time() + 15
                while True:
                    try:
                        with opener.open(base + "/api/health", timeout=1) as r:
                            self.assertEqual(json.load(r)["app"], "marksman")
                        break
                    except OSError:
                        if time.time() > deadline or process.poll() is not None:
                            self.fail("start-web.sh does not start")
                        time.sleep(0.2)
                file = Path(tmp, "data", "marksman.token")
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
                token = file.read_text(encoding="utf-8").strip()
                request = urllib.request.Request(base + "/api/tags",
                                                 headers={"X-Marksman-Token": token})
                with opener.open(request, timeout=2) as r:
                    self.assertEqual(r.status, 200)
                # Second call: detects the running server, does not start another one.
                second = subprocess.run([BASH, str(START)], env=env, stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True, timeout=20)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertIn("already running", second.stdout)
            finally:
                os.killpg(process.pid, signal.SIGTERM)
                output = process.communicate(timeout=10)[0].decode("utf-8", "replace")
            self.assertIn(token, output)
            self.assertIn("Address", output)


# Stand-in for systemd: starts server.py with the environment file like the service.
SYSTEMCTL = r"""#!/usr/bin/env bash
[[ "$1" == "--user" ]] && shift
pid_file="$STUB_DIR/pid"
running() { [[ -f "$pid_file" ]] && kill -0 "$(cat "$pid_file")" 2>/dev/null; }
stop() { if running; then kill "$(cat "$pid_file")"; sleep 0.3; fi; rm -f "$pid_file"; }
echo "$*" >> "$STUB_DIR/calls"
case "$1" in
    show-environment|daemon-reload|enable|reset-failed|status) exit 0 ;;
    restart)
        stop
        unit="${XDG_CONFIG_HOME}/systemd/user/marksman.service"
        set -a; . "${XDG_CONFIG_HOME}/marksman/service.env"; set +a
        cd "$(sed -n 's/^WorkingDirectory=//p' "$unit")"
        nohup python3 server.py >/dev/null 2>"$STUB_DIR/stderr" &
        echo $! > "$pid_file" ;;
    disable) stop ;;
    is-active) running ;;
    *) exit 1 ;;
esac
"""
LOGINCTL = "#!/usr/bin/env bash\necho yes\n"


@unittest.skipUnless(BASH, "bash is missing")
@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                 "service-install.sh refuses root")
class TestServiceFlow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        stub = self.tmp / "bin"
        stub.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("loginctl", LOGINCTL)):
            (stub / name).write_text(text, encoding="utf-8")
            (stub / name).chmod(0o755)
        self.port = _free_port()
        self.config = self.tmp / "config"
        self.env = dict(os.environ, PATH=f"{stub}:{os.environ.get('PATH', '')}",
                        XDG_CONFIG_HOME=str(self.config), STUB_DIR=str(self.tmp),
                        MARKSMAN_NO_FETCH="1",          # no icon fetching from example.com
                        USER=os.environ.get("USER", "test"))
        self.env.pop("MARKSMAN_TOKEN", None)
        self.addCleanup(self._clean_up)
        self.admin_password = "admin password for tests"
        self.admin_file = self.tmp / "admin.txt"
        self.admin_file.write_text(self.admin_password + "\n", encoding="utf-8")
        self.admin = ("--admin-password-file", str(self.admin_file))

    def _clean_up(self):
        subprocess.run([BASH, str(STOP)], env=self.env, capture_output=True)
        self._tmp.cleanup()

    def _run(self, script, *args, **env):
        return subprocess.run([BASH, str(script), *args], env=dict(self.env, **env),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def _get(self, path, token=None):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                         headers={"X-Marksman-Token": token} if token else {})
        with opener.open(request, timeout=2) as r:
            return r.status

    def _post(self, path, body, token=None, admin=None):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Marksman-Token"] = token
        if admin:
            headers["X-Marksman-Admin"] = admin
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST",
                                         data=json.dumps(body).encode(), headers=headers)
        try:
            with opener.open(request, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_install_repeat_stop(self):
        token = "a-long-test-token-123456"
        db = self.tmp / "data" / "marksman.db"
        run = self._run(INSTALL, "--port", str(self.port), "--db", str(db), *self.admin,
                        MARKSMAN_TOKEN=token)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("is running", run.stdout)
        self.assertIn("Admin mode   : on", run.stdout)
        self.assertNotIn(token, run.stdout)
        env_file = self.config / "marksman" / "service.env"
        unit = (self.config / "systemd" / "user" / "marksman.service").read_text(encoding="utf-8")
        self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
        env_text = env_file.read_text(encoding="utf-8")
        self.assertIn(f"MARKSMAN_TOKEN={token}", env_text)
        self.assertIn("MARKSMAN_ADMIN_HASH=pbkdf2_sha256:", env_text)
        self.assertNotIn(self.admin_password, env_text + unit + run.stdout)
        self.assertNotIn(token, unit)
        self.assertIn("StandardOutput=null", unit)
        self.assertEqual(self._get("/api/tags", token), 200)
        with self.assertRaises(urllib.error.HTTPError):
            self._get("/api/tags")
        self.assertTrue(db.is_file())

        # Visitors add user links; admin links need the admin password.
        status, _ = self._post("/api/bookmarks", {"url": "https://example.com/u"}, token)
        self.assertEqual(status, 201)
        status, _ = self._post("/api/bookmarks", {"url": "https://example.com", "pinned": True}, token)
        self.assertEqual(status, 403)
        status, body = self._post("/api/admin/login", {"password": self.admin_password}, token)
        self.assertEqual(status, 200, body)
        status, _ = self._post("/api/bookmarks", {"url": "https://example.com", "pinned": True}, token,
                               body["session"])
        self.assertEqual(status, 201)

        # Second call without options: token, admin password, port and database are kept.
        run = self._run(INSTALL)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn(str(self.port), run.stdout)
        self.assertEqual(self._get("/api/tags", token), 200)
        self.assertEqual(env_text.split("MARKSMAN_ADMIN_HASH=")[1].split("\n")[0],
                         env_file.read_text(encoding="utf-8").split("MARKSMAN_ADMIN_HASH=")[1]
                         .split("\n")[0])
        status, body = self._post("/api/admin/login", {"password": self.admin_password}, token)
        self.assertEqual(status, 200, body)

        run = self._run(STOP)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("stopped", run.stdout)
        with self.assertRaises(OSError):
            self._get("/api/health")
        self.assertTrue(env_file.exists())
        run = self._run(STOP, "--remove")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertFalse(env_file.exists())
        self.assertTrue(db.is_file())   # bookmarks are kept

    def test_without_token_and_back(self):
        token = "a-long-test-token-123456"
        env_file = self.config / "marksman" / "service.env"
        run = self._run(INSTALL, "--port", str(self.port), "--db", str(self.tmp / "m.db"),
                        *self.admin, MARKSMAN_TOKEN=token)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        # Switched off: open without token; the previous token stays in the file.
        run = self._run(INSTALL, "--no-token")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Access token : OFF", run.stdout)
        text = env_file.read_text(encoding="utf-8")
        self.assertIn("MARKSMAN_NO_TOKEN=1", text)
        self.assertIn(f"MARKSMAN_TOKEN={token}", text)
        self.assertEqual(self._get("/api/tags"), 200)
        # Without option and without terminal the previous choice applies.
        run = self._run(INSTALL)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self._get("/api/tags"), 200)
        # Switched on again: the same token as before.
        run = self._run(INSTALL, "--with-token")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("MARKSMAN_NO_TOKEN", env_file.read_text(encoding="utf-8"))
        with self.assertRaises(urllib.error.HTTPError):
            self._get("/api/tags")
        self.assertEqual(self._get("/api/tags", token), 200)

    def test_admin_password_is_required(self):
        run = self._run(INSTALL, "--port", str(self.port), "--db", str(self.tmp / "m.db"))
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("admin password is required", run.stderr)
        self.admin_file.write_text("too short\n", encoding="utf-8")
        run = self._run(INSTALL, "--port", str(self.port), "--db", str(self.tmp / "m.db"),
                        *self.admin)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("at least 12", run.stderr)
        self.assertFalse((self.config / "marksman" / "service.env").exists())

    def test_asks_in_terminal(self):
        """In a terminal the script asks for token and admin password."""
        master, slave = pty.openpty()
        process = subprocess.Popen(
            [BASH, str(INSTALL), "--port", str(self.port), "--db", str(self.tmp / "m.db")],
            env=self.env, stdin=slave, stdout=slave, stderr=slave, close_fds=True)
        os.close(slave)
        output = b""
        answered = False
        answers = [(b"access token? [Y/n]:", b"n\n"),
                   (b"Admin password:", b"short\n"),            # too short: asked again
                   (b"Admin password:", self.admin_password.encode() + b"\n"),
                   (b"Repeat admin password:", self.admin_password.encode() + b"\n")]
        seen = 0
        deadline = time.time() + 60
        while time.time() < deadline:
            ready, _, _ = select.select([master], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
            # Answer only once the output ends with the prompt (the script waits
            # for input), never ahead: typed-ahead text would be echoed.
            if answers and output.rstrip(b" ").endswith(answers[0][0]) and len(output) > seen:
                time.sleep(0.2)
                os.write(master, answers[0][1])
                seen = len(output)
                answers.pop(0)
                answered = not answers
            if process.poll() is not None and not ready:
                break
        os.close(master)
        process.wait(timeout=10)
        text = output.decode("utf-8", "replace")
        self.assertTrue(answered, text)
        self.assertEqual(process.returncode, 0, text)
        self.assertIn("Access token : OFF", text)
        self.assertIn("Too short", text)
        self.assertNotIn(self.admin_password, text)
        self.assertEqual(self._get("/api/tags"), 200)
        status, _ = self._post("/api/admin/login", {"password": self.admin_password})
        self.assertEqual(status, 200)

    def test_new_token_is_generated_and_shown(self):
        run = self._run(INSTALL, "--port", str(self.port), "--db", str(self.tmp / "m.db"),
                        *self.admin)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("New access token", run.stdout)
        text = (self.config / "marksman" / "service.env").read_text(encoding="utf-8")
        token = text.split("MARKSMAN_TOKEN=", 1)[1].split("\n", 1)[0]
        self.assertGreaterEqual(len(token), 32)
        self.assertIn(token, run.stdout)


if __name__ == "__main__":
    unittest.main()
