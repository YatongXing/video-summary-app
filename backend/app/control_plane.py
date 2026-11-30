"""Control-volume path validation and atomic JSON persistence primitives."""

import json
import os
from pathlib import Path
from uuid import uuid4


class JournalError(RuntimeError):
    """Raised when deletion-control state or directory invariants fail."""


def optional_root() -> Path | None:
    value = os.getenv("DELETION_JOURNAL_DIR")
    return Path(value) if value else None


def control_root(
    *,
    default: str | None = None,
    create: bool = False,
    error_cls: type[Exception] = JournalError,
    error_message: str = "Control directory unavailable",
) -> Path:
    value = os.getenv("DELETION_JOURNAL_DIR", default) if default is not None else os.getenv("DELETION_JOURNAL_DIR")
    if not value:
        raise error_cls(error_message)
    root = Path(value)
    if root.is_symlink():
        raise error_cls(error_message)
    if create:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not root.is_dir() or root.is_symlink():
        raise error_cls(error_message)
    return root


def runtime_dir(
    *,
    default: str | None = None,
    create: bool = False,
    error_cls: type[Exception] = JournalError,
    error_message: str = "Control directory unavailable",
) -> Path:
    root = control_root(default=default, create=create, error_cls=error_cls, error_message=error_message)
    directory = root / "runtime"
    if directory.is_symlink():
        raise error_cls(error_message)
    if create:
        directory.mkdir(exist_ok=True, mode=0o700)
    if not directory.is_dir() or directory.is_symlink():
        raise error_cls(error_message)
    return directory


def read_json_nosymlink(path: Path, *, error_cls: type[Exception] = JournalError, error_message: str = "Invalid control file"):
    if path.is_symlink():
        raise error_cls(error_message)
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_json(path: Path, value: object) -> None:
    """Atomically write JSON with file and POSIX directory fsync."""
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=True, sort_keys=True)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
        # Persist the directory entry on the Linux runtime volume as well.
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)
