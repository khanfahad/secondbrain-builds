"""Process-level network egress guard.

Inside ``no_egress()`` any attempt to open a socket to a non-loopback address raises
``EgressBlocked``. Unix sockets and 127.0.0.0/8 / ::1 are allowed, so a local Ollama
keeps working. Used by the clinical airgap so that even a bug elsewhere cannot send
a clinical payload off the machine while it is being handled.
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import threading
from collections.abc import Iterator
from typing import Any


class EgressBlocked(ConnectionError):
    pass


_lock = threading.RLock()
_depth = 0
_orig_connect: Any = None
_orig_connect_ex: Any = None
_orig_create_connection: Any = None


def _is_loopback(host: Any) -> bool:
    if not isinstance(host, str):
        return False
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False  # a hostname other than localhost: refuse rather than resolve


def _check(address: Any, family: int | None) -> None:
    if family == getattr(socket, "AF_UNIX", object()):
        return
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        raise EgressBlocked("network egress blocked: clinical airgap is active")


def _guarded_connect(self: socket.socket, address: Any) -> None:
    _check(address, self.family)
    _orig_connect(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> int:
    _check(address, self.family)
    result: int = _orig_connect_ex(self, address)
    return result


def _guarded_create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
    _check(address, None)
    sock: socket.socket = _orig_create_connection(address, *args, **kwargs)
    return sock


@contextlib.contextmanager
def no_egress() -> Iterator[None]:
    global _depth, _orig_connect, _orig_connect_ex, _orig_create_connection
    with _lock:
        if _depth == 0:
            _orig_connect = socket.socket.connect
            _orig_connect_ex = socket.socket.connect_ex
            _orig_create_connection = socket.create_connection
            setattr(socket.socket, "connect", _guarded_connect)  # noqa: B010
            setattr(socket.socket, "connect_ex", _guarded_connect_ex)  # noqa: B010
            socket.create_connection = _guarded_create_connection
        _depth += 1
    try:
        yield
    finally:
        with _lock:
            _depth -= 1
            if _depth == 0:
                setattr(socket.socket, "connect", _orig_connect)  # noqa: B010
                setattr(socket.socket, "connect_ex", _orig_connect_ex)  # noqa: B010
                socket.create_connection = _orig_create_connection


def egress_guard_active() -> bool:
    return _depth > 0
