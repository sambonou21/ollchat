"""Shared identity, window geometry, stylesheet and small UI helpers for OllChat."""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QLabel, QPushButton

APP_NAME = "OllChat"
APP_VERSION = "1.0.0"
APP_TAGLINE = "Messagerie chiffrée entre utilisateurs — texte, groupes, fichiers"
APP_USER_MODEL_ID = "SWBS.OllChat"

MIN_WINDOW_W = 1100
MIN_WINDOW_H = 640
CHROME_W = 16   # window frame borders (Windows 10/11)
CHROME_H = 39   # title bar + borders

CYAN = "#22d3ee"
CYAN_SOFT = "#7ee8f7"
VIOLET = "#7c3aed"


def asset_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", name)


def app_icon() -> QIcon:
    ico = asset_path("icon.ico")
    if os.path.isfile(ico):
        return QIcon(ico)
    png = asset_path("icon.png")
    if os.path.isfile(png):
        return QIcon(png)
    return QIcon()


def compute_window_size(avail_w: int, avail_h: int,
                        chrome_w: int = CHROME_W, chrome_h: int = CHROME_H) -> tuple[int, int]:
    """Initial client size: the whole window frame fits the available screen, never overflows."""
    w = min(1360, max(MIN_WINDOW_W, avail_w - 24 - chrome_w))
    h = min(800, max(MIN_WINDOW_H, avail_h - 24 - chrome_h))
    w = min(w, max(480, avail_w - chrome_w))
    h = min(h, max(360, avail_h - chrome_h))
    return w, h


STYLE = """
* { outline: none; }
QMainWindow, QDialog { background-color: #070b14; }
QWidget { color: #eef4fb; font-family: 'Segoe UI'; font-size: 12px; }
QFrame#panel { background-color: rgba(11, 18, 32, 0.90); border: 1px solid rgba(34, 211, 238, 0.22); border-radius: 14px; }
QFrame#header { background-color: rgba(11, 18, 32, 0.92); border: 1px solid rgba(34, 211, 238, 0.30); border-radius: 14px; }
QFrame#card { background-color: rgba(11, 18, 32, 0.92); border: 1px solid rgba(34, 211, 238, 0.26); border-radius: 16px; }
QFrame#bubbleMe { background-color: rgba(34, 211, 238, 0.16); border: 1px solid rgba(34, 211, 238, 0.42); border-radius: 12px; }
QFrame#bubbleThem { background-color: rgba(255, 255, 255, 0.055); border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 12px; }
QFrame#bubbleSys { background-color: transparent; border: none; }
QFrame#composer { background-color: rgba(11, 18, 32, 0.94); border: 1px solid rgba(34, 211, 238, 0.24); border-radius: 14px; }
QFrame#convItem { background-color: transparent; border: 1px solid transparent; border-radius: 10px; }
QFrame#convItem:hover { background-color: rgba(34, 211, 238, 0.08); border-color: rgba(34, 211, 238, 0.22); }
QFrame#convItem[selected="true"] { background-color: rgba(34, 211, 238, 0.16); border-color: #22d3ee; }
QLabel#appTitle { font-size: 19px; font-weight: 800; color: #ffffff; letter-spacing: -0.3px; }
QLabel#appTag { font-size: 11px; color: #9db2cc; }
QLabel#section { font-size: 10px; font-weight: 800; color: #7ee8f7; letter-spacing: 1.4px; }
QLabel#cardTitle { font-size: 13px; font-weight: 800; color: #ffffff; }
QLabel#status { color: #9db2cc; font-size: 11px; }
QLabel#fieldLabel { color: #cfdcec; font-size: 11px; }
QLabel#hint { color: #7d90a8; font-size: 11px; }
QLabel#chatTitle { font-size: 16px; font-weight: 800; color: #ffffff; }
QLabel#chatSub { font-size: 11px; color: #9db2cc; }
QLabel#msgText { color: #eef4fb; font-size: 13px; }
QLabel#msgMeta { color: #8ea3bd; font-size: 10px; }
QLabel#senderName { color: #7ee8f7; font-size: 11px; font-weight: 800; }
QLabel#avatar { background-color: rgba(34, 211, 238, 0.18); border: 1px solid rgba(34, 211, 238, 0.40); border-radius: 20px; color: #c8f6ff; font-weight: 800; font-size: 15px; }
QLabel#avatarMe { background-color: rgba(124, 58, 237, 0.30); border: 1px solid rgba(124, 58, 237, 0.70); border-radius: 20px; color: #e6dcff; font-weight: 800; font-size: 15px; }
QLabel#badge { color: #b9f3fc; background-color: rgba(34, 211, 238, 0.12); border: 1px solid rgba(34, 211, 238, 0.30); border-radius: 8px; padding: 2px 8px; font-size: 10px; font-weight: 800; }
QLabel#badgeCount { color: #06222a; background-color: #22d3ee; border-radius: 9px; padding: 1px 7px; font-size: 10px; font-weight: 800; }
QLabel#badgePro { color: #e6dcff; background-color: rgba(124, 58, 237, 0.30); border: 1px solid rgba(167, 139, 250, 0.55); border-radius: 8px; padding: 2px 8px; font-size: 10px; font-weight: 800; }
QLabel#emptyState { color: #6f8199; font-size: 13px; font-weight: 600; }
QLabel#bigCode { color: #c8f6ff; font-family: 'Consolas'; font-size: 15px; font-weight: 800; letter-spacing: 0.6px; }
QPushButton { background-color: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.14); color: #f3f8fd; border-radius: 9px; padding: 6px 11px; font-size: 12px; font-weight: 600; }
QPushButton:hover { border-color: #22d3ee; background-color: rgba(34, 211, 238, 0.16); }
QPushButton:pressed { background-color: rgba(34, 211, 238, 0.28); }
QPushButton:disabled { color: #5d6e84; border-color: rgba(255, 255, 255, 0.06); background-color: rgba(255, 255, 255, 0.02); }
QPushButton[kind="primary"] { background-color: #22d3ee; border: 1px solid #8eeeff; color: #041c24; font-weight: 800; }
QPushButton[kind="primary"]:hover { background-color: #45dcf3; }
QPushButton[kind="primary"]:pressed { background-color: #13b4cd; }
QPushButton[kind="primary"]:disabled { background-color: rgba(34, 211, 238, 0.20); border-color: rgba(142, 238, 255, 0.25); color: #3c6470; }
QPushButton[kind="accent"] { background-color: #7c3aed; border: 1px solid #b39bff; color: #f3eeff; font-weight: 800; }
QPushButton[kind="accent"]:hover { background-color: #8c4cf5; }
QPushButton[kind="accent"]:disabled { background-color: rgba(124, 58, 237, 0.22); border-color: rgba(179, 155, 255, 0.28); color: #5a4a86; }
QPushButton[kind="danger"] { border-color: rgba(255, 110, 120, 0.45); color: #ffa3aa; }
QPushButton[kind="danger"]:hover { border-color: #ff7a85; background-color: rgba(255, 110, 120, 0.16); }
QPushButton[kind="small"] { padding: 4px 7px; font-size: 11px; }
QPushButton[kind="link"] { background: transparent; border: none; color: #7ee8f7; padding: 2px 4px; font-size: 11px; font-weight: 600; }
QPushButton[kind="link"]:hover { color: #ffffff; }
QPushButton[kind="tab"] { background: transparent; border: none; border-bottom: 2px solid transparent; border-radius: 0; color: #8ea3bd; padding: 7px 12px; font-size: 13px; font-weight: 700; }
QPushButton[kind="tab"]:hover { color: #eef4fb; }
QPushButton[kind="tab"]:checked { color: #7ee8f7; border-bottom: 2px solid #22d3ee; }
QPushButton[kind="attach"] { background-color: rgba(255, 255, 255, 0.05); border: 1px solid rgba(255, 255, 255, 0.12); padding: 7px 10px; font-size: 12px; }
QPushButton[kind="attach"]:hover { border-color: #22d3ee; background-color: rgba(34, 211, 238, 0.14); }
QLineEdit, QSpinBox, QComboBox { background-color: rgba(5, 9, 17, 0.92); border: 1px solid rgba(255, 255, 255, 0.14); border-radius: 8px; padding: 5px 8px; color: #f3f8fd; min-height: 22px; selection-background-color: #7c3aed; }
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #22d3ee; }
QComboBox QAbstractItemView { background-color: #0d1626; color: #eef4fb; border: 1px solid #22d3ee; selection-background-color: #7c3aed; }
QPlainTextEdit, QTextEdit { background-color: rgba(5, 9, 17, 0.92); border: 1px solid rgba(255, 255, 255, 0.12); border-radius: 10px; padding: 6px 8px; color: #f3f8fd; selection-background-color: #7c3aed; }
QPlainTextEdit:focus, QTextEdit:focus { border-color: #22d3ee; }
QCheckBox { color: #cfdcec; font-size: 11px; spacing: 6px; }
QListWidget { background-color: transparent; border: none; color: #eef4fb; }
QListWidget::item { border-radius: 8px; padding: 6px 8px; }
QListWidget::item:selected { background-color: rgba(34, 211, 238, 0.16); color: #ffffff; }
QListWidget::item:hover { background-color: rgba(255, 255, 255, 0.04); }
QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: rgba(34, 211, 238, 0.45); border-radius: 4px; min-height: 26px; }
QScrollBar::handle:vertical:hover { background: #22d3ee; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 1px 2px; }
QScrollBar::handle:horizontal { background: rgba(34, 211, 238, 0.45); border-radius: 4px; min-width: 26px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QProgressBar { background-color: rgba(255, 255, 255, 0.07); border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 7px; height: 12px; text-align: center; color: #ffffff; font-size: 10px; font-weight: 800; }
QProgressBar::chunk { background-color: #22d3ee; border-radius: 6px; }
QToolTip { background-color: #0d1626; color: #eef4fb; border: 1px solid #22d3ee; padding: 4px 6px; }
QStatusBar { background-color: rgba(11, 18, 32, 0.92); color: #9db2cc; border-top: 1px solid rgba(34, 211, 238, 0.18); }
QStatusBar QLabel { color: #9db2cc; font-size: 11px; }
QMenu { background-color: #0d1626; color: #eef4fb; border: 1px solid rgba(34, 211, 238, 0.45); border-radius: 8px; padding: 5px; }
QMenu::item { padding: 6px 18px 6px 12px; border-radius: 6px; }
QMenu::item:selected { background-color: rgba(34, 211, 238, 0.20); }
QMenu::separator { height: 1px; background: rgba(255, 255, 255, 0.10); margin: 3px 14px 3px 6px; }
QMessageBox { background-color: #0b1220; }
"""


def mkbutton(text: str, kind: str = "", tooltip: str = "") -> QPushButton:
    btn = QPushButton(text)
    if kind:
        btn.setProperty("kind", kind)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setCursor(Qt.PointingHandCursor)
    return btn


def logo_label(size: int) -> QLabel:
    from PySide6.QtGui import QPixmap

    label = QLabel()
    pix = QPixmap(asset_path("icon.png"))
    if not pix.isNull():
        label.setPixmap(pix.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    return label


def initials(name: str) -> str:
    text = (name or "?").strip()
    parts = [p for p in text.replace("_", " ").replace(".", " ").replace("-", " ").split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


def fmt_bytes(value: float | int) -> str:
    size = float(value or 0)
    for unit in ("o", "Ko", "Mo", "Go"):
        if size < 1024.0 or unit == "Go":
            if unit == "o":
                return f"{int(size)} o"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} Go"


def fmt_time(ts: float) -> str:
    import datetime as _dt
    try:
        d = _dt.datetime.fromtimestamp(float(ts))
    except Exception:
        return ""
    now = _dt.datetime.now()
    if d.date() == now.date():
        return d.strftime("%H:%M")
    if d.year == now.year:
        return d.strftime("%d/%m %H:%M")
    return d.strftime("%d/%m/%y %H:%M")
