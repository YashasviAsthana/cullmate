"""Privacy-safe logging.

Rule: log lines reference files by opaque IDs only. As a safety net, the formatter redacts library
root paths, anything under common removable-media mounts, and any token that looks like a media
filename, including inside exception messages and tracebacks.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys
from pathlib import Path

_MEDIA_EXT = (
    r"jpe?g|jpe|arw|srf|sr2|cr2|cr3|crw|nef|nrw|raf|dng|orf|rw2|pef|srw|x3f|3fr|iiq|rwl|erf|kdc|"
    r"mrw|mos|png|tiff?|heic|heif|webp|bmp|mp4|mov|m4v|avi|mts|m2ts|mkv|3gp|wmv|mpe?g|xmp"
)
_MEDIA_TOKEN_RE = re.compile(r"""[^\s'"<>|]*\.(?:""" + _MEDIA_EXT + r""")\b""", re.IGNORECASE)
# Quoted strings ending in a media extension, even with spaces inside ('DSC 0099 copy.jpg').
_QUOTED_MEDIA_RE = re.compile(r"""(['"])(?:(?!\1)[^\n])*?\.(?:""" + _MEDIA_EXT + r""")\1""", re.IGNORECASE)
_MOUNT_RE = re.compile(r"""(?:/media/|/mnt/|/run/media/|/Volumes/)[^'"\n]*""")

_root_patterns: list[re.Pattern[str]] = []


def register_private_root(path: str | Path) -> None:
    """Any text starting with this path is redacted from logs."""
    s = str(path).rstrip("/\\")
    if not s:
        return
    variants = {s, s.replace("\\", "/"), s.replace("/", "\\")}
    for v in variants:
        _root_patterns.append(re.compile(re.escape(v) + r"""[^'"\n]*"""))


def redact(text: str) -> str:
    for pat in _root_patterns:
        text = pat.sub("<path>", text)
    text = _MOUNT_RE.sub("<path>", text)
    text = _QUOTED_MEDIA_RE.sub("'<file>'", text)
    text = _MEDIA_TOKEN_RE.sub("<file>", text)
    return text


def scrub(text: str, path: str) -> str:
    """Redact an error message produced while handling `path`: removes the exact path, its file
    name and stem (handles names with spaces), then applies the generic redaction."""
    p = str(path)
    name = re.split(r"[\\/]", p)[-1]
    stem = name.rsplit(".", 1)[0]
    for s in sorted({p, name, stem}, key=len, reverse=True):
        if len(s) >= 3:
            text = text.replace(s, "<file>")
    return redact(text)


class PrivacyFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


_configured = False


def setup_logging(log_dir: Path, verbose: bool = False, quiet: bool = False) -> None:
    global _configured
    if _configured:
        return
    _configured = True
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = PrivacyFormatter("%(asctime)s %(levelname)-5s %(name)s: %(message)s", "%H:%M:%S")

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    fh = logging.handlers.RotatingFileHandler(
        log_dir / "cullmate.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    root.addHandler(fh)

    ch = logging.StreamHandler(sys.stderr)
    ch.setLevel(logging.DEBUG if verbose else logging.WARNING if quiet else logging.INFO)
    ch.setFormatter(fmt)
    root.addHandler(ch)

    # Third-party loggers can echo paths or be noisy; keep them quiet.
    for noisy in ("exifread", "PIL", "uvicorn.access", "multipart", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
