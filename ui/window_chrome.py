"""Application icon and optional Windows native caption colors."""
import ctypes
from pathlib import Path
import sys

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QDialog, QFileDialog, QMainWindow


APP_ID = 'GameBox.EnjoyGames'
ICON_PATH = Path(__file__).resolve().parent / 'assets' / 'gamebox.ico'


def set_app_identity():
    if sys.platform == 'win32':
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass


class NativeChrome(QObject):
    def __init__(self, app):
        super().__init__(app)
        app.setWindowIcon(QIcon(str(ICON_PATH)))
        self.set_attribute = None
        if sys.platform == 'win32' and sys.getwindowsversion().build >= 22000:
            try:
                self.set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
            except (AttributeError, OSError):
                pass
        app.installEventFilter(self)

    def eventFilter(self, widget, event):
        kind = event.type()
        if kind not in (QEvent.Type.Polish, QEvent.Type.Show, QEvent.Type.ActivationChange):
            return False
        if not isinstance(widget, (QMainWindow, QDialog)) or not widget.isWindow() or isinstance(widget, QFileDialog):
            return False
        if kind == QEvent.Type.Polish:
            widget.setWindowIcon(self.parent().windowIcon())
        elif self.set_attribute is not None and widget.isVisible():
            hwnd = ctypes.c_void_p(int(widget.winId()))
            border = '#416176' if widget.isActiveWindow() else '#2b4050'
            for attribute, color in ((34, border), (35, '#131f2b'), (36, '#e4eff6')):
                rgb = QColor(color)
                value = ctypes.c_uint32(rgb.red() | rgb.green() << 8 | rgb.blue() << 16)
                self.set_attribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
        return False
