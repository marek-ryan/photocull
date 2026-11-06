import time

from PyQt6.QtWidgets import QApplication

from photocull.ipc import IPCServer, try_send


def opened(server: IPCServer) -> list:
    got = []
    server.open_path.connect(lambda path, recursive: got.append((path, recursive)))
    return got


def test_an_open_request_carries_the_subfolder_flag(qapp):
    server = IPCServer()
    got = opened(server)
    server._handle(b'{"action": "open", "path": "/p/a", "recursive": true}')
    server._handle(b'{"action": "open", "path": "/p/b"}')   # a client from before the flag
    server._handle(b'{"action": "open", "path": "/p/c", "recursive": "yes"}')
    assert got == [("/p/a", True), ("/p/b", False), ("/p/c", True)]


def test_a_handoff_reaches_the_running_window(qapp, folder):
    server = IPCServer()
    got = opened(server)
    server.start()
    try:
        assert try_send(folder, recursive=True)
        deadline = time.monotonic() + 3
        while not got and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
    finally:
        server.stop()
    assert got == [(str(folder), True)]
