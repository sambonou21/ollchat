"""OllChat — client PySide6 : authentification, contacts, groupes, messages chiffrés, fichiers.

Lancement :
    python main.py
    python main.py --self-test rapport.txt
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import traceback
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QSystemTrayIcon,
    QVBoxLayout, QWidget,
)

import crypto_core as cc
import engine
from local_relay import RelaySupervisor
from net import RelayConnection, RelayError
from protocol import APP_VERSION, ERROR_MESSAGES, PLANS, plan_limits, valid_username, PASSWORD_MIN
from store import Store, config_dir, load_config, preview_payload, save_config
from theme import (
    APP_NAME, APP_TAGLINE, APP_USER_MODEL_ID, APP_VERSION as THEME_VERSION, CHROME_H, CHROME_W,
    MIN_WINDOW_H, MIN_WINDOW_W, STYLE, app_icon, asset_path, compute_window_size, fmt_bytes,
    fmt_time, initials, logo_label, mkbutton,
)

HERE = os.path.dirname(os.path.abspath(__file__))


def _set_app_user_model_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _install_excepthook() -> None:
    def _hook(exc_type, exc, tb) -> None:
        try:
            from PySide6.QtWidgets import QMessageBox
            text = "".join(traceback.format_exception(exc_type, exc, tb))
            app = QApplication.instance()
            if app is not None:
                QMessageBox.critical(None, APP_NAME, "Erreur inattendue :\n\n" + text[-1500:])
        except Exception:
            pass

    sys.excepthook = _hook


# ======================================================================
# Small widgets
# ======================================================================

class Backdrop(QWidget):
    """Root widget: paints assets/bg.png cover-scaled behind all panels."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._src = QPixmap(asset_path("bg.png"))
        self._scaled: QPixmap | None = None
        self._scaled_for = QSize()

    def paintEvent(self, event) -> None:
        from PySide6.QtGui import QPainter
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if self._src.isNull():
            painter.fillRect(self.rect(), QColor("#070b14"))
            return
        if self._scaled is None or self._scaled_for != self.size():
            self._scaled = self._src.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                            Qt.TransformationMode.SmoothTransformation)
            self._scaled_for = self.size()
        assert self._scaled is not None
        w, h = self._scaled.width(), self._scaled.height()
        painter.drawPixmap((self.width() - w) // 2, (self.height() - h) // 2, self._scaled)


class Avatar(QLabel):
    def __init__(self, name: str = "?", size: int = 40, me: bool = False, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setObjectName("avatarMe" if me else "avatar")
        self.set_name(name)

    def set_name(self, name: str) -> None:
        compact = max(24, self._size - 8)
        self.setText(initials(name))
        self.setStyleSheet(f"border-radius:{self._size // 2}px; font-size:{max(10, compact // 2)}px;")


class ChatInput(QPlainTextEdit):
    submitted = Signal()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            event.accept()
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class ConvItem(QFrame):
    clicked = Signal(str, str)

    def __init__(self, conv: dict, parent=None):
        super().__init__(parent)
        self.conv = conv
        self.kind = conv["kind"]
        self.peer = conv["peer"]
        self.setObjectName("convItem")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(62)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 7, 9, 7)
        lay.setSpacing(9)
        av = Avatar(conv["title"], 38, me=False)
        lay.addWidget(av)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        t = QLabel(conv["title"])
        t.setStyleSheet("font-weight:800; font-size:12px; color:#ffffff;")
        t.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(t, 1)
        if conv["kind"] == "group":
            gl = QLabel("GROUPE")
            gl.setObjectName("badge")
            top.addWidget(gl)
        elif conv.get("online"):
            dot = QLabel("●")
            dot.setStyleSheet("color:#34d399; font-size:11px;")
            dot.setToolTip("En ligne")
            top.addWidget(dot)
        ts = QLabel(fmt_time(conv.get("last_ts") or 0) if conv.get("last_ts") else "")
        ts.setObjectName("msgMeta")
        top.addWidget(ts)
        col.addLayout(top)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        prev = QLabel(conv.get("preview", ""))
        prev.setObjectName("msgMeta")
        prev.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        prev.setMinimumWidth(10)
        prev.setFixedHeight(16)
        prev.setText(prev.text() if len(prev.text()) <= 34 else prev.text()[:33] + "…")
        bottom.addWidget(prev, 1)
        if conv.get("unread"):
            badge = QLabel(str(conv["unread"]) if conv["unread"] < 100 else "99+")
            badge.setObjectName("badgeCount")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedHeight(18)
            badge.setMinimumWidth(20)
            bottom.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(bottom)
        lay.addLayout(col, 1)
        self.setProperty("selected", "false")

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.kind, self.peer)
        super().mousePressEvent(event)


class FileCard(QWidget):
    download_requested = Signal(int)
    open_requested = Signal(str)

    def __init__(self, payload: dict, local_id: int, parent=None):
        super().__init__(parent)
        self.payload = payload
        self.local_id = local_id
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        tag = QLabel("FICHIER")
        tag.setObjectName("badge")
        head.addWidget(tag)
        name = QLabel(str(payload.get("name", "fichier")))
        name.setStyleSheet("font-weight:800; color:#ffffff; font-size:12px;")
        name.setWordWrap(True)
        head.addWidget(name, 1)
        lay.addLayout(head)
        info = QLabel(f"{fmt_bytes(payload.get('size', 0))} · chiffré AES-256-GCM · {int(payload.get('chunks', 0))} morceau(x)")
        info.setObjectName("msgMeta")
        info.setWordWrap(True)
        lay.addWidget(info)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setVisible(False)
        self.bar.setFixedHeight(12)
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        row.setSpacing(6)
        saved = payload.get("saved_to") or ""
        self.btn = mkbutton("Ouvrir le dossier" if saved else "Télécharger", "small")
        self.btn.clicked.connect(self._clicked)
        row.addWidget(self.btn)
        self.saved_lbl = QLabel(("Enregistré : " + os.path.basename(saved)) if saved else "")
        self.saved_lbl.setObjectName("msgMeta")
        row.addWidget(self.saved_lbl, 1)
        lay.addLayout(row)

    def _clicked(self) -> None:
        saved = self.payload.get("saved_to") or ""
        if saved:
            self.open_requested.emit(saved)
        else:
            self.download_requested.emit(self.local_id)

    def set_progress(self, done: int, total: int) -> None:
        self.bar.setVisible(True)
        pct = int(done * 100 / max(1, total))
        self.bar.setValue(pct)
        self.btn.setEnabled(False)
        self.btn.setText(f"{pct} %")

    def finish(self, error: str | None = None) -> None:
        self.bar.setVisible(False)
        self.btn.setEnabled(True)
        if error:
            self.btn.setText("Réessayer")
            self.saved_lbl.setText(error[:48])
            self.saved_lbl.setToolTip(error)
        else:
            saved = self.payload.get("saved_to") or ""
            self.btn.setText("Ouvrir le dossier")
            self.saved_lbl.setText("Enregistré : " + os.path.basename(saved))


class MessageBubble(QWidget):
    """One message row: alignment by direction, bubble or system line, optional file card."""

    def __init__(self, msg: dict, parent=None):
        super().__init__(parent)
        self.msg = msg
        self.payload = msg.get("payload") or {}
        self.file_card: FileCard | None = None
        outer = QHBoxLayout(self)
        outer.setContentsMargins(2, 2, 2, 2)
        outer.setSpacing(0)
        kind = self.payload.get("type")
        if kind == "system":
            lbl = QLabel(self.payload.get("text", ""))
            lbl.setObjectName("hint")
            lbl.setWordWrap(True)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            outer.addWidget(lbl, 1)
            return
        mine = msg.get("direction") == "out"
        holder = QWidget()
        holder.setMaximumWidth(560)
        v = QVBoxLayout(holder)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        bubble = QFrame()
        bubble.setObjectName("bubbleMe" if mine else "bubbleThem")
        bl = QVBoxLayout(bubble)
        bl.setContentsMargins(11, 8, 11, 8)
        bl.setSpacing(5)
        sender = msg.get("sender", "")
        if not mine and msg.get("kind") == "group" and sender:
            sl = QLabel(sender)
            sl.setObjectName("senderName")
            bl.addWidget(sl)
        if kind == "file":
            self.file_card = FileCard(self.payload, int(msg.get("id", 0)))
            bl.addWidget(self.file_card)
        else:
            text = str(self.payload.get("text", ""))
            lbl = QLabel(text)
            lbl.setObjectName("msgText")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            fm = lbl.fontMetrics()
            lines = text.split("\n") or [""]
            natural = max(fm.horizontalAdvance(line) for line in lines) + 10
            lbl.setFixedWidth(max(46, min(500, natural)))
            bl.addWidget(lbl)
        meta_text = fmt_time(msg.get("ts", 0))
        if mine:
            if self.payload.get("failed"):
                meta_text += " · Échec d'envoi"
            elif msg.get("server_seq"):
                meta_text += " · Lu" if msg.get("read") else " · Envoyé"
            else:
                meta_text += " · Envoi…"
        meta = QLabel(meta_text)
        meta.setObjectName("msgMeta")
        bl.addWidget(meta)
        v.addWidget(bubble)
        if mine:
            outer.addStretch(1)
            outer.addWidget(holder)
        else:
            outer.addWidget(holder)
            outer.addStretch(1)


# ======================================================================
# Auth page
# ======================================================================

class AuthPage(QWidget):
    login_requested = Signal(str, str, str)
    register_requested = Signal(str, str, str)
    url_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(460)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(30, 26, 30, 24)
        lay.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(logo_label(58))
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")
        hcol.addWidget(title)
        tag = QLabel(APP_TAGLINE)
        tag.setObjectName("appTag")
        tag.setWordWrap(True)
        hcol.addWidget(tag)
        header.addLayout(hcol, 1)
        lay.addLayout(header)
        lay.addSpacing(6)

        tabs = QHBoxLayout()
        tabs.setSpacing(4)
        self.tab_login = mkbutton("Connexion", "tab")
        self.tab_register = mkbutton("Inscription", "tab")
        self.tab_login.setCheckable(True)
        self.tab_register.setCheckable(True)
        self.tab_login.setChecked(True)
        tabs.addWidget(self.tab_login)
        tabs.addWidget(self.tab_register)
        tabs.addStretch(1)
        lay.addLayout(tabs)

        self.lbl_user = QLabel("Nom d'utilisateur")
        self.lbl_user.setObjectName("fieldLabel")
        lay.addWidget(self.lbl_user)
        self.ed_user = QLineEdit()
        self.ed_user.setPlaceholderText("3 à 20 caractères : a-z, 0-9, _ . -")
        self.ed_user.setMaxLength(20)
        lay.addWidget(self.ed_user)

        self.lbl_pass = QLabel("Mot de passe")
        self.lbl_pass.setObjectName("fieldLabel")
        lay.addWidget(self.lbl_pass)
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass.setPlaceholderText("8 caractères minimum")
        lay.addWidget(self.ed_pass)

        self.lbl_pass2 = QLabel("Confirmer le mot de passe")
        self.lbl_pass2.setObjectName("fieldLabel")
        lay.addWidget(self.lbl_pass2)
        self.ed_pass2 = QLineEdit()
        self.ed_pass2.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass2.setPlaceholderText("Répète le mot de passe")
        lay.addWidget(self.ed_pass2)

        self.lbl_url = QLabel("Adresse du relais")
        self.lbl_url.setObjectName("fieldLabel")
        lay.addWidget(self.lbl_url)
        self.ed_url = QLineEdit()
        self.ed_url.setPlaceholderText("ws://127.0.0.1:8787 ou wss://relais.exemple.fr")
        lay.addWidget(self.ed_url)

        self.btn_go = mkbutton("Se connecter", "primary")
        self.btn_go.setMinimumHeight(36)
        self.btn_go.clicked.connect(self._submit)
        lay.addWidget(self.btn_go)

        self.lbl_msg = QLabel("")
        self.lbl_msg.setObjectName("hint")
        self.lbl_msg.setWordWrap(True)
        self.lbl_msg.setMinimumHeight(30)
        lay.addWidget(self.lbl_msg)

        sec = QLabel("Chiffrement AES-256-GCM côté client · le relais route sans lire")
        sec.setObjectName("hint")
        sec.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(sec)
        row.addWidget(card)
        row.addStretch(1)
        root.addLayout(row)
        root.addStretch(1)

        self._mode = "login"
        self.tab_login.clicked.connect(lambda: self._set_mode("login"))
        self.tab_register.clicked.connect(lambda: self._set_mode("register"))
        self.ed_pass.returnPressed.connect(self._submit)
        self.ed_pass2.returnPressed.connect(self._submit)
        self.ed_user.returnPressed.connect(self.ed_pass.setFocus)
        self.ed_url.editingFinished.connect(lambda: self.url_changed.emit(self.ed_url.text().strip()))
        self._set_mode("login")

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        is_reg = mode == "register"
        self.tab_login.setChecked(not is_reg)
        self.tab_register.setChecked(is_reg)
        for w in (self.lbl_pass2, self.ed_pass2):
            w.setVisible(is_reg)
        self.btn_go.setText("Créer mon compte" if is_reg else "Se connecter")
        self.lbl_msg.setText("")

    def set_url(self, url: str) -> None:
        self.ed_url.setText(url)

    def set_busy(self, busy: bool, text: str = "") -> None:
        self.btn_go.setEnabled(not busy)
        self.ed_user.setEnabled(not busy)
        self.ed_pass.setEnabled(not busy)
        self.ed_pass2.setEnabled(not busy)
        self.ed_url.setEnabled(not busy)
        self.tab_login.setEnabled(not busy)
        self.tab_register.setEnabled(not busy)
        self.btn_go.setText(("Connexion…" if self._mode == "login" else "Création…") if busy else
                            ("Créer mon compte" if self._mode == "register" else "Se connecter"))
        if text:
            self.lbl_msg.setText(text)

    def show_error(self, text: str) -> None:
        self.lbl_msg.setText(text)
        self.lbl_msg.setStyleSheet("color:#ffa3aa;")

    def show_info(self, text: str) -> None:
        self.lbl_msg.setText(text)
        self.lbl_msg.setStyleSheet("color:#7ee8f7;")

    def _submit(self) -> None:
        user = self.ed_user.text().strip().lower()
        pw = self.ed_pass.text()
        url = self.ed_url.text().strip() or "ws://127.0.0.1:8787"
        self.url_changed.emit(url)
        if self._mode == "register":
            if not valid_username(user):
                self.show_error("Nom d'utilisateur invalide (3 à 20 caractères : a-z, 0-9, _ . -).")
                return
            if len(pw) < PASSWORD_MIN:
                self.show_error(f"Mot de passe trop court ({PASSWORD_MIN} caractères minimum).")
                return
            if pw != self.ed_pass2.text():
                self.show_error("Les deux mots de passe ne correspondent pas.")
                return
            self.register_requested.emit(user, pw, url)
        else:
            if not user or not pw:
                self.show_error("Renseigne ton nom d'utilisateur et ton mot de passe.")
                return
            self.login_requested.emit(user, pw, url)


# ======================================================================
# Dialogs
# ======================================================================

class AddFriendDialog(QDialog):
    def __init__(self, win: "MainWindow", parent=None):
        super().__init__(parent or win)
        self.win = win
        self.setWindowTitle("Ajouter un ami")
        self.setFixedWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(9)
        t = QLabel("Ajouter un ami par code")
        t.setObjectName("cardTitle")
        lay.addWidget(t)
        h = QLabel("Demande à ton contact son code ami (format SWBS-XXXX-XXXX). Aucun annuaire public.")
        h.setObjectName("hint")
        h.setWordWrap(True)
        lay.addWidget(h)
        row = QHBoxLayout()
        self.ed_code = QLineEdit()
        self.ed_code.setPlaceholderText("SWBS-7K3Q-9XLM")
        self.ed_code.setMaxLength(14)
        row.addWidget(self.ed_code, 1)
        self.btn_lookup = mkbutton("Vérifier", "primary")
        self.btn_lookup.clicked.connect(self._lookup)
        row.addWidget(self.btn_lookup)
        lay.addLayout(row)
        self.lbl_result = QLabel("")
        self.lbl_result.setObjectName("hint")
        self.lbl_result.setWordWrap(True)
        lay.addWidget(self.lbl_result)
        self.btn_send = mkbutton("Envoyer la demande", "accent")
        self.btn_send.setEnabled(False)
        self.btn_send.clicked.connect(self._send)
        lay.addWidget(self.btn_send)
        lay.addSpacing(6)
        t2 = QLabel("Demandes reçues")
        t2.setObjectName("section")
        lay.addWidget(t2)
        self.list = QListWidget()
        self.list.setFixedHeight(150)
        lay.addWidget(self.list)
        self.lbl_pending = QLabel("")
        self.lbl_pending.setObjectName("hint")
        lay.addWidget(self.lbl_pending)
        self._found: str | None = None
        self.refresh()

    def refresh(self) -> None:
        self.win.api("requests_list", self._on_requests)

    def _on_requests(self, res: dict | None, err: str | None) -> None:
        if err or not res:
            return
        reqs = res.get("requests", [])
        self.list.clear()
        if not reqs:
            self.lbl_pending.setText("Aucune demande en attente.")
            return
        self.lbl_pending.setText(f"{len(reqs)} demande(s) en attente.")
        for req in reqs:
            item = QListWidgetItem()
            self.list.addItem(item)
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(6, 4, 6, 4)
            hl.setSpacing(6)
            lbl = QLabel(f"{req['from']}  ·  {fmt_time(req['created_at'])}")
            lbl.setStyleSheet("font-weight:700;")
            hl.addWidget(lbl, 1)
            b_ok = mkbutton("Accepter", "primary small")
            b_no = mkbutton("Refuser", "small")
            b_ok.setFixedHeight(26)
            b_no.setFixedHeight(26)
            b_ok.clicked.connect(lambda _=False, rid=req["id"]: self._respond(rid, True))
            b_no.clicked.connect(lambda _=False, rid=req["id"]: self._respond(rid, False))
            hl.addWidget(b_ok)
            hl.addWidget(b_no)
            row.setMinimumHeight(36)
            item.setSizeHint(QSize(0, 38))
            self.list.setItemWidget(item, row)

    def _respond(self, rid: int, accept: bool) -> None:
        self.win.api("friend_respond", self._on_respond, request_id=rid, accept=accept)

    def _on_respond(self, res: dict | None, err: str | None) -> None:
        if err:
            self.lbl_pending.setText(err)
            return
        if res and res.get("friend"):
            self.win.on_friend_added(res["friend"])
        self.win.refresh_requests()
        self.refresh()

    def _lookup(self) -> None:
        code = self.ed_code.text().strip().upper()
        self.ed_code.setText(code)
        self._found = None
        self.btn_send.setEnabled(False)
        self.lbl_result.setText("Recherche…")
        self.win.api("lookup_code", self._on_lookup, code=code)

    def _on_lookup(self, res: dict | None, err: str | None) -> None:
        if err or not res:
            self.lbl_result.setText(err or "Compte introuvable.")
            return
        user = res.get("user", {})
        self._found = user.get("username")
        self.lbl_result.setText(
            f"Compte trouvé : {user.get('username')}  ·  empreinte {engine.fingerprint(user.get('pub_key', ''))}")
        self.btn_send.setEnabled(True)

    def _send(self) -> None:
        if not self._found:
            return
        code = self.ed_code.text().strip().upper()
        self.win.api("friend_request", self._on_send, code=code)

    def _on_send(self, res: dict | None, err: str | None) -> None:
        if err:
            self.lbl_result.setText(err)
            return
        if res and res.get("auto_accepted"):
            self.win.refresh_friends()
            self.lbl_result.setText(f"{self._found} t'a déjà ajouté : vous êtes amis.")
        else:
            self.lbl_result.setText(f"Demande envoyée à {self._found}.")
        self.btn_send.setEnabled(False)
        self.win.refresh_requests()


class NewGroupDialog(QDialog):
    def __init__(self, friends: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Nouveau groupe")
        self.setFixedWidth(420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(9)
        t = QLabel("Créer un groupe chiffré")
        t.setObjectName("cardTitle")
        lay.addWidget(t)
        h = QLabel("La clé du groupe (AES-256) est générée ici, puis emballée pour chaque membre via X25519.")
        h.setObjectName("hint")
        h.setWordWrap(True)
        lay.addWidget(h)
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("Nom du groupe (ex. Atelier SWBS)")
        self.ed_name.setMaxLength(60)
        lay.addWidget(self.ed_name)
        lbl = QLabel("Membres (tes amis)")
        lbl.setObjectName("section")
        lay.addWidget(lbl)
        self.list = QListWidget()
        self.list.setFixedHeight(200)
        for f in friends:
            it = QListWidgetItem(f"{f['username']}{'  ·  en ligne' if f.get('online') else ''}")
            it.setData(Qt.ItemDataRole.UserRole, f["username"])
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(it)
        if not friends:
            self.list.addItem("Aucun ami pour l'instant — ajoute d'abord un contact.")
        lay.addWidget(self.list)
        self.lbl_err = QLabel("")
        self.lbl_err.setObjectName("hint")
        lay.addWidget(self.lbl_err)
        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = mkbutton("Annuler")
        b_cancel.clicked.connect(self.reject)
        b_ok = mkbutton("Créer le groupe", "primary")
        b_ok.clicked.connect(self._ok)
        row.addWidget(b_cancel)
        row.addWidget(b_ok)
        lay.addLayout(row)

    def _ok(self) -> None:
        name = self.ed_name.text().strip()
        members = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.flags() & Qt.ItemFlag.ItemIsUserCheckable and it.checkState() == Qt.CheckState.Checked:
                members.append(it.data(Qt.ItemDataRole.UserRole))
        if not name:
            self.lbl_err.setText("Donne un nom au groupe.")
            return
        if not members:
            self.lbl_err.setText("Sélectionne au moins un ami.")
            return
        self._result = (name, members)
        self.accept()

    def result_value(self) -> tuple[str, list[str]]:
        return getattr(self, "_result", ("", []))


class AddMemberDialog(QDialog):
    def __init__(self, candidates: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ajouter des membres")
        self.setFixedWidth(380)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        t = QLabel("Ajouter des amis au groupe")
        t.setObjectName("cardTitle")
        lay.addWidget(t)
        self.list = QListWidget()
        self.list.setFixedHeight(190)
        for f in candidates:
            it = QListWidgetItem(f["username"])
            it.setData(Qt.ItemDataRole.UserRole, f["username"])
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(it)
        if not candidates:
            self.list.addItem("Tous tes amis sont déjà membres.")
        lay.addWidget(self.list)
        row = QHBoxLayout()
        row.addStretch(1)
        b_cancel = mkbutton("Annuler")
        b_cancel.clicked.connect(self.reject)
        b_ok = mkbutton("Ajouter", "primary")
        b_ok.clicked.connect(self._ok)
        row.addWidget(b_cancel)
        row.addWidget(b_ok)
        lay.addLayout(row)

    def _ok(self) -> None:
        picked = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if (it.flags() & Qt.ItemFlag.ItemIsUserCheckable) and it.checkState() == Qt.CheckState.Checked:
                picked.append(it.data(Qt.ItemDataRole.UserRole))
        self._picked = picked
        if picked:
            self.accept()

    def picked(self) -> list[str]:
        return getattr(self, "_picked", [])


class SettingsDialog(QDialog):
    logout_requested = Signal()
    delete_requested = Signal(str)

    def __init__(self, win: "MainWindow", parent=None):
        super().__init__(parent or win)
        self.win = win
        self.setWindowTitle("Réglages")
        self.setFixedWidth(470)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(9)
        t = QLabel("Réglages de connexion et de stockage")
        t.setObjectName("cardTitle")
        lay.addWidget(t)

        lbl = QLabel("Adresse du relais")
        lbl.setObjectName("fieldLabel")
        lay.addWidget(lbl)
        self.ed_url = QLineEdit(win.cfg.get("relay_url", ""))
        self.ed_url.setPlaceholderText("ws://127.0.0.1:8787 ou wss://relais.exemple.fr")
        lay.addWidget(self.ed_url)

        lbl = QLabel("Dossier des fichiers reçus")
        lbl.setObjectName("fieldLabel")
        lay.addWidget(lbl)
        row = QHBoxLayout()
        self.ed_dir = QLineEdit(win.cfg.get("download_dir", ""))
        row.addWidget(self.ed_dir, 1)
        b_browse = mkbutton("Parcourir…")
        b_browse.clicked.connect(self._browse)
        row.addWidget(b_browse)
        lay.addLayout(row)

        self.chk_notif = QCheckBox("Notifications Windows à la réception d'un message")
        self.chk_notif.setChecked(bool(win.cfg.get("notifications", True)))
        lay.addWidget(self.chk_notif)
        self.chk_auto = QCheckBox("Télécharger automatiquement les fichiers reçus")
        self.chk_auto.setChecked(bool(win.cfg.get("auto_download", False)))
        lay.addWidget(self.chk_auto)

        info = QLabel(f"Version {THEME_VERSION} · profil : {win.profile.get('username', '—')} · "
                      f"offre {win.profile.get('plan_label', 'Gratuit')} · relais {win.cfg.get('relay_url', '')}")
        info.setObjectName("hint")
        info.setWordWrap(True)
        lay.addWidget(info)

        row = QHBoxLayout()
        b_logout = mkbutton("Se déconnecter", "danger")
        b_logout.clicked.connect(self._logout)
        row.addWidget(b_logout)
        b_del = mkbutton("Supprimer mon compte", "danger")
        b_del.clicked.connect(self._delete)
        row.addWidget(b_del)
        row.addStretch(1)
        b_save = mkbutton("Enregistrer", "primary")
        b_save.clicked.connect(self._save)
        row.addWidget(b_save)
        lay.addLayout(row)
        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("hint")
        lay.addWidget(self.lbl_status)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Dossier des fichiers reçus", self.ed_dir.text() or os.path.expanduser("~"))
        if d:
            self.ed_dir.setText(d)

    def _save(self) -> None:
        url = self.ed_url.text().strip() or "ws://127.0.0.1:8787"
        self.win.cfg["relay_url"] = url
        self.win.cfg["download_dir"] = self.ed_dir.text().strip() or self.win.cfg["download_dir"]
        self.win.cfg["notifications"] = bool(self.chk_notif.isChecked())
        self.win.cfg["auto_download"] = bool(self.chk_auto.isChecked())
        save_config(self.win.cfg)
        self.lbl_status.setText("Réglages enregistrés.")
        self.win.set_status("Réglages enregistrés")

    def _logout(self) -> None:
        self.accept()
        self.logout_requested.emit()

    def _delete(self) -> None:
        pw, ok = QInputDialog.getText(self, "Supprimer mon compte", "Confirme ton mot de passe pour supprimer définitivement le compte :",
                                      QLineEdit.EchoMode.Password)
        if ok and pw:
            self.accept()
            self.delete_requested.emit(pw)


# ======================================================================
# Details panel
# ======================================================================

class DetailsPanel(QFrame):
    remove_friend = Signal(str)
    add_member = Signal(str)
    rename_group = Signal(str)
    leave_group = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setFixedWidth(268)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 14)
        lay.setSpacing(10)
        sec = QLabel("DÉTAILS")
        sec.setObjectName("section")
        lay.addWidget(sec)
        self.avatar_holder = QHBoxLayout()
        self.avatar_holder.setContentsMargins(0, 0, 0, 0)
        self.avatar_holder.addStretch(1)
        lay.addLayout(self.avatar_holder)
        self.lbl_title = QLabel("")
        self.lbl_title.setObjectName("chatTitle")
        self.lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_title.setWordWrap(True)
        self.lbl_title.setMaximumHeight(44)
        lay.addWidget(self.lbl_title)
        self.lbl_sub = QLabel("")
        self.lbl_sub.setObjectName("chatSub")
        self.lbl_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_sub.setWordWrap(True)
        self.lbl_sub.setMaximumHeight(34)
        lay.addWidget(self.lbl_sub)
        self.lbl_badge = QLabel("")
        self.lbl_badge.setObjectName("badge")
        self.lbl_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_badge.setMaximumHeight(24)
        self.lbl_badge.setVisible(False)
        lay.addWidget(self.lbl_badge, 0, Qt.AlignmentFlag.AlignHCenter)

        self.lbl_fp_title = QLabel("EMPREINTE DE LA CLÉ")
        self.lbl_fp_title.setObjectName("section")
        lay.addWidget(self.lbl_fp_title)
        self.lbl_fp = QLabel("—")
        self.lbl_fp.setObjectName("bigCode")
        self.lbl_fp.setWordWrap(True)
        lay.addWidget(self.lbl_fp)

        self.lbl_members_title = QLabel("MEMBRES")
        self.lbl_members_title.setObjectName("section")
        lay.addWidget(self.lbl_members_title)
        self.members_area = QScrollArea()
        self.members_area.setWidgetResizable(True)
        self.members_area.setMinimumHeight(120)
        self.members_box = QWidget()
        self.members_lay = QVBoxLayout(self.members_box)
        self.members_lay.setContentsMargins(0, 0, 0, 0)
        self.members_lay.setSpacing(4)
        self.members_lay.addStretch(1)
        self.members_area.setWidget(self.members_box)
        lay.addWidget(self.members_area, 1)

        self.btn_add = mkbutton("Ajouter un membre", "small")
        self.btn_add.clicked.connect(lambda: self._group_id and self.add_member.emit(self._group_id))
        lay.addWidget(self.btn_add)
        self.btn_rename = mkbutton("Renommer le groupe", "small")
        self.btn_rename.clicked.connect(lambda: self._group_id and self.rename_group.emit(self._group_id))
        lay.addWidget(self.btn_rename)
        self.btn_remove = mkbutton("Retirer de mes contacts", "danger small")
        self.btn_remove.clicked.connect(lambda: self._dm_user and self.remove_friend.emit(self._dm_user))
        lay.addWidget(self.btn_remove)
        self.btn_leave = mkbutton("Quitter le groupe", "danger small")
        self.btn_leave.clicked.connect(lambda: self._group_id and self.leave_group.emit(self._group_id))
        lay.addWidget(self.btn_leave)

        note = QLabel("Chiffrement AES-256-GCM de bout en bout (mode hybride). Le relais ne voit que des enveloppes.")
        note.setObjectName("hint")
        note.setWordWrap(True)
        lay.addWidget(note)
        self._dm_user: str | None = None
        self._group_id: str | None = None
        self._avatar: Avatar | None = None

    def _clear_members(self) -> None:
        while self.members_lay.count() > 1:
            item = self.members_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _set_avatar(self, name: str, size: int = 64, me: bool = False) -> None:
        if self._avatar is not None:
            self.avatar_holder.removeWidget(self._avatar)
            self._avatar.deleteLater()
        self._avatar = Avatar(name, size, me)
        self.avatar_holder.insertWidget(0, self._avatar)

    def clear(self) -> None:
        self._dm_user = None
        self._group_id = None
        self._clear_members()
        self.lbl_title.setText("—")
        self.lbl_sub.setText("Sélectionne une conversation")
        self.lbl_fp.setText("—")
        self.lbl_badge.setVisible(False)
        for b in (self.btn_add, self.btn_rename, self.btn_remove, self.btn_leave, self.members_area, self.lbl_members_title, self.lbl_fp_title, self.lbl_fp):
            b.setVisible(False)

    def show_dm(self, friend: dict) -> None:
        self.clear()
        self._dm_user = friend["username"]
        self._set_avatar(friend["username"], 64)
        self.lbl_title.setText(friend["username"])
        online = bool(friend.get("online"))
        self.lbl_sub.setText("En ligne" if online else f"Vu {fmt_time(friend.get('last_seen') or 0) or 'récemment'}")
        self.lbl_badge.setText(PLANS.get(friend.get("plan", "free"), PLANS["free"])["label"])
        self.lbl_badge.setObjectName("badgePro" if friend.get("plan") == "pro" else "badge")
        self.lbl_badge.style().unpolish(self.lbl_badge); self.lbl_badge.style().polish(self.lbl_badge)
        self.lbl_badge.setVisible(True)
        for w in (self.lbl_fp_title, self.lbl_fp, self.btn_remove):
            w.setVisible(True)
        self.lbl_fp.setText(engine.fingerprint(friend.get("pub_key", "")))

    def show_group(self, group: dict, me: str) -> None:
        self.clear()
        self._group_id = group["id"]
        self._set_avatar(group["name"], 64)
        self.lbl_title.setText(group["name"])
        members = group.get("members", [])
        self.lbl_sub.setText(f"Groupe chiffré · {len(members)} membre(s)")
        badges = []
        if group.get("owner") == me:
            badges.append("Créateur")
        self.lbl_badge.setText(" · ".join(badges))
        self.lbl_badge.setVisible(bool(badges))
        for w in (self.lbl_members_title, self.members_area, self.btn_leave):
            w.setVisible(True)
        if group.get("owner") == me:
            self.btn_add.setVisible(True)
            self.btn_rename.setVisible(True)
        for m in members:
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(2, 2, 2, 2)
            hl.setSpacing(6)
            av = Avatar(m["username"], 26)
            hl.addWidget(av)
            name = QLabel(m["username"] + (" (toi)" if m["username"] == me else ""))
            name.setStyleSheet("font-size:11px; font-weight:600;")
            hl.addWidget(name, 1)
            if m["username"] == group.get("owner"):
                tag = QLabel("créateur")
                tag.setObjectName("badge")
                hl.addWidget(tag)
            self.members_lay.insertWidget(self.members_lay.count() - 1, row)


# ======================================================================
# Chat view
# ======================================================================

class ChatView(QWidget):
    send_text = Signal(str)
    send_file = Signal()
    open_saved = Signal(str)
    download_file = Signal(int)
    typing_ping = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind: str | None = None
        self.peer: str | None = None
        self.bubbles: dict[int, MessageBubble] = {}
        self._typing_timer = QTimer(self)
        self._typing_timer.setSingleShot(True)
        self._typing_timer.timeout.connect(lambda: self.lbl_typing.setText(" "))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        header = QFrame()
        header.setObjectName("header")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(16, 10, 14, 10)
        hl.setSpacing(10)
        self.avatar = Avatar("?", 38)
        hl.addWidget(self.avatar)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.lbl_title = QLabel("Choisis une conversation")
        self.lbl_title.setObjectName("chatTitle")
        col.addWidget(self.lbl_title)
        self.lbl_sub = QLabel("Tes messages sont chiffrés avant de quitter ce PC.")
        self.lbl_sub.setObjectName("chatSub")
        col.addWidget(self.lbl_sub)
        hl.addLayout(col, 1)
        self.lbl_crypt = QLabel("CHIFFRÉ AES-256")
        self.lbl_crypt.setObjectName("badge")
        hl.addWidget(self.lbl_crypt)
        lay.addWidget(header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.messages_box = QWidget()
        self.messages_lay = QVBoxLayout(self.messages_box)
        self.messages_lay.setContentsMargins(8, 8, 8, 8)
        self.messages_lay.setSpacing(4)
        self.messages_lay.addStretch(1)
        self.scroll.setWidget(self.messages_box)
        lay.addWidget(self.scroll, 1)
        self.empty = QLabel("Sélectionne un ami ou un groupe dans la liste de gauche.")
        self.empty.setObjectName("emptyState")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.empty)

        self.lbl_typing = QLabel(" ")
        self.lbl_typing.setObjectName("hint")
        lay.addWidget(self.lbl_typing)

        composer = QFrame()
        composer.setObjectName("composer")
        cl = QVBoxLayout(composer)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_attach = mkbutton("Joindre", "attach", "Envoyer un fichier chiffré (max 25 Mo en Gratuit, 2 Go en Pro)")
        self.btn_attach.clicked.connect(self.send_file.emit)
        row.addWidget(self.btn_attach)
        self.input = ChatInput()
        self.input.setPlaceholderText("Écris un message…  (Entrée pour envoyer, Maj+Entrée pour une ligne)")
        self.input.setFixedHeight(56)
        self.input.submitted.connect(self._submit)
        self.input.textChanged.connect(self._on_text)
        row.addWidget(self.input, 1)
        self.btn_send = mkbutton("Envoyer", "primary")
        self.btn_send.setMinimumHeight(40)
        self.btn_send.clicked.connect(self._submit)
        row.addWidget(self.btn_send)
        cl.addLayout(row)
        self.upload_box = QWidget()
        ul = QHBoxLayout(self.upload_box)
        ul.setContentsMargins(0, 0, 0, 0)
        ul.setSpacing(8)
        self.lbl_upload = QLabel("")
        self.lbl_upload.setObjectName("hint")
        ul.addWidget(self.lbl_upload, 1)
        self.bar_upload = QProgressBar()
        self.bar_upload.setFixedWidth(190)
        self.bar_upload.setRange(0, 100)
        self.bar_upload.setFixedHeight(12)
        ul.addWidget(self.bar_upload)
        self.upload_box.setVisible(False)
        cl.addWidget(self.upload_box)
        lay.addWidget(composer)
        self.set_conversation(None, None)

    # ---------------------------------------------------------------- conversation
    def set_header(self, title: str, sub: str, avatar_name: str) -> None:
        self.lbl_title.setText(title)
        self.lbl_sub.setText(sub)
        self.avatar.set_name(avatar_name)

    def set_conversation(self, kind: str | None, peer: str | None) -> None:
        self.kind, self.peer = kind, peer
        active = kind is not None
        self.input.setEnabled(active)
        self.btn_send.setEnabled(active)
        self.btn_attach.setEnabled(active)
        self.scroll.setVisible(active)
        self.empty.setVisible(not active)
        self.lbl_typing.setVisible(active)
        if not active:
            self.lbl_title.setText("Choisis une conversation")
            self.lbl_sub.setText("Tes messages sont chiffrés avant de quitter ce PC.")
            self.avatar.set_name("?")

    def clear_messages(self) -> None:
        while self.messages_lay.count() > 1:
            item = self.messages_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.bubbles.clear()

    def load(self, messages: list[dict]) -> None:
        self.clear_messages()
        for m in messages:
            self._add(m)
        QTimer.singleShot(0, self._scroll_bottom)

    def _add(self, msg: dict) -> None:
        bubble = MessageBubble(msg)
        if bubble.file_card is not None:
            bubble.file_card.download_requested.connect(self.download_file.emit)
            bubble.file_card.open_requested.connect(self.open_saved.emit)
            self.bubbles[int(msg.get("id", 0))] = bubble
        self.messages_lay.insertWidget(self.messages_lay.count() - 1, bubble)
        QTimer.singleShot(0, self._scroll_bottom)

    def append(self, msg: dict) -> None:
        self._add(msg)

    def replace(self, messages: list[dict]) -> None:
        self.load(messages)

    def _scroll_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        # word-wrapped bubbles settle their height one layout pass later
        QTimer.singleShot(40, lambda: bar.setValue(bar.maximum()))
        QTimer.singleShot(140, lambda: bar.setValue(bar.maximum()))

    def show_typing(self, who: str) -> None:
        self.lbl_typing.setText(f"{who} écrit…")
        self._typing_timer.start(3200)

    def _on_text(self) -> None:
        if self.kind:
            self.typing_ping.emit()

    def _submit(self) -> None:
        if not self.kind:
            return
        text = self.input.toPlainText().strip()
        if not text:
            return
        self.input.setPlainText("")
        self.send_text.emit(text)

    def set_upload(self, name: str, done: int, total: int, error: str | None = None) -> None:
        if error:
            self.lbl_upload.setText(f"Échec de l'envoi de {name} : {error}")
            self.bar_upload.setVisible(False)
            self.upload_box.setVisible(True)
            return
        self.upload_box.setVisible(True)
        self.lbl_upload.setText(f"Envoi chiffré de {name} — {done}/{total} morceaux")
        self.bar_upload.setVisible(True)
        self.bar_upload.setValue(int(done * 100 / max(1, total)))
        if done >= total:
            QTimer.singleShot(1800, lambda: self.upload_box.setVisible(False))


# ======================================================================
# Main window
# ======================================================================

class _ApiBridge(QObject):
    done = Signal(str, object, object)
    transfer = Signal(str, object, object)


class _LocalRelayBridge(QObject):
    ready = Signal(str, object)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.setWindowIcon(app_icon())
        self.cfg = load_config()
        self.store: Store | None = None
        self.net = RelayConnection()
        self.profile: dict = {}
        self.priv: bytes | None = None
        self.my_pub_hex: str = ""
        self.current: tuple[str, str] | None = None
        self._cbs: dict[str, Callable[[dict | None, str | None], None]] = {}
        self._tag = 0
        self._pending_password: str | None = None
        self._registering = False
        self._intentional = False
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.setInterval(4000)
        self._reconnect_timer.timeout.connect(self._try_reconnect)
        self._pending_requests: list[dict] = []
        self._last_typing_sent = 0.0
        self._last_read_sent: dict[tuple[str, str], int] = {}
        self._dl_tokens: dict[str, int] = {}
        self.api_bridge = _ApiBridge()
        self.api_bridge.done.connect(self._on_api_done)
        self.api_bridge.transfer.connect(self._on_transfer)
        self.local_relay = RelaySupervisor()
        self._relay_bridge = _LocalRelayBridge()
        self._relay_bridge.ready.connect(self._net_connect)

        self.net.bridge.event.connect(self.on_event)
        self.net.bridge.state.connect(self.on_state)

        self._build_ui()
        self._setup_tray()

        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        aw, ah = (avail.width(), avail.height()) if avail is not None else (1366, 728)
        w, h = compute_window_size(aw, ah)
        self.resize(w, h)

        QTimer.singleShot(60, self._boot)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = Backdrop()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(10, 10, 10, 8)
        outer.setSpacing(0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        self.auth = AuthPage()
        self.auth.set_url(self.cfg.get("relay_url", ""))
        self.auth.login_requested.connect(self.do_login)
        self.auth.register_requested.connect(self.do_register)
        self.auth.url_changed.connect(self._on_url_changed)
        self.stack.addWidget(self.auth)

        chat_page = QWidget()
        hl = QHBoxLayout(chat_page)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(10)
        hl.addWidget(self._build_sidebar())

        self.chat = ChatView()
        self.chat.send_text.connect(self.send_current_text)
        self.chat.send_file.connect(self.pick_and_send_file)
        self.chat.download_file.connect(self.download_file)
        self.chat.open_saved.connect(self._open_saved)
        self.chat.typing_ping.connect(self._send_typing)
        hl.addWidget(self.chat, 1)

        self.details = DetailsPanel()
        self.details.remove_friend.connect(self.remove_friend)
        self.details.add_member.connect(self.group_add_member)
        self.details.rename_group.connect(self.group_rename)
        self.details.leave_group.connect(self.group_leave)
        hl.addWidget(self.details)
        self.stack.addWidget(chat_page)

        sb = self.statusBar()
        self.lbl_conn = QLabel("Hors ligne")
        self.lbl_version = QLabel(f"{APP_NAME} {APP_VERSION} · relais {self.cfg.get('relay_url', '')}")
        sb.addWidget(self.lbl_conn)
        sb.addPermanentWidget(self.lbl_version)
        self._chat_page = chat_page

    def _build_sidebar(self) -> QFrame:
        side = QFrame()
        side.setObjectName("panel")
        side.setFixedWidth(298)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(12, 12, 12, 10)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.av_me = Avatar("?", 40, me=True)
        head.addWidget(self.av_me)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.lbl_me = QLabel("—")
        self.lbl_me.setStyleSheet("font-weight:800; font-size:13px; color:#ffffff;")
        col.addWidget(self.lbl_me)
        self.lbl_plan = QLabel("Gratuit")
        self.lbl_plan.setObjectName("badge")
        self.lbl_plan.setMaximumHeight(22)
        col.addWidget(self.lbl_plan, 0, Qt.AlignmentFlag.AlignLeft)
        head.addLayout(col, 1)
        self.btn_settings = mkbutton("Réglages", "small")
        self.btn_settings.clicked.connect(self.open_settings)
        head.addWidget(self.btn_settings)
        lay.addLayout(head)

        code_row = QHBoxLayout()
        code_row.setSpacing(6)
        code_lbl = QLabel("Code ami")
        code_lbl.setObjectName("hint")
        code_row.addWidget(code_lbl)
        self.lbl_code = QLabel("SWBS-····-····")
        self.lbl_code.setObjectName("bigCode")
        code_row.addWidget(self.lbl_code, 1)
        self.btn_copy = mkbutton("Copier", "small")
        self.btn_copy.clicked.connect(self._copy_code)
        code_row.addWidget(self.btn_copy)
        lay.addLayout(code_row)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.btn_add_friend = mkbutton("Ajouter un ami")
        self.btn_add_friend.clicked.connect(self.open_add_friend)
        actions.addWidget(self.btn_add_friend, 1)
        self.btn_new_group = mkbutton("Nouveau groupe")
        self.btn_new_group.clicked.connect(self.open_new_group)
        actions.addWidget(self.btn_new_group, 1)
        lay.addLayout(actions)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Rechercher une conversation…")
        self.ed_search.textChanged.connect(self.refresh_sidebar)
        lay.addWidget(self.ed_search)

        sec = QLabel("CONVERSATIONS")
        sec.setObjectName("section")
        lay.addWidget(sec)

        self.conv_scroll = QScrollArea()
        self.conv_scroll.setWidgetResizable(True)
        self.conv_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.conv_box = QWidget()
        self.conv_lay = QVBoxLayout(self.conv_box)
        self.conv_lay.setContentsMargins(0, 0, 0, 0)
        self.conv_lay.setSpacing(4)
        self.conv_lay.addStretch(1)
        self.conv_scroll.setWidget(self.conv_box)
        lay.addWidget(self.conv_scroll, 1)

        self.lbl_side_foot = QLabel("Chiffrement local · 0 message en attente")
        self.lbl_side_foot.setObjectName("hint")
        lay.addWidget(self.lbl_side_foot)
        return side

    def _setup_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        try:
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.tray = QSystemTrayIcon(app_icon(), self)
                self.tray.setToolTip(f"{APP_NAME} {APP_VERSION}")
                self.tray.show()
        except Exception:
            self.tray = None

    def _notify(self, title: str, body: str) -> None:
        if not self.cfg.get("notifications", True):
            return
        try:
            if self.tray is not None and not self.isActiveWindow():
                self.tray.showMessage(title, body, app_icon(), 4000)
        except Exception:
            pass

    def set_status(self, text: str) -> None:
        self.lbl_conn.setText(text)

    # ------------------------------------------------------------------ api helper
    def api(self, op: str, cb: Callable[[dict | None, str | None], None] | None = None, **fields: Any) -> None:
        self._tag += 1
        tag = f"{op}:{self._tag}"
        if cb is not None:
            self._cbs[tag] = cb

        def work() -> None:
            try:
                res = self.net.request(op, **fields)
            except RelayError as exc:
                err = exc.message
                res = None
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
                res = None
            else:
                err = None
            try:
                self.api_bridge.done.emit(tag, res, err)
            except RuntimeError:
                pass

        threading.Thread(target=work, name=f"api-{op}", daemon=True).start()

    def _on_api_done(self, tag: str, res: object, err: object) -> None:
        cb = self._cbs.pop(tag, None)
        if cb is not None:
            try:
                cb(res if isinstance(res, dict) else None, err if isinstance(err, str) else None)
            except Exception:
                pass

    # ------------------------------------------------------------------ boot / auth
    def _connect_with_local(self, url: str, frame: dict) -> None:
        """Start the bundled loopback relay if needed, then open the connection."""
        threading.Thread(target=self._ensure_relay_then_connect, args=(url, frame),
                         name="relay-bootstrap", daemon=True).start()

    def _ensure_relay_then_connect(self, url: str, frame: dict) -> None:
        try:
            self.local_relay.ensure(url)
        except Exception:
            pass
        try:
            self._relay_bridge.ready.emit(url, frame)
        except RuntimeError:
            pass

    def _net_connect(self, url: str, frame: object) -> None:
        if isinstance(frame, dict):
            self.net.connect(url, frame)

    def _boot(self) -> None:
        last = self.cfg.get("last_username") or ""
        if not last:
            return
        store = self._open_store(last)
        token = store.token()
        priv = store.load_priv()
        if token and priv:
            self.store = store
            self.priv = priv
            self.auth.set_busy(True, "Reconnexion…")
            self._intentional = False
            self._connect_with_local(self.cfg["relay_url"], {"op": "auth", "token": token})
        else:
            store.close()

    def _open_store(self, username: str) -> Store:
        path = os.path.join(config_dir(), f"store-{username}.db")
        return Store(path)

    def _on_url_changed(self, url: str) -> None:
        if url:
            self.cfg["relay_url"] = url
            save_config(self.cfg)
            self.lbl_version.setText(f"{APP_NAME} {APP_VERSION} · relais {url}")

    def do_login(self, username: str, password: str, url: str) -> None:
        self._pending_password = password
        self._registering = False
        self._intentional = False
        self.cfg["relay_url"] = url
        save_config(self.cfg)
        self.auth.set_busy(True, "Connexion au relais…")
        self._connect_with_local(url, {"op": "login", "username": username, "password": password, "device_id": "desktop"})

    def do_register(self, username: str, password: str, url: str) -> None:
        self._pending_password = password
        self._registering = True
        self._intentional = False
        self.cfg["relay_url"] = url
        save_config(self.cfg)
        self.auth.set_busy(True, "Génération de ta clé X25519…")
        try:
            priv, pub = cc.new_identity()
            wrapped = cc.wrap_private(priv, password)
        except Exception as exc:
            self.auth.set_busy(False)
            self.auth.show_error(f"Erreur de génération de clé : {exc}")
            return
        self._pending_priv = priv
        self._connect_with_local(url, {"op": "register", "username": username, "password": password,
                                       "pub_key": pub.hex(), "priv_wrapped": wrapped, "device_id": "desktop"})

    def on_state(self, name: str, detail: str) -> None:
        if name == "connecting":
            if self.stack.currentIndex() == 0:
                self.auth.show_info("Connexion au relais…")
            self.set_status("Connexion…")
        elif name == "connected":
            res = self.net.auth_result or {}
            self._on_authenticated(res)
        elif name in ("disconnected", "error"):
            self.set_status("Hors ligne — reconnexion…" if self.profile and not self._intentional else "Hors ligne")
            if self.stack.currentIndex() == 0:
                self.auth.set_busy(False)
                self.auth.show_error(detail or "Connexion perdue.")
            elif not self._intentional and self.store is not None and self.store.token():
                self._reconnect_timer.start()

    def _try_reconnect(self) -> None:
        if self._intentional or self.store is None:
            return
        token = self.store.token()
        if token:
            self._reconnect_timer.start()
            self._connect_with_local(self.cfg["relay_url"], {"op": "auth", "token": token})

    def _on_authenticated(self, res: dict) -> None:
        profile = res.get("profile") or {}
        username = profile.get("username", "")
        if not username:
            self.auth.set_busy(False)
            self.auth.show_error("Réponse du relais incomplète.")
            return
        # Resolve the identity private key
        priv: bytes | None = None
        if self._registering and getattr(self, "_pending_priv", None):
            priv = self._pending_priv
            self._pending_priv = None
        elif res.get("priv_wrapped") and self._pending_password:
            try:
                priv = cc.unwrap_private(res["priv_wrapped"], self._pending_password)
            except Exception:
                self.auth.set_busy(False)
                self.auth.show_error("Impossible de déverrouiller ta clé : mot de passe incorrect ?")
                self.net.disconnect()
                return
        elif self.priv:
            priv = self.priv
        if priv is None:
            self.auth.set_busy(False)
            self.auth.show_error("Clé locale introuvable sur ce PC. Reconnecte-toi avec ton mot de passe.")
            self.net.disconnect()
            return
        self.priv = priv
        self.profile = profile
        self.my_pub_hex = profile.get("pub_key", "")
        if not self.store or self.store.path != os.path.join(config_dir(), f"store-{username}.db"):
            if self.store is not None and self.store.path != os.path.join(config_dir(), f"store-{username}.db"):
                self.store.close()
            self.store = self._open_store(username)
            self.store.save_priv(priv)
        token = res.get("token") or self.store.token()
        self.store.save_token(token)
        self.store.save_profile(profile)
        self._pending_password = None
        self._registering = False
        self.cfg["last_username"] = username
        save_config(self.cfg)

        self._apply_profile_ui()
        self.stack.setCurrentIndex(1)
        self.auth.set_busy(False)
        self.auth.lbl_msg.setText("")
        self.set_status("Connecté")
        self.details.clear()
        self.chat.set_conversation(None, None)
        self.refresh_friends()
        self.refresh_groups()
        self.refresh_requests()
        self.refresh_sidebar()
        self.refresh_side_foot()

    def _apply_profile_ui(self) -> None:
        username = self.profile.get("username", "—")
        self.av_me.set_name(username)
        self.lbl_me.setText(username)
        plan = self.profile.get("plan", "free")
        self.lbl_plan.setText(self.profile.get("plan_label") or PLANS.get(plan, PLANS["free"])["label"])
        self.lbl_plan.setObjectName("badgePro" if plan == "pro" else "badge")
        self.lbl_plan.style().unpolish(self.lbl_plan); self.lbl_plan.style().polish(self.lbl_plan)
        self.lbl_code.setText(self.profile.get("friend_code", "SWBS-····-····"))

    def _copy_code(self) -> None:
        QApplication.clipboard().setText(self.profile.get("friend_code", ""))
        self.set_status("Code ami copié dans le presse-papiers")

    # ------------------------------------------------------------------ data refresh
    def refresh_friends(self) -> None:
        self.api("friends_list", self._on_friends)

    def _on_friends(self, res: dict | None, err: str | None) -> None:
        if err or not res or self.store is None:
            return
        for f in res.get("friends", []):
            self.store.upsert_friend(f["username"], f["pub_key"], f.get("last_seen", 0), f.get("plan", "free"), bool(f.get("online")))
        # prune friends that disappeared server-side (only when the full list is authoritative)
        known = {f["username"] for f in res.get("friends", [])}
        for f in self.store.friends():
            if f["username"] not in known:
                self.store.remove_friend(f["username"])
        self.refresh_sidebar()
        self.refresh_current_header()
        if self.current and self.current[0] == "dm":
            fr = self.store.get_friend(self.current[1])
            if fr:
                self.details.show_dm(fr)

    def refresh_groups(self) -> None:
        self.api("groups_list", self._on_groups)

    def _on_groups(self, res: dict | None, err: str | None) -> None:
        if err or not res or self.store is None:
            return
        for g in res.get("groups", []):
            if self.store.get_group(g["id"]) is not None:
                self.store.upsert_group(g)
        self.refresh_sidebar()
        if self.current and self.current[0] == "group":
            grp = self.store.get_group(self.current[1])
            if grp:
                self.refresh_current_header()
                self.details.show_group({**grp, "members": self._group_members_merged(grp)}, self.profile.get("username", ""))

    def refresh_requests(self) -> None:
        self.api("requests_list", self._on_requests)

    def _on_requests(self, res: dict | None, err: str | None) -> None:
        if err or not res:
            return
        self._pending_requests = res.get("requests", [])
        n = len(self._pending_requests)
        self.btn_add_friend.setText(f"Ajouter un ami ({n})" if n else "Ajouter un ami")

    def refresh_sidebar(self) -> None:
        if self.store is None:
            return
        while self.conv_lay.count() > 1:
            item = self.conv_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        query = self.ed_search.text().strip().lower()
        convs = self.store.conversations()
        shown = 0
        for c in convs:
            if query and query not in c["title"].lower():
                continue
            item = ConvItem(c)
            if self.current == (c["kind"], c["peer"]):
                item.set_selected(True)
            item.clicked.connect(self.open_conversation)
            self.conv_lay.insertWidget(self.conv_lay.count() - 1, item)
            shown += 1
        if shown == 0:
            lbl = QLabel("Aucune conversation. Ajoute un ami avec son code, ou crée un groupe.")
            lbl.setObjectName("hint")
            lbl.setWordWrap(True)
            self.conv_lay.insertWidget(self.conv_lay.count() - 1, lbl)
        self.refresh_side_foot()

    def refresh_side_foot(self) -> None:
        if self.store is None:
            return
        unread = self.store.total_unread()
        nf = len(self.store.friends())
        ng = len(self.store.groups())
        self.lbl_side_foot.setText(f"{nf} ami(s) · {ng} groupe(s) · {unread} non lu(s)")

    # ------------------------------------------------------------------ conversations
    def open_conversation(self, kind: str, peer: str) -> None:
        if self.store is None:
            return
        self.current = (kind, peer)
        self.chat.set_conversation(kind, peer)
        self.refresh_current_header()
        self.chat.load(self.store.messages(kind, peer))
        self.store.mark_read(kind, peer)
        self.refresh_sidebar()
        self._send_read_marker()
        if kind == "dm":
            fr = self.store.get_friend(peer)
            if fr:
                self.details.show_dm(fr)
            self.api("history", self._on_history, kind=kind, target=peer, limit=100) if not self.store.messages(kind, peer) else None
        else:
            grp = self.store.get_group(peer)
            if grp:
                self.details.show_group({**grp, "members": self._group_members_merged(grp)}, self.profile.get("username", ""))

    def _group_members_merged(self, grp: dict) -> list[dict]:
        members = grp.get("members") or []
        out = []
        for m in members:
            if isinstance(m, dict):
                out.append(m)
            else:
                fr = self.store.get_friend(str(m)) if self.store else None
                out.append({"username": str(m), "pub_key": fr["pub_key"] if fr else ""})
        return out

    def refresh_current_header(self) -> None:
        if not self.current or self.store is None:
            return
        kind, peer = self.current
        if kind == "dm":
            fr = self.store.get_friend(peer)
            if not fr:
                return
            sub = "En ligne" if fr.get("online") else f"Hors ligne · vu {fmt_time(fr.get('last_seen') or 0) or 'récemment'}"
            self.chat.set_header(peer, sub, peer)
        else:
            grp = self.store.get_group(peer)
            if not grp:
                return
            members = self._group_members_merged(grp)
            sub = f"{len(members)} membre(s) · chiffré de bout en bout"
            if grp.get("owner") == self.profile.get("username"):
                sub += " · tu es créateur"
            self.chat.set_header(grp["name"], sub, grp["name"])

    def _on_history(self, res: dict | None, err: str | None) -> None:
        if err or not res or self.store is None or self.priv is None or not self.current:
            return
        kind, peer = self.current
        if res.get("messages"):
            self._ingest_server_messages(res["messages"], ack=False)
            if self.current == (kind, peer):
                self.chat.load(self.store.messages(kind, peer))

    def close_current_conversation(self, peer: str | None = None, kind: str | None = None) -> None:
        if self.current and (peer is None or self.current[1] == peer) and (kind is None or self.current[0] == kind):
            self.current = None
            self.chat.set_conversation(None, None)
            self.details.clear()

    # ------------------------------------------------------------------ crypto keys
    def _friend_pub(self, username: str) -> str | None:
        if self.store is None:
            return None
        fr = self.store.get_friend(username)
        return fr["pub_key"] if fr else None

    def _conversation_key(self, kind: str, peer: str) -> bytes | None:
        if self.priv is None:
            return None
        if kind == "dm":
            pub = self._friend_pub(peer)
            if not pub:
                return None
            try:
                return engine.dm_key(self.priv, bytes.fromhex(self.my_pub_hex), bytes.fromhex(pub))
            except Exception:
                return None
        if self.store is None:
            return None
        grp = self.store.get_group(peer)
        if not grp or not grp.get("gkey"):
            return None
        try:
            return cc.b64d(grp["gkey"])
        except Exception:
            return None

    # ------------------------------------------------------------------ sending
    def send_current_text(self, text: str) -> None:
        if not self.current or self.store is None or self.priv is None:
            return
        kind, peer = self.current
        key = self._conversation_key(kind, peer)
        if key is None:
            self.set_status("Clé de conversation indisponible pour ce contact.")
            return
        payload = engine.text_payload(text)
        nonce, ct = engine.seal_payload(key, payload)
        client_id = engine.new_client_id()
        ts = time.time()
        local_id = self.store.add_message(kind, peer, self.profile.get("username", ""), "out", ts, payload, client_id=client_id)
        self.store.note_ts(ts)
        msg = self.store.get_message(local_id)
        if msg:
            self.chat.append(msg)
        self._dispatch_send(kind, peer, peer, client_id, nonce, ct, local_id)
        self.refresh_sidebar()

    def _dispatch_send(self, kind: str, peer: str, target: str, client_id: str, nonce: str, ct: str,
                       local_id: int | None = None) -> None:
        def done(res: dict | None, err: str | None) -> None:
            if self.store is None:
                return
            if err or not res:
                if local_id:
                    raw = self.store.get_message(local_id)
                    if raw:
                        payload = raw["payload"]
                        payload["failed"] = True
                        self.store.update_payload(local_id, payload)
                self.set_status(f"Échec d'envoi : {err or 'erreur inconnue'}")
            elif local_id:
                self.store.confirm_outgoing(client_id, int(res.get("seq", 0)), res.get("created_at"))
                self.store.note_ts(float(res.get("created_at") or time.time()))
            if self.current == (kind, peer):
                self.chat.load(self.store.messages(kind, peer))
            self.refresh_sidebar()

        self.api("send", done, kind=kind, target=target, client_id=client_id, nonce=nonce, ct=ct)

    def _send_typing(self) -> None:
        if not self.current:
            return
        now = time.time()
        if now - self._last_typing_sent < 2.2:
            return
        self._last_typing_sent = now
        kind, peer = self.current
        self.api("typing", None, to_kind=kind, to=peer)

    def _send_read_marker(self) -> None:
        if not self.current or self.store is None:
            return
        kind, peer = self.current
        up_to = self.store.max_in_seq(kind, peer)
        if up_to <= 0:
            return
        if self._last_read_sent.get((kind, peer), 0) >= up_to:
            return
        self._last_read_sent[(kind, peer)] = up_to
        self.api("read", None, peer_kind=kind, peer=peer, up_to=up_to)

    # ------------------------------------------------------------------ incoming
    def on_event(self, ev: dict) -> None:
        name = ev.get("event")
        if name == "message":
            self._handle_incoming(ev.get("message") or {})
        elif name == "sync":
            self._ingest_server_messages(ev.get("messages") or [], ack=True)
        elif name == "presence":
            if self.store is None:
                return
            user = ev.get("username", "")
            online = bool(ev.get("online"))
            self.store.set_presence(user, online, ev.get("last_seen"))
            self.refresh_sidebar()
            self.refresh_current_header()
            if self.current and self.current[0] == "dm" and self.current[1] == user:
                fr = self.store.get_friend(user)
                if fr:
                    self.details.show_dm(fr)
        elif name == "typing":
            if self.current and ev.get("to_kind") == self.current[0] and ev.get("to") == self.current[1]:
                frm = ev.get("from", "")
                self.chat.show_typing(frm if self.current[0] == "group" else "Ton contact")
        elif name == "read":
            if self.store is None:
                return
            if ev.get("peer_kind") == "dm" and isinstance(ev.get("peer"), str):
                self.store.mark_out_read("dm", ev.get("from", ev["peer"]), int(ev.get("up_to", 0)))
                if self.current == ("dm", ev.get("from")):
                    self.chat.load(self.store.messages("dm", ev["from"]))
        elif name == "friend_request":
            self.refresh_requests()
            req = ev.get("request") or {}
            self.set_status(f"Demande d'ami de {req.get('from', '?')}")
            self._notify("OllChat — demande d'ami", f"{req.get('from', '?')} veut t'ajouter.")
        elif name == "friend_accepted":
            if self.store is not None and ev.get("username"):
                self.store.upsert_friend(ev["username"], ev.get("pub_key", ""), 0, "free")
            self.refresh_friends()
            self.refresh_sidebar()
            self.set_status(f"{ev.get('username', '?')} est maintenant dans tes contacts")
        elif name == "friend_declined":
            self.set_status(f"{ev.get('username', '?')} a refusé la demande")
        elif name == "friend_removed":
            if self.store is not None and ev.get("username"):
                self.store.remove_friend(ev["username"])
                self.close_current_conversation(ev["username"], "dm")
                self.refresh_sidebar()
                self.set_status(f"{ev['username']} n'est plus dans tes contacts")
        elif name == "group_added":
            self._on_group_added(ev)
        elif name == "group_update":
            if self.store is not None and ev.get("group"):
                g = ev["group"]
                if self.store.get_group(g["id"]) is not None:
                    self.store.upsert_group(g)
                    self.refresh_sidebar()
                    if self.current == ("group", g["id"]):
                        self.refresh_current_header()
                        self.details.show_group({**self.store.get_group(g["id"])}, self.profile.get("username", ""))
        elif name == "group_removed":
            gid = ev.get("group_id")
            if self.store is not None and gid:
                self.store.remove_group(gid)
                self.close_current_conversation(gid, "group")
                self.refresh_sidebar()
                self.set_status("Tu n'es plus membre de ce groupe")

    def _on_group_added(self, ev: dict) -> None:
        if self.store is None or self.priv is None:
            return
        g = ev.get("group") or {}
        key = ev.get("key") or {}
        owner = g.get("owner", "")
        owner_pub = ""
        for m in g.get("members", []):
            if m.get("username") == owner:
                owner_pub = m.get("pub_key", "")
        if not owner_pub and owner == self.profile.get("username"):
            owner_pub = self.my_pub_hex
        gkey_b64 = ""
        if key.get("nonce") and key.get("ct") and owner_pub:
            try:
                gk = cc.unwrap_key_from(self.priv, bytes.fromhex(self.my_pub_hex), bytes.fromhex(owner_pub),
                                        key["nonce"], key["ct"])
                gkey_b64 = cc.b64e(gk)
            except Exception:
                gkey_b64 = ""
        if gkey_b64:
            self.store.upsert_group(g, gkey_b64)
        msg = engine.system_payload(f"Tu as été ajouté au groupe « {g.get('name', 'Groupe')} ».")
        self.store.add_message("group", g["id"], owner, "in", time.time(), msg)
        self.refresh_sidebar()
        self._notify("OllChat — groupe", f"Ajouté au groupe « {g.get('name', 'Groupe')} »")

    def _handle_incoming(self, m: dict) -> None:
        self._ingest_server_messages([m], ack=True)

    def _ingest_server_messages(self, messages: list[dict], ack: bool) -> None:
        if self.store is None or self.priv is None or not messages:
            return
        acked: list[int] = []
        me = self.profile.get("username", "")
        touch_current = False
        for m in messages:
            if not isinstance(m, dict):
                continue
            kind = m.get("kind")
            sender = m.get("sender", "")
            target = m.get("target", "")
            seq = int(m.get("seq", 0) or 0)
            if kind == "dm":
                peer = target if sender == me else sender
                direction = "out" if sender == me else "in"
            elif kind == "group":
                peer = target
                direction = "out" if sender == me else "in"
            else:
                continue
            key = self._conversation_key(kind, peer)
            if kind == "dm" and key is None:
                pub = self._friend_pub(peer)
                if not pub:
                    continue
                key = engine.dm_key(self.priv, bytes.fromhex(self.my_pub_hex), bytes.fromhex(pub))
            if key is None:
                continue
            payload = engine.open_payload(key, m.get("nonce", ""), m.get("ct", ""))
            if payload is None:
                payload = {"type": "system", "text": "Message indéchiffrable (clé absente ou message altéré)."}
            ts = float(m.get("created_at") or time.time())
            exists = self.store.db.execute("SELECT id, payload FROM messages WHERE client_id=? OR server_seq=?",
                                           (m.get("client_id"), seq)).fetchone()
            if exists is None:
                local_id = self.store.add_message(kind, peer, sender, direction, ts, payload,
                                                  client_id=m.get("client_id"), server_seq=seq,
                                                  read=1 if (self.current == (kind, peer) and direction == "in") else 0)
                if self.current == (kind, peer):
                    raw = self.store.get_message(local_id)
                    if raw:
                        self.chat.append(raw)
                    touch_current = True
                elif direction == "in":
                    preview = preview_payload(payload, "in")
                    title = peer if kind == "dm" else (self.store.get_group(peer) or {}).get("name", "Groupe")
                    self._notify(f"OllChat — {title}", preview)
                self.store.note_ts(ts)
                if direction == "in" and self.current != (kind, peer) and payload.get("type") == "file" and self.cfg.get("auto_download"):
                    raw = self.store.db.execute("SELECT id FROM messages WHERE client_id=?", (m.get("client_id"),)).fetchone()
                    if raw:
                        QTimer.singleShot(50, lambda lid=int(raw["id"]): self.download_file(lid))
            if ack and seq and direction == "in":
                acked.append(seq)
        if ack and acked:
            self.api("ack", None, ids=acked)
        if touch_current and self.current:
            self.store.mark_read(*self.current)
            self._send_read_marker()
        self.refresh_sidebar()

    # ------------------------------------------------------------------ file send
    def pick_and_send_file(self) -> None:
        if not self.current:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choisir un fichier à envoyer", os.path.expanduser("~"))
        if not path:
            return
        self.start_file_upload(path)

    def start_file_upload(self, path: str) -> None:
        if not self.current or self.store is None or self.priv is None:
            return
        kind, peer = self.current
        key = self._conversation_key(kind, peer)
        if key is None:
            self.set_status("Clé de conversation indisponible.")
            return
        try:
            size = os.path.getsize(path)
        except OSError as exc:
            self.set_status(f"Fichier illisible : {exc}")
            return
        lim = PLANS.get(self.profile.get("plan", "free"), PLANS["free"])
        if size > int(lim["max_file"]):
            self.set_status(f"Fichier trop volumineux pour ton offre ({fmt_bytes(size)} > {fmt_bytes(lim['max_file'])}).")
            return
        name = os.path.basename(path)
        token = f"up:{engine.new_client_id()}"
        self.chat.set_upload(name, 0, 1)
        target = peer
        sender = self.profile.get("username", "")

        def progress(done: int, total: int) -> None:
            try:
                self.api_bridge.transfer.emit(token, ("progress", name, done, total), None)
            except RuntimeError:
                pass

        def work() -> None:
            try:
                payload = engine.upload_encrypted(self.net, kind, target, path, progress, name=name)
                nonce, ct = engine.seal_payload(key, payload)
                client_id = engine.new_client_id()
                local_id = self.store.add_message(kind, peer, sender, "out", time.time(), payload, client_id=client_id)
                res = self.net.request("send", kind=kind, target=target, client_id=client_id, nonce=nonce, ct=ct)
                self.store.confirm_outgoing(client_id, int(res.get("seq", 0)), res.get("created_at"))
                self.store.note_ts(float(res.get("created_at") or time.time()))
                result = ("sent", kind, peer, local_id)
            except Exception as exc:  # noqa: BLE001
                result = ("error", str(exc), name)
            try:
                self.api_bridge.transfer.emit(token, result, None)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="upload", daemon=True).start()

    # ------------------------------------------------------------------ file download
    def download_file(self, local_id: int) -> None:
        if self.store is None:
            return
        raw = self.store.get_message(local_id)
        if not raw:
            return
        payload = raw["payload"]
        if payload.get("type") != "file" or payload.get("saved_to"):
            return
        token = f"dl:{local_id}"
        self._dl_tokens[token] = local_id
        target_dir = self.cfg.get("download_dir") or os.path.expanduser("~")
        dest = engine.unique_path(target_dir, payload.get("name", "fichier"))

        def progress(done: int, total: int) -> None:
            try:
                self.api_bridge.transfer.emit(token, ("progress", done, total), None)
            except RuntimeError:
                pass

        def work() -> None:
            try:
                engine.download_decrypted(self.net, payload, dest, progress)
                payload["saved_to"] = dest
                self.store.update_payload(local_id, payload)
                out = ("done", local_id, dest)
            except Exception as exc:  # noqa: BLE001
                out = ("error", local_id, str(exc))
            try:
                self.api_bridge.transfer.emit(token, out, None)
            except RuntimeError:
                pass

        threading.Thread(target=work, name="download", daemon=True).start()

    def _on_transfer(self, token: str, data: object, _unused: object) -> None:
        if not isinstance(data, tuple) or not data:
            return
        if token.startswith("up:"):
            if data[0] == "progress":
                _, name, done, total = data
                self.chat.set_upload(name, int(done), int(total))
            elif data[0] == "error":
                _, err, name = data
                self.chat.set_upload(name, 0, 0, error=err)
            elif data[0] == "sent":
                _, kind, peer, _local_id = data
                self.chat.set_upload("", 1, 1)
                if self.current == (kind, peer) and self.store is not None:
                    self.chat.load(self.store.messages(kind, peer))
                self.refresh_sidebar()
            return
        if token.startswith("dl:"):
            local_id = self._dl_tokens.get(token, 0)
            bubble = self.chat.bubbles.get(local_id)
            if data[0] == "progress":
                _, done, total = data
                if bubble and bubble.file_card is not None:
                    bubble.file_card.set_progress(int(done), int(total))
            elif data[0] == "done":
                if self.current and self.store is not None:
                    self.chat.load(self.store.messages(*self.current))
                self.set_status("Fichier déchiffré et enregistré")
            elif data[0] == "error":
                if bubble and bubble.file_card is not None:
                    bubble.file_card.finish(str(data[2]))
                self.set_status(f"Téléchargement impossible : {data[2]}")
            return

    def _open_saved(self, path: str) -> None:
        if os.path.isfile(path):
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))

    # ------------------------------------------------------------------ friends / groups UI
    def open_add_friend(self) -> None:
        dlg = AddFriendDialog(self, self)
        dlg.exec()
        self.refresh_requests()

    def on_friend_added(self, friend: dict) -> None:
        if self.store is not None and isinstance(friend, dict) and friend.get("username"):
            self.store.upsert_friend(friend["username"], friend.get("pub_key", ""), friend.get("last_seen", 0), friend.get("plan", "free"), bool(friend.get("online")))
            self.refresh_sidebar()

    def remove_friend(self, username: str) -> None:
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.question(self, "Retirer le contact", f"Retirer {username} de tes contacts ?") != QMessageBox.StandardButton.Yes:
            return

        def done(res: dict | None, err: str | None) -> None:
            if err:
                self.set_status(err)
                return
            if self.store is not None:
                self.store.remove_friend(username)
                self.close_current_conversation(username, "dm")
                self.refresh_sidebar()

        self.api("friend_remove", done, username=username)

    def open_new_group(self) -> None:
        if self.store is None:
            return
        dlg = NewGroupDialog(self.store.friends(), self)
        if dlg.exec() != QDialog.DialogCode.Accepted or self.priv is None:
            return
        name, members = dlg.result_value()
        gkey = os.urandom(32)
        keys = {}
        try:
            for m in members:
                pub = self._friend_pub(m)
                if not pub:
                    raise ValueError(f"clé publique manquante pour {m}")
                keys[m] = cc.wrap_key_for(self.priv, bytes.fromhex(self.my_pub_hex), bytes.fromhex(pub), gkey)
        except Exception as exc:
            self.set_status(f"Impossible de créer le groupe : {exc}")
            return

        def done(res: dict | None, err: str | None) -> None:
            if err or not res:
                self.set_status(err or "Création du groupe impossible")
                return
            g = res["group"]
            if self.store is not None:
                self.store.upsert_group(g, cc.b64e(gkey))
                self.store.add_message("group", g["id"], self.profile.get("username", ""), "in", time.time(),
                                       engine.system_payload(f"Groupe « {g['name']} » créé. Clé AES-256 générée et emballée pour chaque membre."))
                self.refresh_sidebar()
                self.open_conversation("group", g["id"])

        self.api("group_create", done, name=name, members=members, keys=keys)

    def group_add_member(self, gid: str) -> None:
        if self.store is None or self.priv is None:
            return
        grp = self.store.get_group(gid)
        if not grp:
            return
        current = {m["username"] for m in self._group_members_merged(grp)}
        candidates = [f for f in self.store.friends() if f["username"] not in current]
        dlg = AddMemberDialog(candidates, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        picked = dlg.picked()
        try:
            gkey = cc.b64d(grp["gkey"])
            keys = {}
            for m in picked:
                pub = self._friend_pub(m)
                if not pub:
                    raise ValueError(f"clé publique manquante pour {m}")
                keys[m] = cc.wrap_key_for(self.priv, bytes.fromhex(self.my_pub_hex), bytes.fromhex(pub), gkey)
        except Exception as exc:
            self.set_status(f"Ajout impossible : {exc}")
            return

        def done(res: dict | None, err: str | None) -> None:
            if err or not res:
                self.set_status(err or "Ajout impossible")
                return
            if self.store is not None:
                self.store.upsert_group(res["group"])
                self.refresh_sidebar()
                if self.current == ("group", gid):
                    self.refresh_current_header()
                    self.details.show_group(self.store.get_group(gid), self.profile.get("username", ""))

        self.api("group_add", done, group_id=gid, members=picked, keys=keys)

    def group_rename(self, gid: str) -> None:
        grp = self.store.get_group(gid) if self.store else None
        if not grp:
            return
        name, ok = QInputDialog.getText(self, "Renommer le groupe", "Nouveau nom :", text=grp["name"])
        if not ok or not name.strip():
            return

        def done(res: dict | None, err: str | None) -> None:
            if err or not res:
                self.set_status(err or "Renommage impossible")
                return
            if self.store is not None:
                self.store.upsert_group(res["group"])
                self.refresh_sidebar()
                if self.current == ("group", gid):
                    self.refresh_current_header()
                    self.details.show_group(self.store.get_group(gid), self.profile.get("username", ""))

        self.api("group_rename", done, group_id=gid, name=name.strip())

    def group_leave(self, gid: str) -> None:
        from PySide6.QtWidgets import QMessageBox
        if QMessageBox.question(self, "Quitter le groupe", "Quitter ce groupe ? Tu ne recevras plus ses messages.") != QMessageBox.StandardButton.Yes:
            return

        def done(res: dict | None, err: str | None) -> None:
            if err:
                self.set_status(err)
                return
            if self.store is not None:
                self.store.remove_group(gid)
                self.close_current_conversation(gid, "group")
                self.refresh_sidebar()

        self.api("group_leave", done, group_id=gid)

    # ------------------------------------------------------------------ settings / logout
    def open_settings(self) -> None:
        dlg = SettingsDialog(self, self)
        dlg.logout_requested.connect(self.logout)
        dlg.delete_requested.connect(self.delete_account)
        dlg.exec()
        self.lbl_version.setText(f"{APP_NAME} {APP_VERSION} · relais {self.cfg.get('relay_url', '')}")

    def logout(self) -> None:
        self._intentional = True
        self._reconnect_timer.stop()
        try:
            if self.net.connected:
                self.net.request("logout", timeout=5)
        except Exception:
            pass
        self.net.disconnect()
        if self.store is not None:
            self.store.clear_session()
            self.store.close()
            self.store = None
        self.profile = {}
        self.priv = None
        self.current = None
        self._pending_requests = []
        self._last_read_sent.clear()
        self.cfg["last_username"] = ""
        save_config(self.cfg)
        self.auth.set_busy(False)
        self.auth.show_info("Déconnecté. À bientôt.")
        self.auth.ed_pass.clear()
        self.stack.setCurrentIndex(0)
        self.set_status("Hors ligne")

    def delete_account(self, password: str) -> None:
        username = self.profile.get("username", "")

        def done(res: dict | None, err: str | None) -> None:
            if err:
                self.set_status(err)
                self.auth.show_error(err)
                return
            self.logout()
            try:
                p = os.path.join(config_dir(), f"store-{username}.db")
                for suffix in ("", "-wal", "-shm"):
                    if os.path.exists(p + suffix):
                        os.remove(p + suffix)
            except Exception:
                pass
            self.auth.show_info("Compte supprimé.")

        self.api("delete_account", done, password=password)

    # ------------------------------------------------------------------ close
    def closeEvent(self, event) -> None:
        self._intentional = True
        self._reconnect_timer.stop()
        try:
            if self.store is not None:
                self.store.trim()
        except Exception:
            pass
        try:
            self.net.stop()
        except Exception:
            pass
        try:
            self.local_relay.stop()
        except Exception:
            pass
        if self.tray is not None:
            try:
                self.tray.hide()
            except Exception:
                pass
        super().closeEvent(event)


# ======================================================================
# Entry point
# ======================================================================

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if "--run-relay" in argv:
        from local_relay import run_relay_cli
        return run_relay_cli(argv[argv.index("--run-relay") + 1:])
    _set_app_user_model_id()
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(STYLE)
    if "--self-test" in argv:
        import selftest
        idx = argv.index("--self-test")
        report = argv[idx + 1] if idx + 1 < len(argv) and not argv[idx + 1].startswith("-") else None
        return selftest.run_self_test(app, report)
    _install_excepthook()
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
