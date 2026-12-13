"""Hard guarantee: cullmate never changes anything inside a library root.

Originals are read-only to cullmate. Every write (thumbnails, previews, exports) goes through
`check_write()`, which refuses any target inside a protected root. The protected list travels in an
environment variable so spawned worker processes enforce it too.

One exception, chosen by the user (2026-11-15) so retouched versions are easy to find: a retouched copy is
saved next to its original, in a folder named "retouched" inside the photo's own folder, under the original's
file name. `check_retouch_write()` allows exactly that (a JPEG, or cullmate's marker file, directly inside a
"retouched" folder) and nothing else; callers also refuse to overwrite any file cullmate did not create there.
"""

from __future__ import annotations

import os
from pathlib import Path

_ENV = "CULLMATE_PROTECTED_ROOTS"
_SEP = "\n"  # not os.pathsep: folder names may contain ":" on Linux and ";" on Windows
RETOUCH_DIR = "retouched"
RETOUCH_MARKER = ".cullmate-retouch.json"  # lists the files cullmate created in a retouch folder


class UnsafeWriteError(PermissionError):
    pass


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(p))))


def _forms(p: str | Path) -> set[str]:
    """The path as written and with links resolved. On Windows a mapped drive resolves to its network address, but
    only while it is connected, so one form alone could stop matching when a drive comes or goes."""
    return {os.path.normcase(os.path.abspath(str(p))), _norm(p)}


def protect(root: str | Path) -> None:
    roots = set(filter(None, os.environ.get(_ENV, "").split(_SEP)))
    roots |= _forms(root)
    os.environ[_ENV] = _SEP.join(sorted(roots))


def protected_roots() -> list[str]:
    return [r for r in os.environ.get(_ENV, "").split(_SEP) if r]


def is_inside(path: str | Path, root: str) -> bool:
    r = os.path.normcase(root).rstrip(os.sep) + os.sep
    return any((p.rstrip(os.sep) + os.sep).startswith(r) for p in _forms(path))


def check_write(path: str | Path) -> None:
    """Raise if `path` (or its resolved location) is inside any library root."""
    for root in protected_roots():
        if is_inside(path, root):
            raise UnsafeWriteError("refusing to write inside a library folder; originals are read-only to cullmate")


def check_retouch_write(path: str | Path) -> None:
    """Like check_write, but inside a library root it allows a retouched copy: a .jpg/.jpeg file (or cullmate's
    marker file) directly inside a folder named "retouched". Never a link, never a folder, never anything else."""
    p = os.path.abspath(str(path))
    if not any(is_inside(p, root) for root in protected_roots()):
        return
    parent, name = os.path.split(p)
    ok_name = name == RETOUCH_MARKER or os.path.splitext(name)[1].lower() in (".jpg", ".jpeg")
    in_retouch_dir = (os.path.basename(parent).lower() == RETOUCH_DIR
                      and os.path.basename(os.path.realpath(parent)).lower() == RETOUCH_DIR)
    if not (ok_name and in_retouch_dir) or os.path.islink(p) or os.path.isdir(p):
        raise UnsafeWriteError("refusing to write inside a library folder; only retouched copies may be saved there, "
                               "in a 'retouched' folder")
