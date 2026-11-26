"""Let a second start bring the running window forward instead of complaining."""

from __future__ import annotations

from collections.abc import Callable

from loguru import logger
from PySide6.QtCore import QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket

SERVER_NAME = "TidyAI-show-v1"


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
