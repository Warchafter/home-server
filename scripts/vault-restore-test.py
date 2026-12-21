#!/usr/bin/env python3
"""
vault-restore-test.py — prove the newest Vaultwarden backup can be restored.

Run ON THE SERVER with sudo (the backup is in a root-only Docker volume):

    sudo python3 scripts/vault-restore-test.py

It unpacks the newest zip into a private temporary folder with the password
from .env, checks the database inside, compares its entry counts with the live
vault, and deletes the folder again. The live vault is only read. Nothing in
the vault is decrypted or printed: that takes your master password.

To check a copy pulled back from Backblaze, name it:
    sudo python3 scripts/vault-restore-test.py /path/to/backup.20261221.zip
"""

import os
import sqlite3
import sys
import tempfile
import time
import zipfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VOLUMES = Path("/var/lib/docker/volumes")
ARCHIVE = VOLUMES / "vaultwarden_backup/_data"
LIVE_DB = VOLUMES / "vaultwarden_data/_data/db.sqlite3"
MAX_HOURS = 50        # it runs daily
TABLES = ("users", "ciphers", "folders", "attachments", "twofactor")


def zip_password() -> str:
    for line in (REPO / ".env").read_text().splitlines():
        k, _, v = line.partition("=")
        if k.strip() == "VAULTWARDEN_BACKUP_ZIP_PASSWORD":
            return v.strip().strip('"').strip("'")
    return ""


def counts(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("the integrity check failed")
        return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}
    finally:
        con.close()


def check(zip_path: Path, password: str, live_db: Path) -> list[str]:
    """Problems found; an empty list means it restores."""
    problems = []
    with tempfile.TemporaryDirectory(prefix="vault-restore-test-") as tmp:   # mode 0700
        try:
            with zipfile.ZipFile(zip_path) as z:
                z.extractall(tmp, pwd=password.encode())
        except (RuntimeError, zipfile.BadZipFile, zlib.error) as e:
            return [f"it doesn't unpack with VAULTWARDEN_BACKUP_ZIP_PASSWORD from .env: {e}"]
        files = [p.name for p in Path(tmp).iterdir()]
        dbs = list(Path(tmp).glob("db.*.sqlite3"))
        if not dbs:
            return [f"there is no database in it, only {files}"]
        try:
            saved = counts(dbs[0])
        except sqlite3.Error as e:
            return [f"the database in it is damaged: {e}"]
        if not any(n.startswith("rsakey.") for n in files):
            problems.append("the signing keys (rsakey) are missing: every device would have to log in again")
        if not saved["users"] or not saved["ciphers"]:
            problems.append("the vault in it is empty")
        try:
            live = counts(live_db) if live_db.exists() else {}
        except sqlite3.Error as e:
            live = {}
            print(f"  (couldn't read the live vault to compare: {e})")
        print(f"  {'':<12}{'backup':>8}{'live':>8}")
        for t in TABLES:
            print(f"  {t:<12}{saved[t]:>8}{live.get(t, '-'):>8}")
        if saved["attachments"] and not any(n.startswith("attachments.") for n in files):
            problems.append("the vault has attachments but the files aren't in the backup")
    return problems


def main() -> int:
    if os.geteuid():
        print("Run it with sudo: the backup is in a root-only Docker volume.")
        return 1
    if len(sys.argv) > 1:
        newest = Path(sys.argv[1])
    else:
        zips = sorted(ARCHIVE.glob("backup.*.zip"), key=lambda p: p.stat().st_mtime)
        if not zips:
            print(f"No backup in {ARCHIVE}: docker logs vaultwarden-backup")
            return 1
        newest = zips[-1]
    age_h = (time.time() - newest.stat().st_mtime) / 3600
    print(f"{newest.name}, {age_h:.0f} hours old")
    problems = check(newest, zip_password(), LIVE_DB)
    if len(sys.argv) == 1 and age_h > MAX_HOURS:
        problems.append("it's old: the daily backup has stopped (docker logs vaultwarden-backup)")
    for p in problems:
        print(f"  ✗ {p}")
    if problems:
        return 1
    print("  ✓ It unpacks, its database is intact and the keys are there.\n"
          "Entries added since the backup explain a small difference.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
