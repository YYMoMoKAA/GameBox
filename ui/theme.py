from pathlib import Path
from textwrap import wrap

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtCore import Qt

QSS = """
QWidget { color: #EEE9F0; font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"; font-size: 10pt; }
QMainWindow, QWidget#Root { background: #282431; }
QLabel#Brand { font-size: 18pt; font-weight: 600; }
QLabel#Mode { color: #D1AB87; background: #3B3240; border: 1px solid #6A524A; padding: 5px 12px; border-radius: 5px; }
QLabel#Subtitle, QLabel#Hint, QLabel#TaskDetail { color: #B9ADBF; }
QLabel#Title { font-size: 16pt; font-weight: 600; }
QLabel#SectionTitle { font-size: 12pt; font-weight: 600; }
QLabel#Count { color: #C4AFD4; }
QLabel#Sequence { color: #9F91AA; font-size: 10pt; }
QLabel#TaskTitle { font-weight: 600; }
QLabel#TaskDetail { font-size: 9pt; }
QLabel#Safety { color: #E2BA91; background: #44363A; border-left: 3px solid #BC906B; padding: 9px 12px; }
QLabel#InlineStatus { color: #CDBAD9; }
QLabel#RunState { color: #D9B18C; font-size: 14pt; font-weight: 600; }
QLabel#DailyValue { color: #D7C5E2; font-size: 20pt; font-weight: 600; }
QLabel#InlineStatus[failed="true"] { color: #F19A9C; }
QFrame#Divider { background: #4A4052; max-height: 1px; border: none; }
QTabBar::tab { background: transparent; color: #BFB2C9; padding: 12px 24px; margin-right: 6px; border: none; border-bottom: 3px solid transparent; }
QTabBar::tab:selected { background: #3D3344; color: #E4BC96; border-bottom: 3px solid #C69B73; }
QTabBar::tab:hover { background: #393141; }
QPushButton, QToolButton { background: #403647; border: 1px solid #64536E; border-radius: 5px; padding: 7px 13px; min-height: 18px; }
QPushButton:hover, QToolButton:hover { background: #4B3F54; border-color: #BAA0CA; }
QPushButton:pressed { background: #352B3C; }
QPushButton#QuietButton { background: transparent; border-color: #49404F; padding: 3px 10px; }
QPushButton:focus, QToolButton:focus { border: 2px solid #C8ACDC; }
QPushButton#Primary { background: #C69B73; border-color: #C69B73; color: #292332; font-weight: 600; }
QPushButton#Primary:hover { background: #D6AC85; }
QPushButton#Stop { color: #F19A9C; border-color: #B85D69; background: #40303C; font-weight: 600; min-width: 132px; }
QPushButton#Stop:hover { background: #5B3542; }
QPushButton:disabled { background: #37313E; border-color: #4F4459; color: #908198; }
QPushButton#Primary:disabled { background: #4D4148; border-color: #66545F; color: #AD9BA9; }
QPushButton#Stop:disabled { background: #352E3C; border-color: #67505F; color: #AC7B88; }
QComboBox, QSpinBox, QLineEdit { background: #282431; border: 1px solid #64546E; border-radius: 5px; padding: 7px 9px; min-height: 18px; selection-background-color: #685273; }
QComboBox:focus, QSpinBox:focus, QLineEdit:focus { border: 1px solid #D7AF8A; }
QComboBox:disabled, QSpinBox:disabled { color: #95889F; border-color: #4B4155; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox QAbstractItemView { background: #3B3244; selection-background-color: #6A5276; outline: none; }
QCheckBox { spacing: 9px; color: #e6eff6; outline: none; }
QCheckBox:disabled { color: #788d9d; }
QCheckBox::indicator { width: 20px; height: 20px; border: 2px solid #708190; border-radius: 5px; background: transparent; }
QCheckBox::indicator:checked { background: #00b9ee; border-color: #00c8f8; image: url("__CHECK__"); }
QCheckBox::indicator:enabled:hover { border-color: #54dbff; }
QCheckBox::indicator:enabled:focus { border-color: #a0efff; }
QCheckBox::indicator:disabled { border-color: #536170; background: transparent; }
QCheckBox::indicator:checked:disabled { background: #356579; }
QRadioButton { spacing: 9px; padding: 5px 0; }
QRadioButton:disabled { color: #94859B; }
QListWidget { border: none; background: transparent; outline: none; }
QListWidget::item { border-bottom: 1px solid #453A4E; }
QListWidget::item:selected { background: #493B52; border-bottom-color: #70577D; }
QListWidget::item:hover { background: #3A3043; }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar { background: #13212d; border: none; }
QScrollBar:vertical { width: 10px; }
QScrollBar:horizontal { height: 10px; }
QScrollBar::handle { background: #435a70; border-radius: 4px; }
QScrollBar::handle:vertical { min-height: 26px; }
QScrollBar::handle:horizontal { min-width: 26px; }
QScrollBar::handle:hover { background: #698ca4; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: #13212d; }
QPlainTextEdit { background: #24212D; border: none; color: #C6B9D1; selection-background-color: #655074; padding: 8px; font-family: "Consolas", "Microsoft YaHei UI"; font-size: 9pt; }
QSplitter::handle { background: transparent; }
QSplitter::handle:hover { background: #5C4868; }
QDialog { background: #302A39; }
"""

TOOLTIP_STYLE = 'color: #bdefff; background: #202e3d; border: 1px solid #435a70; padding: 3px 6px;'


def tooltip_text(text):
    return '\n'.join(part for line in text.splitlines() for part in (wrap(line, width=50) or ['']))


def apply_theme(app):
    app.setStyle('Fusion')
    palette = QPalette()
    for role, color in [(QPalette.ColorRole.Window, '#282431'), (QPalette.ColorRole.WindowText, '#EEE9F0'),
                        (QPalette.ColorRole.Base, '#282431'), (QPalette.ColorRole.Text, '#EEE9F0'),
                        (QPalette.ColorRole.Button, '#403647'), (QPalette.ColorRole.ButtonText, '#EEE9F0'),
                        (QPalette.ColorRole.Highlight, '#846290'), (QPalette.ColorRole.HighlightedText, '#FFFFFF'),
                        (QPalette.ColorRole.ToolTipBase, '#202e3d'), (QPalette.ColorRole.ToolTipText, '#bdefff')]:
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    families = QFontDatabase.families()
    family = next((name for name in ('Microsoft YaHei UI', 'Microsoft YaHei', 'DengXian') if name in families), app.font().family())
    app.setFont(QFont(family, 10))
    if hasattr(app.styleHints(), 'setColorScheme'):
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    check = (Path(__file__).parent / 'assets/check.svg').as_posix()
    app.setStyleSheet(QSS.replace('__CHECK__', check) + 'QToolTip { ' + TOOLTIP_STYLE + ' }')
