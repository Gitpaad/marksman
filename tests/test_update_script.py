"""Update script to copy (tools/update_script.py) and the scripts in updates/."""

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


def _tool():
    spec = importlib.util.spec_from_file_location("update_script", ROOT / "tools" / "update_script.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOL = _tool()
GIT = shutil.which("git")


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()


def _state(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and ".git" not in p.parts and ".update-backup" not in p.parts}


class TestDelta(unittest.TestCase):
    """The delta in the tool and its application in the script fit together."""

    @classmethod
    def setUpClass(cls):
        names: dict = {}
        code = TOOL.TEMPLATE
        start = code.index("def _apply_delta")
        end = code.index("\ndef ", start + 1)
        exec(code[start:end], names)
        cls.apply = staticmethod(names["_apply_delta"])

    def test_round_trip(self):
        cases = [
            (b"", b""), (b"", b"a\n"), (b"a\n", b""), (b"a", b"a\n"), (b"a\n", b"a"),
            (b"a\nb\nc\n", b"a\nx\nc\n"), (b"a\nb\nc\n", b"a\nc\n"), (b"a\nb\n", b"z\na\nb\ny\n"),
            (b"a\r\nb\r\n", b"a\r\nc\r\n"), (b"\n\n\n", b"\n"), (b"x\n\ny", b"x\n\n\ny\n"),
            ("café\né\n".encode(), "café\nè\n".encode()), (bytes(range(256)), bytes(range(255, -1, -1))),
        ]
        for old, new in cases:
            with self.subTest(old=old, new=new):
                self.assertEqual(self.apply(old, TOOL.delta(old, new)), new)


@unittest.skipUnless(GIT, "git is missing")
class TestUpdateScript(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        (self.repo / "static").mkdir(parents=True)
        _git(self.repo, "init", "-q", "-b", "main")
        long = "".join(f"Line {i}\n" for i in range(400))
        self.files_before = {
            "server.py": '__version__ = "1.0.0"\n',
            "static/long.js": long,
            "docs/gone.md": "goes away\n",
            "docs/short.txt": "a\n",
            "start.sh": "#!/bin/sh\necho old\n",
        }
        for path, text in self.files_before.items():
            self._write(path, text)
        os.chmod(self.repo / "start.sh", 0o755)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Base")
        self.base = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "branch")
        self._write("server.py", '__version__ = "1.0.1"\n')
        self._write("static/long.js", long.replace("Line 200\n", "Line 200 new\n"))
        self._write("static/new/module.js", "x = 'ü'\n")
        self._write("docs/short.txt", "b\n")
        self._write("start.sh", "#!/bin/sh\necho new\n")
        (self.repo / "docs" / "gone.md").unlink()
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Change")
        self.expected = _state(self.repo)

        # The target machine: state of the base, without Git.
        self.target = self.tmp / "target"
        self.target.mkdir()
        for path, text in self.files_before.items():
            dest = self.target / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        os.chmod(self.target / "start.sh", 0o644)  # copy without x bit, the update sets it

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, path: str, text: str) -> None:
        dest = self.repo / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")

    def _generate(self, **kw) -> Path:
        output = self.tmp / "update.py"
        with contextlib.redirect_stdout(io.StringIO()):
            path, _f = TOOL.generate(self.repo, base=self.base, output=output, **kw)
        return path

    def _run(self, script: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(script), *args], cwd=self.target,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_apply_reaches_the_target_and_is_repeatable(self):
        script = self._generate()
        text = script.read_bytes()
        text.decode("ascii")  # pure ASCII
        self.assertIn(b"'delta'", text)
        self.assertIn(b"'delete', 'docs/gone.md'", text)
        run = self._run(script)
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertIn("Version now: 1.0.1", run.stdout)
        self.assertEqual(_state(self.target), self.expected)
        self.assertTrue(os.access(self.target / "start.sh", os.X_OK))
        self.assertFalse((self.target / "docs" / "gone.md").exists())
        again = self._run(script)
        self.assertEqual(again.returncode, 0)
        self.assertIn("Already up to date", again.stdout)

    def test_check_changes_nothing(self):
        before = _state(self.target)
        run = self._run(self._generate(), "--check")
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertIn("change          static/long.js", run.stdout)
        self.assertEqual(_state(self.target), before)
        self.assertFalse((self.target / ".update-backup").exists())

    def test_difference_stops_without_changing_anything(self):
        (self.target / "static" / "long.js").write_text("changed locally\n", encoding="utf-8")
        before = _state(self.target)
        script = self._generate()
        run = self._run(script)
        self.assertEqual(run.returncode, 2, run.stdout)
        self.assertIn("differs         static/long.js", run.stdout)
        self.assertEqual(_state(self.target), before)
        # Carried as delta: not even --force overwrites.
        run = self._run(script, "--force")
        self.assertEqual(run.returncode, 2, run.stdout)
        self.assertIn("--full", run.stdout)
        self.assertEqual(_state(self.target), before)

    def test_force_with_full_content_backs_up_and_undoes(self):
        (self.target / "static" / "long.js").write_text("changed locally\n", encoding="utf-8")
        before = _state(self.target)
        script = self._generate(full=True)
        self.assertEqual(self._run(script).returncode, 2)
        run = self._run(script, "--force")
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertEqual(_state(self.target), self.expected)
        backups = list((self.target / ".update-backup").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "files" / "static" / "long.js").read_text(encoding="utf-8"),
                         "changed locally\n")
        run = self._run(script, "--undo", str(backups[0].relative_to(self.target)))
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertEqual(_state(self.target), before)
        self.assertFalse((self.target / "static" / "new").exists())

    def test_missing_file(self):
        (self.target / "docs" / "short.txt").unlink()   # small: carried whole
        (self.target / "static" / "long.js").unlink()   # large: only the delta
        run = self._run(self._generate())
        self.assertEqual(run.returncode, 2, run.stdout)
        self.assertIn("create          docs/short.txt (was missing)", run.stdout)
        self.assertIn("missing         static/long.js", run.stdout)
        run = self._run(self._generate(full=True))
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertEqual(_state(self.target), self.expected)

    def test_damaged_text_is_detected(self):
        script = self._generate()
        text = script.read_text(encoding="ascii")
        end = text.rindex('"""')
        script.write_text(text[:end - 10] + "A" + text[end - 9:], encoding="ascii")
        before = _state(self.target)
        run = self._run(script)
        self.assertEqual(run.returncode, 1)
        self.assertIn("damaged", run.stdout)
        self.assertEqual(_state(self.target), before)

    def test_pasted_with_indentation_and_crlf(self):
        """An editor indents the content lines, Windows uses CRLF: still works."""
        script = self._generate()
        text = script.read_text(encoding="ascii")
        start = text.index('PAYLOAD = """') + len('PAYLOAD = """')
        end = text.rindex('"""')
        content = "\n".join("    " + line for line in text[start:end].split("\n"))
        script.write_bytes((text[:start] + content + text[end:]).replace("\n", "\r\n").encode())
        run = self._run(script)
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertEqual(_state(self.target), self.expected)

    def test_not_in_the_marksman_folder(self):
        script = self._generate()
        run = subprocess.run([sys.executable, str(script)], cwd=self.tmp,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("is not the Marksman folder", run.stdout)

    def test_number(self):
        self.assertEqual(TOOL._number(self.repo, self.base), 1)
        (self.repo / "updates").mkdir()
        (self.repo / "updates" / "update_0007.py").write_text("", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Update 7")
        # The script of this branch keeps its number ...
        self.assertEqual(TOOL._number(self.repo, self.base), 7)
        # ... a new branch takes the next one.
        self.assertEqual(TOOL._number(self.repo, "HEAD"), 8)
        # updates/ itself is not part of the content.
        with contextlib.redirect_stdout(io.StringIO()):
            _path, f = TOOL.generate(self.repo, base=self.base, output=self.tmp / "u.py")
        self.assertEqual((f["new"], f["change"], f["delete"]), (1, 4, 1))

    def test_check_for_ci(self):
        errors = TOOL.check(self.repo, base=self.base)
        self.assertEqual(len(errors), 1)
        self.assertIn("No update script", errors[0])
        with contextlib.redirect_stdout(io.StringIO()):
            path, _f = TOOL.generate(self.repo, base=self.base)
        self.assertEqual(path, self.repo / "updates" / "update_0001.py")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "Update script")
        self.assertEqual(TOOL.check(self.repo, base=self.base), [])
        # Another commit without a new script is noticed ...
        self._write("docs/short.txt", "c\n")
        _git(self.repo, "commit", "-q", "-am", "Addition")
        errors = TOOL.check(self.repo, base=self.base)
        self.assertTrue(any("docs/short.txt" in e for e in errors), errors)
        # ... regenerated, the script keeps its number and fits again.
        with contextlib.redirect_stdout(io.StringIO()):
            path, _f = TOOL.generate(self.repo, base=self.base)
        self.assertEqual(path.name, "update_0001.py")
        _git(self.repo, "commit", "-q", "-am", "Update script again")
        self.assertEqual(TOOL.check(self.repo, base=self.base), [])


class TestScriptsInRepository(unittest.TestCase):
    def test_every_update_is_complete_and_ascii(self):
        for script in sorted(UPDATES.glob("update_*.py")):
            with self.subTest(script=script.name):
                script.read_bytes().decode("ascii")
                run = subprocess.run([sys.executable, str(script), "--selftest"],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.assertEqual(run.returncode, 0, run.stdout)

    def test_numbers_without_gaps(self):
        numbers = sorted(int(p.stem.split("_")[1]) for p in UPDATES.glob("update_*.py"))
        self.assertEqual(numbers, list(range(1, len(numbers) + 1)))


if __name__ == "__main__":
    unittest.main()
