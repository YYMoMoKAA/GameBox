from PySide6.QtCore import QEasingCurve, QEvent, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QFrame, QVBoxLayout, QWidget

from .widgets import button, scroll


class Navigation(QFrame):
    WIDTH = 190
    EDGE_WIDTH = 10
    EDGE_HEIGHT = 52
    OPEN_MS = 220
    CLOSE_MS = 180
    HOVER_MS = 110
    LEAVE_MS = 230

    def __init__(self, parent, names, navigate, current):
        super().__init__(parent)
        self.current = current
        self.setObjectName('Drawer')
        self.setStyleSheet("""
            QFrame#Drawer {background:#182632;border:1px solid #334555;border-radius:9px}
            QFrame#NavDivider {background:#304250;border:0}
            QPushButton {text-align:left;background:transparent;border:1px solid transparent;
                         border-radius:5px;padding:0 10px;min-height:30px;max-height:30px;color:#d6e4ef}
            QPushButton:hover {background:#203442}
            QPushButton:checked {color:#85d4e9;background:#1d303e}
            QPushButton:focus {border-color:#638a9a}
            QScrollArea, QWidget#NavItems {background:transparent;border:0}
        """)
        self.edge = button('', self.open, 'NavEdge')
        self.edge.setParent(parent)
        self.edge.setAccessibleName('打开页面导航')
        self.edge.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.edge.setStyleSheet("""
            QPushButton#NavEdge {background:transparent;border:0;padding:0}
            QFrame#NavHandle {background:#6da5ba;border:0;border-radius:4px}
            QFrame#NavHandle[highlighted="true"] {background:#85bfd2}
        """)
        self.handle = QFrame(self.edge)
        self.handle.setObjectName('NavHandle')
        self.handle.setGeometry(1, 4, 8, 44)
        self.handle.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        body = QVBoxLayout(self)
        body.setContentsMargins(7, 7, 7, 7)
        items = QWidget()
        items.setObjectName('NavItems')
        links = QVBoxLayout(items)
        links.setContentsMargins(0, 0, 0, 0)
        links.setSpacing(2)
        self.links = {}
        for index, (key, name) in enumerate([(None, '游戏总览'), *names.items(), ('settings', '设置')]):
            if index == 1 or key == 'settings':
                divider = QFrame()
                divider.setObjectName('NavDivider')
                divider.setFixedHeight(1)
                links.addSpacing(3)
                links.addWidget(divider)
                links.addSpacing(3)
            def choose(checked=False, target=key):
                navigate(target)
                self.dismiss_now()
            item = button(name, choose)
            item.setCheckable(True)
            item.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self.links[key] = item
            links.addWidget(item)
        viewport = scroll(items)
        viewport.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body.addWidget(viewport)
        for item in self.links.values():
            item.ensurePolished()
        self.preferred_height = links.sizeHint().height() + 16

        self.progress = 0.0
        self.opening = False
        self.explicit_close = False
        self.animation = QVariantAnimation(self)
        self.animation.valueChanged.connect(self.position_panel)
        self.animation.finished.connect(self.finish_slide)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.open)
        self.dismiss = QTimer(self)
        self.dismiss.setSingleShot(True)
        self.dismiss.timeout.connect(self.dismiss_if_outside)
        self.edge.installEventFilter(self)
        parent.installEventFilter(self)
        self.escape = QShortcut(QKeySequence('Esc'), parent)
        self.escape.activated.connect(self.dismiss_now)
        self.escape.setEnabled(False)
        self.hide()

    def position_panel(self, progress):
        self.progress = progress
        root = self.parentWidget()
        height = min(self.preferred_height, max(0, root.height() - 16))
        travel = self.WIDTH + self.EDGE_WIDTH
        self.setGeometry(root.width() - round(travel * progress), (root.height() - height) // 2,
                         self.WIDTH, height)

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.position_panel(self.progress)
            self.edge.setGeometry(obj.width() - self.EDGE_WIDTH, (obj.height() - self.EDGE_HEIGHT) // 2,
                                  self.EDGE_WIDTH, self.EDGE_HEIGHT)
            self.edge.raise_()
        elif obj is self.edge:
            if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                highlighted = self.edge.underMouse() or self.edge.hasFocus()
                self.handle.setProperty('highlighted', highlighted)
                self.handle.style().unpolish(self.handle)
                self.handle.style().polish(self.handle)
                self.handle.update()
            if event.type() == QEvent.Type.Enter:
                self.dismiss.stop()
                if self.isVisible():
                    self.open()
                else:
                    self.delay.start(self.HOVER_MS)
            elif event.type() == QEvent.Type.Leave:
                self.delay.stop()
                self.schedule_dismiss()
        return super().eventFilter(obj, event)

    def open(self):
        self.delay.stop()
        self.dismiss.stop()
        self.explicit_close = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.escape.setEnabled(True)
        self.update_selection()
        self.slide(True)

    def update_selection(self):
        for key, link in self.links.items():
            link.setChecked(key == self.current())

    def dismiss_now(self):
        self.delay.stop()
        self.dismiss.stop()
        self.explicit_close = True
        self.escape.setEnabled(False)
        self.update_selection()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.slide(False)

    def schedule_dismiss(self):
        if self.opening and not self.explicit_close:
            self.dismiss.start(self.LEAVE_MS)

    def dismiss_if_outside(self):
        if not self.underMouse() and not self.edge.underMouse():
            self.slide(False)

    def slide(self, opened):
        if self.opening == opened:
            return
        self.opening = opened
        self.animation.stop()
        target = float(opened)
        distance = abs(target - self.progress)
        if opened:
            self.show()
            self.raise_()
            self.edge.raise_()
        if not distance:
            self.finish_slide()
            return
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic if opened else QEasingCurve.Type.InOutCubic)
        self.animation.setDuration(max(1, round(distance * (self.OPEN_MS if opened else self.CLOSE_MS))))
        self.animation.setStartValue(self.progress)
        self.animation.setEndValue(target)
        self.animation.start()

    def finish_slide(self):
        if not self.opening:
            self.hide()
            self.escape.setEnabled(False)

    def enterEvent(self, event):
        if not self.explicit_close:
            self.open()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self.edge.underMouse():
            self.schedule_dismiss()
        super().leaveEvent(event)
