"""One activation request per desktop launch, scoped to this checkout and Windows session."""
import ctypes
from ctypes import wintypes
from hashlib import sha256
from pathlib import Path
from threading import Thread

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication


class ActivationEvent(QObject):
    requested = Signal()

    def __init__(self, name=None):
        super().__init__()
        if name is None:
            key = sha256(str(Path(__file__).resolve()).casefold().encode()).hexdigest()[:24]
            name = 'Local\\GameBox.Activate.' + key
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        create = self.kernel.CreateEventW
        create.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
        create.restype = wintypes.HANDLE
        ctypes.set_last_error(0)
        self.handle = create(None, False, False, name)
        self.existing = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.waiter = None
        self.closing = False

    def request(self):
        if not self.kernel.SetEvent(wintypes.HANDLE(self.handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def listen(self, activate):
        self.requested.connect(activate, Qt.ConnectionType.QueuedConnection)
        self.waiter = Thread(target=self._wait, daemon=True)
        self.waiter.start()

    def _wait(self):
        while self.kernel.WaitForSingleObject(wintypes.HANDLE(self.handle), 0xffffffff) == 0:
            if self.closing:
                return
            self.requested.emit()

    def close(self):
        if self.waiter:
            self.closing = True
            self.request()
            self.waiter.join()
        self.kernel.CloseHandle(wintypes.HANDLE(self.handle))


def bring_forward(window):
    if window.isMinimized():
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
    target = QApplication.activeModalWidget() or window
    user = ctypes.windll.user32
    if not user.SetForegroundWindow(wintypes.HWND(int(target.winId()))):
        QApplication.alert(target, 3000)
