"""Overview-only presentation; daily adapters and detail-page styling stay separate."""
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QLabel, QGridLayout, QListWidget, QSizePolicy


ROW_HEIGHT = 65


class GameList(QListWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Item widgets otherwise retain their previous width when shrinking.
        for i in range(self.count()):
            item = self.item(i)
            row = self.itemWidget(item)
            if row:
                row.setFixedWidth(self.viewport().width())
                item.setSizeHint(QSize(self.viewport().width(), ROW_HEIGHT))


class StatusLine(QLabel):
    def __init__(self):
        super().__init__()
        self.setObjectName('LibraryMessage')
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._message = ''

    def set_message(self, message):
        self._message = ' '.join(message.splitlines())
        self._update_text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_text()

    def _update_text(self):
        self.setText(self.fontMetrics().elidedText(
            self._message, Qt.TextElideMode.ElideRight, self.contentsRect().width()))


def columns(widgets):
    grid = QGridLayout()
    grid.setContentsMargins(32, 0, 32, 0)
    grid.setHorizontalSpacing(10)
    for index, width in ((0, 28), (1, 34), (3, 108), (4, 140), (5, 140)):
        grid.setColumnMinimumWidth(index, width)
    grid.setColumnStretch(2, 1)
    for i, widget in enumerate(widgets):
        grid.addWidget(widget, 0, i, (Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft) if i == 2
                       else Qt.AlignmentFlag.AlignCenter)
    return grid


STYLE = '''
QWidget#Library { background: #111e2b; color: #f2f6fc; }
QWidget#Library QLabel { color: #f2f6fc; background: transparent; }
QWidget#Library QLabel#LibraryTitle { font-size: 31px; font-weight: 600; }
QWidget#Library QLabel#Accent { background: #00bced; border-radius: 6px; }
QWidget#Library QLabel#LibraryStatus { color: #9eb3c6; font-size: 16px; font-weight: 500; }
QWidget#Library QFrame#LibraryTable { background: #15222e; border: 1px solid #374859; border-radius: 12px; }
QWidget#Library QWidget#LibraryHeader {
    background: #202e3d;
    border-top-left-radius: 11px;
    border-top-right-radius: 11px;
    border-bottom: 1px solid #374859;
}
QWidget#Library QWidget#LibraryHeader QLabel { font-size: 17px; font-weight: 500; }
QWidget#Library QListWidget { border: none; background: transparent; outline: none; }
QWidget#Library QListWidget::item { border: none; }
QWidget#Library QListWidget::item:selected { background: #1c3345; }
QWidget#Library QListWidget::item:hover { background: #1a2c3b; }
QWidget#Library QWidget#LibraryRow { background: transparent; border-bottom: 1px solid #2b3b49; }
QWidget#Library QPushButton#GameName { text-align:left; font-size:19px; color:#f2f6fc; background:transparent; border:0; }
QWidget#Library QPushButton#GameName:hover {color:#5dd9ff;}
QWidget#Library QLabel#LaunchOnlyName { font-size: 19px; font-weight: 500; color: #939fad; }
QWidget#Library QLabel#DailyResult { font-size: 19px; }
QWidget#Library QLabel#Grip { color: #c9dceb; font-size: 16px; }
QWidget#Library QPushButton { font-size: 17px; font-weight: 500; padding: 0; border-radius: 8px; }
QWidget#Library QPushButton#OpenLibraryGame, QWidget#Library QPushButton#OpenLibraryUpstream {
    min-width: 138px; max-width: 138px; min-height: 38px; max-height: 38px;
}
QWidget#Library QPushButton#DetailReview { min-height: 32px; padding: 0 10px; }
QWidget#Library QPushButton#OpenLibraryGame, QWidget#Library QPushButton#OpenLibraryUpstream,
QWidget#Library QPushButton#DetailReview {
    color: #5dd9ff; background: #13212d; border: 1px solid #00cef4;
}
QWidget#Library QPushButton#OpenLibraryGame:hover:enabled, QWidget#Library QPushButton#OpenLibraryUpstream:hover:enabled,
QWidget#Library QPushButton#DetailReview:hover:enabled { background: #193749; }
QWidget#Library QPushButton#DetailReview:focus:enabled { border-color: #d2f5ff; outline: none; }
QWidget#Library QPushButton#DetailReview:pressed:enabled { background: #0e1a25; }
QWidget#Library QPushButton#OpenLibraryGame:disabled, QWidget#Library QPushButton#OpenLibraryUpstream:disabled,
QWidget#Library QPushButton#DetailReview:disabled {
    color: #82939f; background: #202c38; border-color: #435361;
}
QWidget#Library QPushButton#SequenceStart { min-width: 178px; max-width: 178px; min-height: 40px; max-height: 40px; color: white; background: #00b8ed; border: 1px solid #43dcff; font-size: 17px; font-weight: 600; }
QWidget#Library QPushButton#SequenceStart:hover { background: #20c8f5; }
QWidget#Library QPushButton#LibraryStop { min-width: 96px; max-width: 96px; min-height: 40px; max-height: 40px; color: white; background: #273542; border: 1px solid #6c7b89; font-size: 17px; }
QWidget#Library QPushButton:disabled { color: #82939f; background: #202c38; border-color: #435361; }
QWidget#Library QLabel#LibrarySequenceTitle { color: #9eb3c6; font-size: 13px; }
QWidget#Library QLabel#LibraryMessage { color: #bdcedd; font-size: 15px; }
QWidget#Library QPushButton#SequenceStart:disabled, QWidget#Library QPushButton#LibraryStop:disabled {
    color: #82939f; background: #202c38; border-color: #435361;
}
'''
