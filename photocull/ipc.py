"""Single-instance IPC via Unix domain socket.

Client side: try_send(path, recursive) — connect, send JSON, exit. No path
only raises the running window.
Server side: IPCServer — listens with QSocketNotifier (non-blocking, Qt event loop).
"""

import json
import socket
from pathlib import Path

from PyQt6.QtCore import QObject, QSocketNotifier, pyqtSignal

from .paths import SOCKET as SOCKET_PATH


def try_send(path: Path | None, recursive: bool = False) -> bool:
    """Send an open request to a running instance. Returns True if delivered."""
    request = ({"action": "open", "path": str(path), "recursive": recursive} if path
               else {"action": "raise"})
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(0.5)
        sock.connect(str(SOCKET_PATH))
        msg = json.dumps(request) + "\n"
        sock.sendall(msg.encode())
        sock.close()
        return True
    except OSError:
        return False


class IPCServer(QObject):
    open_path = pyqtSignal(str, bool)  # absolute path string, with subfolders
    raise_window = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._server: socket.socket | None = None
        self._notifier: QSocketNotifier | None = None
        self._clients: dict[int, socket.socket] = {}
        self._client_notifiers: dict[int, QSocketNotifier] = {}
        self._buffers: dict[int, bytes] = {}

    def start(self) -> None:
        # Only a socket nobody answers is stale — otherwise this would steal the
        # running instance's handoffs and unlink it on quit.
        if SOCKET_PATH.exists():
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            probe.settimeout(0.2)
            try:
                probe.connect(str(SOCKET_PATH))
            except OSError:
                SOCKET_PATH.unlink(missing_ok=True)
            else:
                return   # another instance owns it; run without IPC
            finally:
                probe.close()

        # A path over the AF_UNIX limit (about 107 bytes) or a read-only dir
        # makes bind fail. Handoffs are a convenience, so carry on without.
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
            server.bind(str(SOCKET_PATH))
            server.listen(5)
        except OSError:
            server.close()
            return
        server.setblocking(False)
        self._server = server

        self._notifier = QSocketNotifier(
            self._server.fileno(),
            QSocketNotifier.Type.Read,
            self,
        )
        self._notifier.activated.connect(self._accept)

    def stop(self) -> None:
        if self._notifier:
            self._notifier.setEnabled(False)
        for fd, notifier in self._client_notifiers.items():
            notifier.setEnabled(False)
        for client in self._clients.values():
            try:
                client.close()
            except OSError:
                pass
        if self._server:
            self._server.close()
            SOCKET_PATH.unlink(missing_ok=True)   # only the owner removes it

    def _accept(self) -> None:
        try:
            client, _ = self._server.accept()
            client.setblocking(False)
            fd = client.fileno()
            self._clients[fd] = client
            self._buffers[fd] = b""
            notifier = QSocketNotifier(fd, QSocketNotifier.Type.Read, self)
            notifier.activated.connect(lambda _fd=fd: self._read(_fd))
            self._client_notifiers[fd] = notifier
        except OSError:
            pass

    def _read(self, fd: int) -> None:
        client = self._clients.get(fd)
        if client is None:
            return
        try:
            chunk = client.recv(4096)
        except OSError:
            self._close(fd)
            return

        if not chunk:
            self._close(fd)
            return

        self._buffers[fd] += chunk
        if b"\n" in self._buffers[fd]:
            line, _, _ = self._buffers[fd].partition(b"\n")
            self._close(fd)
            self._handle(line)

    def _handle(self, line: bytes) -> None:
        try:
            msg = json.loads(line.decode())
        except (json.JSONDecodeError, UnicodeDecodeError):
            return
        if msg.get("action") == "open" and "path" in msg:
            # A client from before the flag sends none: a flat open.
            self.open_path.emit(msg["path"], bool(msg.get("recursive", False)))
        elif msg.get("action") == "raise":
            self.raise_window.emit()

    def _close(self, fd: int) -> None:
        if fd in self._client_notifiers:
            self._client_notifiers[fd].setEnabled(False)
            del self._client_notifiers[fd]
        if fd in self._clients:
            try:
                self._clients[fd].close()
            except OSError:
                pass
            del self._clients[fd]
        self._buffers.pop(fd, None)
