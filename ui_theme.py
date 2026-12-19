"""Presentation typography, colors and local artwork for the classroom fork."""

from pathlib import Path
from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap


ASSETS = Path(__file__).resolve().parent / "assets"
COLORS = {
    "paper": "#F5F7F3", "surface": "#FFFFFF", "ink": "#172F29", "muted": "#4D625B",
    "line": "#CBD8D1", "field": "#81978D", "soft": "#F0F5F1", "mint": "#E2EFE6",
    "green": "#146346", "forest": "#123E33", "deep": "#0A4935", "light": "#DBEDE1",
    "lime": "#CBE9A8", "focus": "#106CAC", "on_dark": "#F9FCF8", "off": "#E6ECE8",
    "disabled": "#56665F", "amber": "#765109", "amber_bg": "#FFF0CB",
    "red": "#922F29", "red_bg": "#FBE5DF", "selection": "#CEE7D8",
}
ICONS = {"dashboard": 0xE871, "catalog": 0xE8EF, "receipt": 0xE2C6,
         "sale": 0xE8CC, "invoices": 0xE8B0, "audit": 0xE889}


def install_theme(app):
    app.setStyle("Fusion")
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    for name in ("Vazirmatn-Regular", "Vazirmatn-Bold", "MaterialIcons-Regular"):
        QFontDatabase.addApplicationFont(str(ASSETS / (name + ".ttf")))
    app.setFont(QFont("Vazirmatn", 12))
    palette = app.style().standardPalette()
    roles = QPalette.ColorRole
    for role, token in ((roles.Window, "paper"), (roles.Base, "surface"), (roles.Button, "surface"),
                        (roles.WindowText, "ink"), (roles.Text, "ink"), (roles.ButtonText, "ink"),
                        (roles.PlaceholderText, "muted"), (roles.Highlight, "selection"),
                        (roles.HighlightedText, "ink"), (roles.AlternateBase, "soft")):
        palette.setColor(role, QColor(COLORS[token]))
    app.setPalette(palette)


def nav_icon(name):
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as painter:
        font = QFont("Material Icons")
        font.setPixelSize(40)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["green"]))
        painter.drawText(pixmap.rect(), Qt.AlignCenter, chr(ICONS[name]))
    return QIcon(pixmap)


STYLE = Template("""
/* Hallmark · native app · classroom workbench · Qanun presentation palette */
/* The wide register gives each stock column room and keeps checkout visible. */
QWidget { color: $ink; font-family: "Vazirmatn"; font-size: 17px; }
QMainWindow, QDialog, QWidget#canvas, QScrollArea, QStackedWidget { background: $paper; }
QScrollArea, QStackedWidget { border: 0; }
QLabel { background: transparent; }
QLabel#title { font-size: 33px; font-weight: bold; }
QLabel#subhead, QLabel#total { font-size: 21px; font-weight: bold; }
QLabel#muted { color: $muted; }
QLabel#metric { color: $forest; font-size: 34px; font-weight: bold; }
QLabel#metric[alert="true"] { color: $amber; }
QFrame#card, QFrame#loginForm { background: $surface; border: 1px solid $line; border-radius: 12px; }
QFrame#summary { background: $mint; border: 1px solid $line; border-radius: 12px; }
QFrame#rule { background: $line; border: none; }
QFrame#mast { background: $forest; }
QFrame#mast QLabel { color: $on_dark; }
QLabel#wordmark { color: $on_dark; font-size: 28px; font-weight: bold; }
QLabel#photoTitle { color: $on_dark; font-size: 51px; font-weight: bold; }
QLabel#photoDetail, QFrame#mast QLabel#brandDetail { color: $light; font-size: 17px; }
QLabel#photoDetail { font-size: 22px; }
QFrame#tabs { background: $surface; border-bottom: 1px solid $line; }
QPushButton { background: $surface; color: $ink; border: 1px solid $field;
    border-radius: 6px; padding: 3px 14px; min-height: 30px; }
QPushButton:hover { background: $soft; border-color: $green; }
QPushButton:pressed { background: $mint; }
QPushButton#primary { color: $on_dark; background: $green; border-color: $green; font-weight: bold; }
QPushButton#primary:hover { background: $deep; }
QPushButton#primary:pressed { background: $forest; }
QPushButton#demo { background: $soft; border-color: $line; padding: 3px 9px; }
QPushButton#demo:hover { background: $mint; border-color: $green; }
QPushButton#nav { color: $muted; background: transparent; border: 1px solid transparent; padding: 1px 12px; }
QPushButton#nav:hover { background: $soft; }
QPushButton#nav:checked { color: $forest; background: $mint; border-color: $line; font-weight: bold; }
QPushButton#signout { color: $on_dark; background: $forest; border-color: $field; min-height: 24px; }
QPushButton#signout:hover { background: $deep; }
QPushButton:disabled, QPushButton#primary:disabled { color: $disabled; background: $off; border-color: $line; }
QLineEdit, QComboBox, QSpinBox, QDateEdit { background: $surface; color: $ink;
    border: 1px solid $field; border-radius: 6px; padding: 3px 9px; min-height: 30px;
    selection-background-color: $selection; selection-color: $ink; placeholder-text-color: $muted; }
QComboBox, QSpinBox, QDateEdit { padding-left: 18px; }
QComboBox::drop-down, QDateEdit::drop-down { width: 26px; border: 0; }
QSpinBox::up-button, QSpinBox::down-button { width: 22px; border: 0; background: $soft; }
QComboBox::down-arrow, QDateEdit::down-arrow, QSpinBox::down-arrow {
    image: url("$arrow_down"); width: 12px; height: 8px; }
QSpinBox::up-arrow { image: url("$arrow_up"); width: 12px; height: 8px; }
QComboBox QAbstractItemView { background: $surface; color: $ink; selection-background-color: $selection; selection-color: $ink; }
QTableWidget { background: $surface; alternate-background-color: $soft; color: $ink;
    border: 1px solid $line; border-radius: 4px; selection-background-color: $selection; selection-color: $ink; }
QHeaderView::section { background: $mint; color: $forest; padding: 3px 9px;
    border: 0; border-bottom: 1px solid $line; font-weight: bold; }
QCheckBox { spacing: 8px; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateEdit:focus, QTableWidget:focus,
QPushButton:focus, QPushButton#primary:focus, QPushButton#nav:focus, QPushButton#demo:focus,
QCheckBox:focus { border: 2px solid $focus; }
QPushButton#signout:focus { border: 2px solid $lime; }
QToolTip { background: $forest; color: $on_dark; }
""").substitute(COLORS, arrow_down=(ASSETS / "chevron-down.png").as_posix(),
                arrow_up=(ASSETS / "chevron-up.png").as_posix())
