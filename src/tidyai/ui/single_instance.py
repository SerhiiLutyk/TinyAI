"""Let a second start bring the running window forward instead of complaining."""

from __future__ import annotations

import time
from collections.abc import Callable

from loguru import logger
from PySide6.QtCore import QObject, QSharedMemory
from PySide6.QtNetwork import QLocalServer, QLocalSocket

SERVER_NAME = "TidyAI-show-v1"
_SINGLE_INSTANCE_KEY = "TidyAI-single-instance-v1"


class SingleInstanceGuard:
    """Prevents two copies from mutating the same database concurrently."""

    def __init__(self, key: str = _SINGLE_INSTANCE_KEY) -> None:
        self._memory = QSharedMemory(key)
        self._held = False

    def acquire(self) -> bool:
        if self._memory.attach():
            self._memory.detach()
            return False
        self._held = self._memory.create(1)
        return self._held

    def release(self) -> None:
        if self._held and self._memory.isAttached():
            self._memory.detach()
        self._held = False


def acquire_instance(guard: SingleInstanceGuard, *, wait_s: float = 0.0) -> bool:
    """Take the single-instance lock, optionally waiting for a closing copy."""
    deadline = time.monotonic() + wait_s
    while not guard.acquire():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


def ask_to_show(name: str = SERVER_NAME, *, timeout_ms: int = 700) -> bool:
    """``True`` when a running copy received the request."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(timeout_ms):
        return False
    socket.disconnectFromServer()
    return True


def listen_for_show(
    parent: QObject, show: Callable[[], None], name: str = SERVER_NAME
) -> QLocalServer | None:
    """Call ``show`` whenever another copy asks.  Only this user may connect."""
    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(name)
    if not server.listen(name):
        logger.debug("Cannot listen for later starts: {}", server.errorString())
        return None

    def accept() -> None:
        while (connection := server.nextPendingConnection()) is not None:
            connection.deleteLater()
            show()

    server.newConnection.connect(accept)
    return server
