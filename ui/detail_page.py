"""Shared dialog styling and small controls for the automated-game detail pages."""

from math import ceil

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QComboBox, QLabel, QMessageBox, QPushButton, QToolTip
from .theme import TOOLTIP_STYLE


class PlanPicker(QComboBox):
    def __init__(self):
        super().__init__()
        self.view().setMouseTracking(True)
        self.view().setStyleSheet("""
            QListView { background: #15222e; color: #f2f6fc; border: 1px solid #657585; padding: 3px; }
            QListView::item { padding: 5px 8px; min-height: 23px; }
            QListView::item:hover { background: #263440; }
            QListView::item:selected { background: #344856; color: #f2f6fc; }
        """)

    def wheelEvent(self, event):
        event.ignore()


class PlanButton(QPushButton):
    def __init__(self, text):
        super().__init__(text)
        self.tip = None

    def show_tip(self):
        if self.tip is None:
            self.tip = QLabel(self, Qt.WindowType.ToolTip | Qt.WindowType.WindowTransparentForInput)
            self.tip.setObjectName('PlanToolTip')
            self.tip.setStyleSheet(TOOLTIP_STYLE)
            self.tip.setFont(QToolTip.font())
            self.tip.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.tip_timer = QTimer(self.tip)
            self.tip_timer.setSingleShot(True)
            self.tip_timer.timeout.connect(self.tip.hide)
        self.tip.setText(self.toolTip())
        self.tip.ensurePolished()
        size = self.tip.sizeHint()
        top = self.mapToGlobal(QPoint(0, 0))
        rect = QRect(top + QPoint((self.width() - size.width()) // 2, -size.height() - 6), size)
        QToolTip.hideText()
        self.tip.setGeometry(rect)
        self.tip.show()
        self.tip_timer.start(10_000)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip and self.toolTip():
            self.show_tip()
            return True
        if self.tip is not None and event.type() in (
                QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.WindowDeactivate,
                QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress, QEvent.Type.ToolTipChange):
            self.tip.hide()
        return super().event(event)

STYLE = """
QWidget#Library QLabel#M9ATitle { font-size: 23px; font-weight: 600; }
QWidget#Library QLabel#M9AHeading { font-size: 17px; font-weight: 600; }
QWidget#Library QLabel#M9AMuted { color: #9eb3c6; font-size: 14px; }
QWidget#Library QFrame#M9ADivider { background: #374859; border: none; }
QWidget#Library QFrame#M9AFooter {
    background: #202e3d; border-bottom-left-radius: 11px; border-bottom-right-radius: 11px;
}
QWidget#Library QComboBox#M9APlan {
    background: #13212d; color: #f2f6fc; border: 1px solid #657585;
    border-radius: 7px; padding: 0 10px; font-size: 16px; min-height: 40px;
}
QWidget#Library QComboBox#M9APlan::drop-down { border: none; width: 25px; }
QWidget#Library QComboBox#M9APlan::down-arrow {
    image: url(__CHEVRON__); width: 16px; height: 16px;
}
QWidget#Library QComboBox#M9APlan { selection-background-color: #344856; }
QWidget#Library QComboBox#M9APlan:disabled { color: #82939f; border-color: #435361; }
QWidget#Library QPushButton#M9ATool {
    border: 1px solid #657585; background: #263440; font-size: 16px; min-height: 36px;
}
QWidget#Library QPushButton#M9ATool { min-width: 40px; max-width: 40px; font-size: 21px; }
QWidget#Library QPushButton#M9ATool:hover {
    background: #344856;
}
QWidget#Library QPushButton#M9ATool:disabled {
    color: #82939f; background: #202c38; border-color: #435361;
}
QWidget#Library QPushButton#M9AHistory { color: #5dd9ff; background: transparent; border: none; min-height: 38px; }
QWidget#Library QPushButton#M9AHistory:hover, QWidget#Library QPushButton#M9AHistory:focus { color: white; text-decoration: underline; }
QWidget#Library QPushButton#M9AHistory:pressed { color: #9eb3c6; }
"""

DIALOG_STYLE = """
QDialog { background: #202e3d; }
QDialog QLabel { color: #f2f6fc; }
QDialog QLabel#M9AMuted { color: #9eb3c6; }
QDialog QLabel#M9ATitle { font-size: 23px; font-weight: 600; }
QDialog QLabel#M9AHeading { font-size: 16px; font-weight: 600; }
QDialog QFrame#DiagnosticSummary { background: #13212d; border: 1px solid #374859; border-radius: 8px; }
QDialog QFrame#M9ADivider { background: #374859; border: none; }
QDialog QDialogButtonBox { background: transparent; border: none; }
QDialog QPushButton { background: #263440; color: #f2f6fc; border: 1px solid #657585;
    border-radius: 7px; padding: 0 12px; min-height: 32px; }
QDialog QPushButton:hover:enabled { background: #344856; }
QDialog QPushButton:pressed:enabled { background: #1c2833; }
QDialog QPushButton:focus:enabled { border-color: #a0e5ff; }
QDialog QPushButton:disabled { background: #202c38; color: #82939f; border-color: #435361; }
QDialog QPushButton[dialogPrimary="true"]:enabled {
    background: #7ddcff; color: #102531; border-color: #7ddcff;
}
QDialog QPushButton[dialogPrimary="true"]:hover:enabled { background: #afeaff; }
QDialog QPushButton[dialogPrimary="true"]:pressed:enabled { background: #51b9df; }
QDialog QPushButton[dialogPrimary="true"]:focus:enabled { border-color: #f2f6fc; }
QDialog QPushButton#HistoryLink { text-align: left; }
QDialog QPlainTextEdit, QDialog QTextEdit, QDialog QLineEdit, QDialog QComboBox {
    background: #13212d; color: #f2f6fc; border: 1px solid #657585;
    border-radius: 6px; selection-background-color: #344856;
}
QDialog QComboBox QAbstractItemView { background: #13212d; selection-background-color: #344856; }
QDialog QTabBar::tab { background: #263440; color: #9eb3c6; padding: 7px 14px; }
QDialog QTabBar::tab:selected { color: #f2f6fc; border-bottom: 2px solid #5dd9ff; }
"""

HISTORY_STYLE = """
QDialog QLabel#Hint { color: #9eb3c6; }
QDialog QTabWidget::pane {
    background: #13212d; border: 1px solid #374859; border-radius: 6px;
}
QDialog QTabWidget > QStackedWidget { background: #13212d; }
QDialog QTabBar::tab:hover { background: #344856; }
QDialog QTabBar::tab:selected { background: #13212d; }
QDialog QTabWidget QPlainTextEdit { border: none; }
QDialog QScrollArea { background: #13212d; border: none; }
QDialog QScrollBar { background: #13212d; border: none; }
QDialog QScrollBar::handle { background: #435a70; border-radius: 3px; }
QDialog QScrollBar::handle:hover { background: #657585; }
QDialog QScrollBar::add-page, QDialog QScrollBar::sub-page { background: transparent; }
QDialog QScrollBar::add-line, QDialog QScrollBar::sub-line { height: 0px; width: 0px; }
QDialog QComboBox:focus { border-color: #5dd9ff; }
QDialog QComboBox QAbstractItemView {
    background: #13212d; border: 1px solid #657585; color: #f2f6fc;
}
QDialog QComboBox QAbstractItemView::item:selected { background: #344856; color: #f2f6fc; }
QDialog QComboBox QAbstractItemView::item:hover { background: #263440; }
QDialog QComboBox::down-arrow {
    image: url(__CHEVRON__); width: 14px; height: 14px;
}
"""


def apply_dialog_theme(dialog, extra_style=''):
    # Palette covers native surfaces that do not paint through a QSS rule.
    palette = dialog.palette()
    for role, color in (
            (QPalette.ColorRole.Window, '#202e3d'), (QPalette.ColorRole.Base, '#13212d'),
            (QPalette.ColorRole.AlternateBase, '#15222e'), (QPalette.ColorRole.Button, '#263440'),
            (QPalette.ColorRole.WindowText, '#f2f6fc'), (QPalette.ColorRole.Text, '#f2f6fc'),
            (QPalette.ColorRole.ButtonText, '#f2f6fc'), (QPalette.ColorRole.Highlight, '#344856'),
            (QPalette.ColorRole.HighlightedText, '#f2f6fc'), (QPalette.ColorRole.Mid, '#374859'),
            (QPalette.ColorRole.Dark, '#13212d'), (QPalette.ColorRole.Light, '#657585')):
        palette.setColor(role, QColor(color))
    dialog.setPalette(palette)
    dialog.setStyleSheet(DIALOG_STYLE + extra_style)


def apply_message_theme(dialog):
    apply_dialog_theme(dialog)
    symbol = {
        QMessageBox.Icon.Information: 'i', QMessageBox.Icon.Question: '?',
        QMessageBox.Icon.Warning: '!', QMessageBox.Icon.Critical: '×',
    }.get(dialog.icon())
    if symbol is None:
        return
    size = 32
    ratio = dialog.devicePixelRatioF()
    pixels = ceil(size * ratio)
    icon = QPixmap(pixels, pixels)
    icon.setDevicePixelRatio(ratio)
    icon.fill(Qt.GlobalColor.transparent)
    rect = QRectF(1, 1, size - 2, size - 2)
    with QPainter(icon) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor('#13212d'))
        painter.setPen(QColor('#5dd9ff'))
        painter.drawEllipse(rect)
        font = dialog.font()
        font.setPixelSize(22)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, symbol)
    dialog.setIconPixmap(icon)


def history_picker(dialog):
    picker = QComboBox(dialog)
    popup = picker.view().window()
    # Qt paints the dropdown in a separate popup.
    if popup.windowType() == Qt.WindowType.Popup:
        popup.setPalette(dialog.palette())
        popup.setObjectName('HistoryPickerPopup')
        popup.setStyleSheet('QFrame#HistoryPickerPopup { background: #13212d; border: none; }')
    return picker
