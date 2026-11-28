#!/usr/bin/env python3
"""Update script to copy: all changes of a PR in one .py file.

An update reaches a machine without Git (or without file transfer, only with a
clipboard, e.g. over remote desktop) as a single file: copy the text, paste it
there as a .py file, run it in the Marksman folder -- the files are at the
state of the PR. This tool writes one self-contained script per PR,
``updates/update_NNNN.py``.

The generated script

- needs only the standard library (Python 3.6+) and is pure ASCII
  (survives the clipboard);
- carries for every file the checksum before and after and the new content
  (ZIP, Base64);
- changes nothing while a file differs from the expected state (changed
  locally, or an earlier update is missing), except with ``--force``;
- backs up every file it overwrites or deletes to ``.update-backup/`` and
  undoes the update with ``--undo``.

Run at the end of every PR (after the last commit, then commit the script):

    git fetch origin main
    python3 tools/update_script.py

The base is the branch point from the main branch
(``git merge-base origin/main HEAD``), the target the last commit.
``updates/`` itself is not part of the content. If the branch already has an
update script, it is rewritten with the same number; otherwise it gets the
next free number.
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

FOLDER = "updates"
#: Warn above this size: clipboards (remote desktop) are often limited;
#: try large texts first.
WARN_SIZE = 1_000_000
_LINE = 76
_VERSION = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.M)
#: Version 1.x only had it in the call FastAPI(..., version="1.0.0").
_VERSION_OLD = re.compile(r'\bversion="([^"]+)"')
_NAME = re.compile(r"^update_(\d{4})\.py$")


class Error(RuntimeError):
    pass


def delta(old: bytes, new: bytes) -> bytes:
    """Line-wise change (split at b"\\n"): per block ``i1 i2 n bytes`` and the new text.

    Replaces the lines ``old[i1:i2]`` with ``n`` new lines. Counterpart:
    ``_apply_delta`` in the generated script (same code, see TEMPLATE).
    """
    a, b = old.split(b"\n"), new.split(b"\n")
    parts = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        text = b"\n".join(b[j1:j2])
        parts.append(b"%d %d %d %d\n" % (i1, i2, j2 - j1, len(text)) + text)
    return b"".join(parts)


def _git(repo: Path, *args: str) -> bytes:
    run = subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    if run.returncode != 0:
        raise Error(f"git {' '.join(args)}: {run.stderr.decode(errors='replace').strip()}")
    return run.stdout


def _text(repo: Path, *args: str) -> str:
    return _git(repo, *args).decode("utf-8").strip()


def _base(repo: Path) -> str:
    for main in ("origin/main", "main"):
        try:
            _git(repo, "rev-parse", "--verify", "--quiet", main)
        except Error:
            continue
        return _text(repo, "merge-base", main, "HEAD")
    raise Error("No main branch (origin/main or main) found: pass --from.")


def _version(repo: Path, commit: str) -> str:
    try:
        source = _git(repo, "show", f"{commit}:server.py").decode("utf-8")
    except Error:
        return "?"
    match = _VERSION.search(source) or _VERSION_OLD.search(source)
    return match.group(1) if match else "?"


def _changes(repo: Path, old: str, new: str) -> list[tuple[str, str]]:
    """(status A/M/D/T, path) of all files except ``updates/``, without renames."""
    raw = _git(repo, "diff", "--no-renames", "--name-status", "-z", old, new, "--",
               ".", f":(exclude){FOLDER}")
    parts = [t.decode("utf-8") for t in raw.split(b"\0") if t]
    return list(zip(parts[0::2], parts[1::2]))


def _mode(repo: Path, commit: str, path: str) -> str:
    line = _text(repo, "ls-tree", commit, "--", path)
    return line.split()[0] if line else ""


def _blob(repo: Path, commit: str, path: str) -> bytes:
    return _git(repo, "show", f"{commit}:{path}")


def _own(repo: Path, base: str, head: str | None = None) -> list[str]:
    """Update scripts the branch added since the base.

    Without ``head`` against the working tree (including uncommitted ones).
    Only newly added ones count: a script already on the main branch belongs
    to another PR and is never overwritten.
    """
    own = set(_text(repo, "diff", "--name-only", "--diff-filter=A", base,
                    *([head] if head else []), "--", FOLDER).splitlines())
    if not head:
        own |= set(_text(repo, "ls-files", "--others", "--exclude-standard", "--",
                         FOLDER).splitlines())
    return sorted(p for p in own if _NAME.match(Path(p).name))


def _number(repo: Path, base: str) -> int:
    """Number of this branch's update script, otherwise the next free one."""
    own = [int(Path(p).stem.split("_")[1]) for p in _own(repo, base)]
    if len(own) > 1:
        raise Error(f"The branch has several update scripts ({own}); one is enough, "
                    "pass --number.")
    if own:
        return own[0]
    folder = repo / FOLDER
    numbers = [int(m.group(1)) for p in folder.glob("update_*.py") if (m := _NAME.match(p.name))] \
        if folder.is_dir() else []
    return max(numbers, default=0) + 1


def _collect(repo: Path, old: str, new: str, full: bool = False
             ) -> tuple[list[tuple[str, str, str, str, bool, str]], str]:
    """(Entries for FILES, content as Base64 ZIP) for the changes from ``old`` to ``new``."""
    changes = _changes(repo, old, new)
    if not changes:
        raise Error("No changes between base and target (except updates/).")
    files: list[tuple[str, str, str, str, bool, str]] = []
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for status, path in sorted(changes, key=lambda e: e[1]):
            mode_old = _mode(repo, old, path) if status != "A" else ""
            mode_new = _mode(repo, new, path) if status != "D" else ""
            for mode in (mode_old, mode_new):
                if mode and mode not in ("100644", "100755"):
                    raise Error(f"{path}: mode {mode} (link or submodule) cannot be "
                                "carried by the update script.")
            before_data = _blob(repo, old, path) if mode_old else b""
            before = hashlib.sha256(before_data).hexdigest() if mode_old else ""
            if status == "D":
                files.append(("delete", path, before, "", False, ""))
                continue
            content = _blob(repo, new, path)
            kind, data = "full", content
            if mode_old and not full:
                # Delta only when clearly smaller; otherwise the whole content
                # (which also helps when the file is missing or differs on the target).
                d = delta(before_data, content)
                if len(zlib.compress(d, 9)) * 2 < len(zlib.compress(content, 9)):
                    kind, data = "delta", d
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
            files.append(("new" if status == "A" else "change", path, before,
                          hashlib.sha256(content).hexdigest(), mode_new == "100755", kind))
    return files, base64.b64encode(buffer.getvalue()).decode("ascii")


def generate(repo: Path, base: str | None = None, head: str = "HEAD", number: int | None = None,
             output: Path | None = None, full: bool = False) -> tuple[Path, dict]:
    """Writes the update script and returns (path, figures)."""
    repo = Path(_text(repo, "rev-parse", "--show-toplevel"))
    base = _text(repo, "rev-parse", "--verify", (base or _base(repo)) + "^{commit}")
    head = _text(repo, "rev-parse", "--verify", head + "^{commit}")
    files, payload = _collect(repo, base, head, full)
    nr = number if number is not None else _number(repo, base)

    figures = {
        "number": nr,
        "base": base[:10], "head": head[:10],
        "version_base": _version(repo, base), "version_head": _version(repo, head),
        "date": _text(repo, "log", "-1", "--format=%cs", head),
        "branch": _text(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "new": sum(1 for f in files if f[0] == "new"),
        "change": sum(1 for f in files if f[0] == "change"),
        "delete": sum(1 for f in files if f[0] == "delete"),
        "delta": sum(1 for f in files if f[5] == "delta"),
    }
    text = _script(figures, files, payload)
    target = output or repo / FOLDER / f"update_{nr:04d}.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("ascii"))
    figures["size"] = len(text.encode("ascii"))
    return target, figures


def check(repo: Path, base: str | None = None, head: str = "HEAD") -> list[str]:
    """Differences between the branch's update script and its changes (empty: fits).

    Compares per file action, path, checksums and x bit, not header and
    content: so the script also fits the CI merge commit, as long as the main
    branch has not changed any of the files itself in the meantime.
    """
    repo = Path(_text(repo, "rev-parse", "--show-toplevel"))
    base = _text(repo, "rev-parse", "--verify", (base or _base(repo)) + "^{commit}")
    head = _text(repo, "rev-parse", "--verify", head + "^{commit}")
    own = _own(repo, base, head)
    hint = ("Generate: git fetch origin main && python3 tools/update_script.py "
            "(merge main into the branch first if main moved on), then commit.")
    if not _changes(repo, base, head):
        return [f"The branch changes nothing except {FOLDER}/, so it needs no update script: "
                f"{', '.join(own)}"] if own else []
    if not own:
        return [f"No update script in {FOLDER}/ for the changes of this branch. {hint}"]
    if len(own) > 1:
        return [f"Several update scripts in the branch: {', '.join(own)}; one is enough."]
    expected, _payload = _collect(repo, base, head)
    source = _git(repo, "show", f"{head}:{own[0]}").decode("ascii", "replace")
    actual: list = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "FILES" for t in node.targets):
            actual = ast.literal_eval(node.value)
    expected_set = {f[:5] for f in expected}
    actual_set = {tuple(f[:5]) for f in actual}
    errors = [f"{own[0]}: missing or outdated: {f[0]} {f[1]}"
              for f in sorted(expected_set - actual_set)]
    errors += [f"{own[0]}: extra or outdated: {f[0]} {f[1]}"
               for f in sorted(actual_set - expected_set)]
    if errors:
        errors.append(f"The update script does not match the changes of the branch. {hint}")
    return errors


def _script(f: dict, files: list[tuple[str, str, str, str, bool, str]], payload: str) -> str:
    lines = [f"    ({ascii(a)}, {ascii(p)},\n     {ascii(b)},\n     {ascii(n)}, {x}, {ascii(k)}),"
             for a, p, b, n, x, k in files]
    replace = {
        "@@NR@@": f"{f['number']:04d}",
        "@@BASE@@": f["base"], "@@HEAD@@": f["head"],
        "@@VERSION_BASE@@": f["version_base"], "@@VERSION_HEAD@@": f["version_head"],
        "@@DATE@@": f["date"],
        "@@BRANCH@@": f["branch"].encode("ascii", "replace").decode("ascii"),
        "@@COUNT@@": f"{f['new']} new, {f['change']} changed, {f['delete']} deleted",
        "@@FILES@@": "\n".join(lines),
        "@@PAYLOAD_SHA256@@": hashlib.sha256(payload.encode("ascii")).hexdigest(),
        "@@PAYLOAD@@": "\n".join(payload[i:i + _LINE] for i in range(0, len(payload), _LINE)),
    }
    text = TEMPLATE
    for mark, value in replace.items():
        text = text.replace(mark, value)
    return text


# The generated script. Pure ASCII, Python 3.6+.
TEMPLATE = '''#!/usr/bin/env python3
"""Update @@NR@@ for Marksman.

Base:    commit @@BASE@@, version @@VERSION_BASE@@
Target:  commit @@HEAD@@, version @@VERSION_HEAD@@ (@@DATE@@, branch @@BRANCH@@)
Content: @@COUNT@@

Requirement: the Marksman folder is at the state of the base, i.e. the
previous update is applied. Otherwise the script stops without changing
anything and names the files that differ.

Apply in the Marksman folder (where server.py is):

    python3 update_@@NR@@.py --check     check only, change nothing
    python3 update_@@NR@@.py             apply

Further options:
    --target FOLDER    Marksman folder, if not the current one
    --force            also overwrite files that differ
                       (the old version goes into the backup)
    --undo FOLDER      undo the update from its backup
                       (.update-backup/update_@@NR@@_<time>)

Paste without an editor, so nothing gets indented:
    cat > update_@@NR@@.py     Enter, paste, Enter, then Ctrl+D

Generated by tools/update_script.py. Standard library only.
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
BASE = "@@BASE@@"
BASE_VERSION = "@@VERSION_BASE@@"
HEAD = "@@HEAD@@"
HEAD_VERSION = "@@VERSION_HEAD@@"

#: (action, path, SHA-256 before, SHA-256 after, executable, content full/delta)
FILES = [
@@FILES@@
]

PAYLOAD_SHA256 = "@@PAYLOAD_SHA256@@"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _abort(text):
    print("ERROR: " + text)
    sys.exit(1)


def _payload():
    """Content per path: whole file ("full") or change ("delta")."""
    text = "".join(PAYLOAD.split())
    if _sha(text.encode("ascii", "replace")) != PAYLOAD_SHA256:
        _abort("The content was damaged or cut off while copying (checksum does "
               "not match). Copy the whole script again.")
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(text))) as zf:
        return {e[1]: zf.read(e[1]) for e in FILES if e[0] != "delete"}


def _apply_delta(old, delta):
    """Per block 'i1 i2 n bytes' and text: replace lines old[i1:i2] with n new ones."""
    lines = old.split(b"\\n")
    new, upto, pos = [], 0, 0
    while pos < len(delta):
        end = delta.index(b"\\n", pos)
        i1, i2, count, length = (int(x) for x in delta[pos:end].split())
        text = delta[end + 1:end + 1 + length]
        pos = end + 1 + length
        new.extend(lines[upto:i1])
        if count:
            new.extend(text.split(b"\\n"))
        upto = i2
    new.extend(lines[upto:])
    return b"\\n".join(new)


def _path(root, path):
    parts = path.split("/")
    if path.startswith("/") or "" in parts or ".." in parts or ":" in path:
        _abort("Invalid path: %s" % path)
    return root.joinpath(*parts)


def _version(target):
    try:
        text = (target / "server.py").read_text(encoding="utf-8")
    except OSError:
        return "?"
    match = (re.search(r'^__version__\\s*=\\s*"([^"]+)"', text, re.M)
             or re.search(r'\\bversion="([^"]+)"', text))
    return match.group(1) if match else "?"


def _plan(target, payload):
    """One entry per file: what to do and the new content.

    State: up to date, already gone, create, change, delete (to do);
    differs, missing (conflict; with --force only if 'forceable').
    """
    plan = []
    for action, path, before, after, executable, kind in FILES:
        file = _path(target, path)
        e = {"action": action, "path": path, "exec": executable, "new": None, "note": "",
             "forceable": action == "delete" or kind == "full"}
        plan.append(e)
        if action != "delete" and kind == "full":
            e["new"] = payload[path]
        if file.is_symlink() or (file.exists() and not file.is_file()):
            e["state"], e["forceable"] = "differs", False
            continue
        old = file.read_bytes() if file.is_file() else None
        now = _sha(old) if old is not None else None
        if action == "delete":
            e["state"] = ("already gone" if now is None else
                          "delete" if now == before else "differs")
        elif now == after:
            e["state"] = "up to date"
        elif now is None:
            e["state"] = "create" if kind == "full" else "missing"
            e["note"] = " (was missing)" if action == "change" else ""
        elif now == before:
            e["state"] = "change"
            if kind == "delta":
                e["new"] = _apply_delta(old, payload[path])
            if _sha(e["new"]) != after:
                _abort("New content of %s does not match (checksum)." % path)
        else:
            e["state"] = "differs"
    return plan


def _remove_empty_folders(target, file):
    folder = file.parent
    while folder != target and target in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def _write(file, data, executable):
    file.parent.mkdir(parents=True, exist_ok=True)
    mode = (file.stat().st_mode & 0o777) if file.is_file() else 0o644
    if executable:
        mode |= 0o755
    new = file.with_name(file.name + ".update-new")
    new.write_bytes(data)
    os.chmod(str(new), mode)
    os.replace(str(new), str(file))


TO_DO = ("create", "change", "delete", "differs")


def _apply(target, plan):
    to_do = [e for e in plan if e["state"] in TO_DO]
    backup = target / ".update-backup" / ("update_%s_%s" % (UPDATE, time.strftime("%Y%m%d-%H%M%S")))
    record = {"update": UPDATE, "head": HEAD, "saved": [], "created": []}
    for e in to_do:
        file = _path(target, e["path"])
        if file.is_file():
            copy = _path(backup / "files", e["path"])
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(file), str(copy))
            record["saved"].append(e["path"])
        else:
            record["created"].append(e["path"])
    backup.mkdir(parents=True, exist_ok=True)
    (backup / "undo.json").write_text(json.dumps(record, indent=1), encoding="utf-8")

    for e in to_do:
        file = _path(target, e["path"])
        if e["action"] == "delete":
            if file.is_file():
                file.unlink()
                _remove_empty_folders(target, file)
        else:
            _write(file, e["new"], e["exec"])
    for e in plan:
        file = _path(target, e["path"])
        if e["exec"] and file.is_file() and not os.access(str(file), os.X_OK):
            os.chmod(str(file), (file.stat().st_mode & 0o777) | 0o755)

    for action, path, _before, after, _exec, _kind in FILES:
        file = _path(target, path)
        ok = (not file.exists() if action == "delete" else
              file.is_file() and _sha(file.read_bytes()) == after)
        if not ok:
            _abort("After applying, %s does not match. Undo with --undo %s" % (path, backup))
    return backup


def _undo(target, folder):
    folder = Path(folder)
    if not folder.is_absolute() and not folder.is_dir():
        folder = target / folder
    try:
        record = json.loads((folder / "undo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _abort("No backup of an update in %s (undo.json is missing)." % folder)
    for path in record["created"]:
        file = _path(target, path)
        if file.is_file():
            file.unlink()
            _remove_empty_folders(target, file)
            print("  removed         %s" % path)
    for path in record["saved"]:
        file = _path(target, path)
        file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(_path(folder / "files", path)), str(file))
        print("  restored        %s" % path)
    print("Update %s undone. Version now: %s" % (record["update"], _version(target)))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Update %s for Marksman (version %s -> %s)."
                    % (UPDATE, BASE_VERSION, HEAD_VERSION))
    parser.add_argument("--target", default=".", help="Marksman folder (default: current)")
    parser.add_argument("--check", action="store_true", help="check only, change nothing")
    parser.add_argument("--force", action="store_true",
                        help="also overwrite files that differ (with backup)")
    parser.add_argument("--undo", metavar="FOLDER", help="undo the update from the backup")
    parser.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    target = Path(args.target).resolve()
    if not args.selftest and not ((target / "server.py").is_file() and (target / "static").is_dir()):
        _abort("%s is not the Marksman folder (server.py or static/ is missing). "
               "Run in the Marksman folder or pass --target." % target)
    if args.undo:
        return _undo(target, args.undo)
    payload = _payload()
    if args.selftest:
        print("Update %s: content complete (%d files)." % (UPDATE, len(FILES)))
        return 0

    print("Update %s: version %s -> %s (commit %s -> %s)"
          % (UPDATE, BASE_VERSION, HEAD_VERSION, BASE, HEAD))
    print("Folder: %s (version now %s)" % (target, _version(target)))
    plan = _plan(target, payload)
    for e in plan:
        print("  %-15s %s%s" % (e["state"], e["path"], e["note"]))

    conflicts = [e for e in plan if e["state"] in ("differs", "missing")]
    if conflicts and (not args.force or not all(e["forceable"] for e in conflicts)):
        print("")
        print("Nothing changed: %d file(s) differ from the expected state (above"
              " 'differs' or 'missing')." % len(conflicts))
        print("Expected is the state of commit %s (version %s). If an earlier update"
              % (BASE, BASE_VERSION))
        print("is missing, apply it first.")
        if all(e["forceable"] for e in conflicts):
            print("If the files were changed locally and that may go: run again with")
            print("--force (the old version goes into the backup).")
        else:
            print("This update carries some of them only as a change, not whole:")
            for e in conflicts:
                if not e["forceable"]:
                    print("  %s" % e["path"])
            print("For another starting state, have an update with whole content generated")
            print("(tools/update_script.py --full --from <commit of the state here>).")
        return 2
    if all(e["state"] in ("up to date", "already gone") for e in plan):
        print("Already up to date, nothing to do.")
        return 0
    if args.check:
        print("Checked only, nothing changed. Apply: without --check.")
        return 0

    backup = _apply(target, plan)
    print("")
    print("Done. Version now: %s" % _version(target))
    print("Backup: %s" % backup)
    print("Undo: python3 %s --undo %s" % (Path(sys.argv[0]).name, backup))
    print("If the service runs, restart it: systemctl --user restart marksman")
    print("(or ./service-stop.sh, then ./service-install.sh). If ./start-web.sh runs,")
    print("stop it with Ctrl+C and start it again.")
    return 0


PAYLOAD = """
@@PAYLOAD@@
"""

if __name__ == "__main__":
    sys.exit(main())
'''


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--from", dest="base", help="base (default: branch point from origin/main)")
    parser.add_argument("--to", dest="head", default="HEAD", help="target (default: HEAD)")
    parser.add_argument("--number", type=int, help="number of the script (default: automatic)")
    parser.add_argument("--output", type=Path, help="file (default: updates/update_NNNN.py)")
    parser.add_argument("--full", action="store_true",
                        help="carry every file whole, no deltas (larger; for a different "
                             "starting state)")
    parser.add_argument("--check", action="store_true",
                        help="only check whether the branch's update script matches its "
                             "changes (CI)")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)
    try:
        if args.check:
            errors = check(args.repo, args.base, args.head)
            for line in errors:
                print(f"ERROR: {line}", file=sys.stderr)
            if not errors:
                print("Update script matches the changes of the branch.")
            return 1 if errors else 0
        if args.head == "HEAD":
            dirty = _text(args.repo, "status", "--porcelain", "--untracked-files=no", "--",
                          ".", f":(exclude){FOLDER}")
            if dirty:
                raise Error("Uncommitted changes; commit first, then generate the "
                            f"update script:\n{dirty}")
        target, f = generate(args.repo, args.base, args.head, args.number, args.output, args.full)
    except Error as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"{target}: update {f['number']:04d}, version {f['version_base']} -> "
          f"{f['version_head']}, commit {f['base']} -> {f['head']}")
    print(f"  {f['new']} new, {f['change']} changed ({f['delta']} as delta), "
          f"{f['delete']} deleted; {f['size'] / 1024:.0f} KB")
    if f["size"] > WARN_SIZE:
        print(f"  WARNING: over {WARN_SIZE // 1_000_000} MB; try first whether the clipboard "
              "carries it completely.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
