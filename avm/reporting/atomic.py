"""Atomic output replacement.

Files are written to a temporary sibling and moved into place with
``os.replace`` (atomic on POSIX and Windows within one volume), so a reader
never sees a half-written workbook, JSON or CSV.  ``replace_dir`` swaps a
staged output directory into place (C.10 / WP9: write ``output.tmp/``, rename).
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path


@contextlib.contextmanager
def atomic_path(path: str | os.PathLike[str]) -> Iterator[Path]:
    """Yield a temporary path next to ``path``; on success move it onto ``path``.

    On an exception the temporary file is removed and ``path`` is untouched.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    os.close(fd)
    tmp_path = Path(tmp)
    try:
        yield tmp_path
        os.chmod(tmp_path, 0o666 & ~_umask())  # mkstemp creates 0600; outputs get the normal file mode
        os.replace(tmp_path, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp_path.unlink()
        raise


def _umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


def write_bytes(path: str | os.PathLike[str], data: bytes) -> Path:
    """Atomically write ``data`` to ``path``."""
    with atomic_path(path) as tmp:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    return Path(path)


def write_text(path: str | os.PathLike[str], text: str) -> Path:
    """Atomically write UTF-8 ``text`` to ``path`` (``\\n`` line endings, no translation)."""
    return write_bytes(path, text.encode("utf-8"))


def _leftovers(target: Path) -> list[Path]:
    """``.{name}.old.*`` copies of ``target`` (the previous folder moved aside by a swap), oldest first."""
    found = [p for p in target.parent.glob(f".{target.name}.old.*") if p.is_dir()]
    return sorted(found, key=lambda p: p.stat().st_mtime)


def swap_dir(staging: str | os.PathLike[str], target: str | os.PathLike[str]) -> Path | None:
    """Move a fully written ``staging`` directory onto ``target``; return where the previous ``target`` went.

    The previous folder is renamed aside (``.{name}.old.{pid}``) and returned, or ``None`` when there was
    none.  It is kept until the caller calls ``discard_dir`` (after the run is recorded) or
    ``restore_dir`` (to roll back).  If the second rename fails, the previous folder is put back and
    the error re-raised.
    """
    staging, target = Path(staging), Path(target)
    if not staging.is_dir():
        raise FileNotFoundError(staging)
    old = None
    if target.exists():
        old = target.with_name(f".{target.name}.old.{os.getpid()}")
        if old.exists():
            shutil.rmtree(old)
        os.replace(target, old)
    try:
        os.replace(staging, target)
    except BaseException:
        if old is not None:
            os.replace(old, target)
        raise
    return old


def restore_dir(target: str | os.PathLike[str], old: str | os.PathLike[str]) -> None:
    """Roll back a swap: remove the new ``target`` and move ``old`` back into its place."""
    target, old = Path(target), Path(old)
    if target.exists():
        shutil.rmtree(target)
    os.replace(old, target)


def discard_dir(old: str | os.PathLike[str] | None) -> None:
    """Delete the folder a swap moved aside (no-op for ``None``)."""
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)


def recover_dir(target: str | os.PathLike[str], is_committed: Callable[[Path], bool]) -> str:
    """Repair a swap that a crash interrupted.  Returns ``"none"``, ``"restored"`` or ``"cleaned"``.

    * no ``.{name}.old.*`` leftover: nothing to do;
    * ``target`` missing (killed between the two renames): the newest leftover is moved back;
    * ``target`` present and ``is_committed(target)`` true (the new output was recorded, only the
      cleanup was interrupted): the leftovers are deleted;
    * ``target`` present and not committed: the new folder is removed and the newest leftover restored.

    Older leftovers are always deleted.  Call only while no other process can swap ``target``.
    """
    target = Path(target)
    leftovers = _leftovers(target)
    if not leftovers:
        return "none"
    newest = leftovers.pop()
    if target.exists() and is_committed(target):
        for p in leftovers + [newest]:
            shutil.rmtree(p, ignore_errors=True)
        return "cleaned"
    if target.exists():
        shutil.rmtree(target)
    os.replace(newest, target)
    for p in leftovers:
        shutil.rmtree(p, ignore_errors=True)
    return "restored"


def replace_dir(staging: str | os.PathLike[str], target: str | os.PathLike[str]) -> Path:
    """Move a fully written ``staging`` directory onto ``target`` (``swap_dir`` then ``discard_dir``)."""
    discard_dir(swap_dir(staging, target))
    return Path(target)


__all__ = ["atomic_path", "discard_dir", "recover_dir", "replace_dir", "restore_dir", "swap_dir", "write_bytes",
           "write_text"]
