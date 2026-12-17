"""Isolated Windows activation events and offscreen window states."""
import os
import unittest
import time
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget
from ui.startup_window import ActivationEvent, bring_forward


class StartupWindowTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def test_second_launch_signals_primary_once(self):
        name = 'GameBox.Test.' + uuid4().hex
        first = ActivationEvent(name)
        self.addCleanup(first.close)
        second = ActivationEvent(name)
        self.addCleanup(second.close)
        self.assertFalse(first.existing)
        self.assertTrue(second.existing)
        received = []
        second.request()  # Can arrive before the first window finishes opening.
        first.listen(lambda: received.append(True))
        deadline = time.monotonic() + 2
        while not received and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertEqual(received, [True])

    def test_restore_preserves_maximized_state_and_refusal_alerts(self):
        window = QWidget()
        self.addCleanup(window.close)
        with patch('ui.startup_window.ctypes.windll.user32.SetForegroundWindow') as focus, patch.object(
                QApplication, 'alert') as alert:
            window.show()
            focus.return_value = True
            bring_forward(window)
            focus.assert_called_once()
            alert.assert_not_called()
            window.showMaximized()
            window.showMinimized()
            focus.return_value = False
            bring_forward(window)
            self.assertTrue(window.isMaximized())
            self.assertFalse(window.isMinimized())
            self.assertFalse(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            alert.assert_called_once_with(window, 3000)
