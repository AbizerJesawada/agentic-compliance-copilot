"""Fail-closed operator workspace validation; no application/provider imports."""
from pathlib import Path
import stat


def _linked(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def workspace_root(data_dir: Path) -> tuple[Path, Path]:
    root = Path(data_dir).absolute()
    for path in (root, *root.parents):
        try:
            info = path.lstat()
        except FileNotFoundError as error:
            raise ValueError("Existing operator data directory required") from error
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Operator data roots must be plain directories, not links/reparse points")
    database = root / "state.sqlite3"
    for path in (database, Path(str(database) + "-wal"), Path(str(database) + "-shm"), Path(str(database) + "-journal")):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path == database:
                raise ValueError("Existing state.sqlite3 required")
            continue
        if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Database and sidecars must be ordinary single-link files")
    return root.resolve(), database
