"""Back up the app's data (storage/: jobs, results, uploads, the machining database, the model cache index) to one zip.

    ..\\.venv\\Scripts\\python scripts\\backup_storage.py [--to D:\\backups] [--no-cache]

SQLite files are copied with SQLite's own backup (a consistent copy even while the app runs); every other file as it is. Logs and
the cache's blobs (answers that can be fetched again) can be left out with --no-cache. Restore: stop the app, unzip into storage/.
The zip keeps paths relative to storage/, so it restores into the same layout; jobs record absolute paths, so restore into the same
repository folder."""
import argparse
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]                                  # the repository root: storage/ lives there
SKIP_DIRS = {"__pycache__"}


def backup(storage: Path, out_dir: Path, keep_cache: bool = True) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"storage-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    n = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z, tempfile.TemporaryDirectory() as tmp:
        for f in sorted(storage.rglob("*")):
            rel = f.relative_to(storage)
            if not f.is_file() or SKIP_DIRS & set(rel.parts):
                continue
            if not keep_cache and (rel.parts[0] == "cache" and f.suffix not in (".sqlite", ".db") or f.suffix == ".log"):
                continue
            if f.suffix in (".sqlite", ".db") or f.name.endswith(".sqlite3"):
                copy = Path(tmp) / f"{n}.sqlite"
                src, dst = sqlite3.connect(f), sqlite3.connect(copy)
                with dst:
                    src.backup(dst)                                         # consistent even while the app writes
                src.close()
                dst.close()
                z.write(copy, rel.as_posix())
            elif f.suffix in (".sqlite-wal", ".sqlite-shm") or f.name.endswith(("-wal", "-shm", "-journal")):
                continue                                                    # folded into the backup copy above
            else:
                z.write(f, rel.as_posix())
            n += 1
    print(f"{n} files -> {target} ({target.stat().st_size / 1e6:.1f} MB)")
    return target


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--storage", type=Path, default=ROOT / "storage")
    ap.add_argument("--to", type=Path, default=ROOT / "backups", help="folder for the zip (default: backups/ at the repository root)")
    ap.add_argument("--no-cache", action="store_true", help="leave out the model cache's blobs and the log files")
    a = ap.parse_args()
    if not a.storage.is_dir():
        sys.exit(f"no storage folder at {a.storage}")
    backup(a.storage, a.to, keep_cache=not a.no_cache)
