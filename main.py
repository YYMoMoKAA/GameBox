"""启动 GUI；--inspect 禁用全部真实启动和控制操作。"""
import argparse
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from ui.theme import apply_theme
from ui.window import MainWindow
from ui.window_chrome import NativeChrome, set_app_identity


def main():
    parser = argparse.ArgumentParser(description='多游戏日常助手')
    parser.add_argument('--inspect', action='store_true', help='只读界面检查，禁用启动和停止')
    args = parser.parse_args()
    set_app_identity()
    app = QApplication(sys.argv[:1])
    activation = None
    if sys.platform == 'win32' and not args.inspect:
        from ui.startup_window import ActivationEvent, bring_forward
        activation = ActivationEvent()
    try:
        if activation and activation.existing:
            activation.request()
            return 0
        chrome = NativeChrome(app)
        apply_theme(app)
        window = MainWindow(inspect=args.inspect)
        window.show()
        if activation:
            def activate():
                bring_forward(window)
            activation.listen(activate)
            QTimer.singleShot(0, activate)
        return app.exec()
    finally:
        if activation:
            activation.close()


if __name__ == '__main__':
    sys.exit(main())
