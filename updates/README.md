# Update scripts (one file per update)

Every PR ships a script `update_NNNN.py`: plain text (ASCII) with all changes
of the PR. Paste or copy it once onto the machine that runs Marksman and run
it: the files are at the state of the PR. That machine needs neither Git nor
network; copy and paste is enough (e.g. over a remote desktop clipboard).

## On the machine running Marksman

Apply the scripts in order, each exactly once (the number is in the name,
base and target are in the header of the script).

1. On GitHub open `updates/update_NNNN.py`, "Raw", select all, copy (or
   download the file).
2. In a terminal, in the Marksman folder (where `server.py` is):

   ```bash
   cat > ~/update_NNNN.py
   ```

   Paste, Enter, then Ctrl+D. (An editor may indent while pasting; `cat`
   does not. Indentation of the content at the end does no harm.)

3. Check first, then apply:

   ```bash
   python3 ~/update_NNNN.py --check
   ```

   ```bash
   python3 ~/update_NNNN.py
   ```

4. If the service runs: `systemctl --user restart marksman` (or
   `./service-stop.sh`, then `./service-install.sh`). If `./start-web.sh`
   runs: stop it with Ctrl+C and start it again.

The database (`marksman.db`) and the token are not part of the update and stay
untouched. Before big updates, still save an export (📤).

What the script does:

- It first checks its own text (checksum): if something was lost while
  copying, it stops without changing anything.
- It checks every file against the expected state (checksum before). If one
  differs (changed locally, or an earlier update is missing), it changes
  **nothing** and names the files. If an earlier update is missing, apply that
  one first.
- It backs up every file it overwrites or deletes to
  `.update-backup/update_NNNN_<time>/`. Undo:
  `python3 ~/update_NNNN.py --undo .update-backup/update_NNNN_<time>`
- Run twice: "Already up to date, nothing to do."
- `--force` overwrites files that differ (old version in the backup). That
  works only for files the script carries whole; small changes to large files
  are carried only as a delta (otherwise the text would get too long).

If the machine is at a different state (several updates missed, or changed
locally), a script can be generated from exactly that state:
`python3 tools/update_script.py --from <commit> --full --output ~/catch-up.py`
(with `--full` every file is carried whole, then `--force` works too).

## In the PR (development)

At the end of every PR, after the last commit:

```bash
git fetch origin main
```

```bash
python3 tools/update_script.py
```

Then commit `updates/update_NNNN.py`. The base is the branch point from
`main`; `updates/` itself is not part of the content. If more commits follow,
regenerate the script: it keeps its number. If `main` moved on in the meantime
(another PR merged), merge `main` into the branch first, then regenerate; that
way the script starts from the state after the previous update and gets the
next number. CI checks in the PR with `python tools/update_script.py --check`
whether the script matches the changes.

Size: the script carries new and heavily changed files whole, otherwise only
the changed lines. Above 1 MB the tool warns: try first whether the clipboard
carries it completely (the checksum reports it otherwise).
