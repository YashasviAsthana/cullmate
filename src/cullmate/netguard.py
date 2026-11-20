"""Hard guarantee: the cullmate process makes no outgoing network connections.

A Python audit hook refuses every DNS lookup and every socket connect/send to a non-loopback address.
The only exception is a checksum-pinned model download, which runs inside `allow_downloads()` (on the
thread doing the download, nowhere else). Loopback (the local UI on 127.0.0.1) and local unix sockets are
always allowed. Audit hooks cannot be removed once installed, so nothing can switch this off later.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import sys
import threading
from contextlib import contextmanager
from typing import Iterator

log = logging.getLogger(__name__)

_local = threading.local()
_installed = False
_lock = threading.Lock()
_LOCAL_NAMES = {None, "", "localhost", "localhost.localdomain", "ip6-localhost"}


class NetworkBlocked(PermissionError):
    pass


def _loopback(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _hook(event: str, args: tuple) -> None:
    if not event.startswith("socket.") or getattr(_local, "allow", 0) > 0:
        return
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        sock, addr = args[0], args[1] if len(args) > 1 else None
        if getattr(sock, "family", None) not in (socket.AF_INET, socket.AF_INET6) or addr is None:
            return  # unix sockets and the like: local by definition
        host = addr[0] if isinstance(addr, tuple) else addr
    else:
        return
    if _loopback(host):
        return
    log.warning("blocked an outgoing network call (%s): cullmate works offline", event)
    raise NetworkBlocked("network access is disabled in cullmate (everything runs locally)")


def install() -> None:
    """Install once per process (idempotent)."""
    global _installed
    with _lock:
        if _installed:
            return
        sys.addaudithook(_hook)
        _installed = True
    log.debug("network guard installed: only loopback and pinned model downloads are allowed")


def installed() -> bool:
    return _installed


@contextmanager
def allow_downloads() -> Iterator[None]:
    """Let THIS thread reach the network for a checksum-pinned model download."""
    _local.allow = getattr(_local, "allow", 0) + 1
    try:
        yield
    finally:
        _local.allow -= 1
