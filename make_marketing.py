"""Generate OllChat kit screenshots and banners into .\\marketing\\.

Real Windows Qt platform (fonts, table metrics match the shipped app), hermetic
APPDATA profile, no network: every window is fed from a local demo store.
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "marketing")
VERSION = "v1.0.0"

PROFILE = os.path.join(tempfile.gettempdir(), "ollchat-marketing-profile")
shutil.rmtree(PROFILE, ignore_errors=True)
os.makedirs(PROFILE, exist_ok=True)
os.environ["APPDATA"] = PROFILE
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QEventLoop, QPointF, QRectF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QImage, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import QApplication  # noqa: E402

import crypto_core as cc  # noqa: E402
import engine  # noqa: E402
import main  # noqa: E402
import theme  # noqa: E402
from store import Store  # noqa: E402

os.makedirs(OUT, exist_ok=True)
app = QApplication.instance() or QApplication(sys.argv[:1])
app.setStyleSheet(theme.STYLE)

ME = "sambonou21"
CODE = "SWBS-7K3Q-9XLM"
RELAY = "wss://relay.ollchat.fr"

_ids: dict[str, tuple[bytes, bytes]] = {}
_me = cc.new_identity()
_stores: list[Store] = []
_counter = 0


def pump(ms: int = 220) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def load_fonts() -> None:
    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for name in ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "segoeuisl.ttf", "consola.ttf", "consolab.ttf"):
        path = os.path.join(fonts_dir, name)
        if os.path.isfile(path):
            QFontDatabase.addApplicationFont(path)


def ident(name: str) -> tuple[bytes, bytes]:
    if name not in _ids:
        _ids[name] = cc.new_identity()
    return _ids[name]


def ago(minutes: float) -> float:
    return time.time() - minutes * 60.0


# ---------------------------------------------------------------------------
# Demo dataset
# ---------------------------------------------------------------------------

def populate(store: Store, me_plan: str = "pro") -> None:
    store.save_priv(_me[0])
    store.save_token("demo-token")
    store.save_profile({
        "username": ME,
        "pub_key": _me[1].hex(),
        "friend_code": CODE,
        "plan": me_plan,
        "plan_label": "Pro à vie" if me_plan == "pro" else "Gratuit",
    })
    friends = [
        ("lina", 2, "pro", True),
        ("marc", 9, "free", True),
        ("yuki", 47, "pro", False),
        ("nadia", 188, "free", False),
    ]
    for name, seen_min, plan, online in friends:
        store.upsert_friend(name, ident(name)[1].hex(), ago(seen_min), plan, online)

    l1, l2, l3, n1 = ident("lina"), ident("marc"), ident("yuki"), ident("nadia")
    g1_members = [
        {"username": ME, "pub_key": _me[1].hex()},
        {"username": "lina", "pub_key": l1[1].hex()},
        {"username": "marc", "pub_key": l2[1].hex()},
        {"username": "yuki", "pub_key": l3[1].hex()},
    ]
    g1 = {"id": "grp-atelier", "name": "Atelier SWBS", "owner": ME, "members": g1_members, "created_at": ago(4400)}
    g2_members = [
        {"username": "marc", "pub_key": l2[1].hex()},
        {"username": ME, "pub_key": _me[1].hex()},
        {"username": "nadia", "pub_key": n1[1].hex()},
    ]
    g2 = {"id": "grp-produit", "name": "Équipe produit", "owner": "marc", "members": g2_members, "created_at": ago(2100)}
    store.upsert_group(g1, cc.b64e(os.urandom(32)))
    store.upsert_group(g2, cc.b64e(os.urandom(32)))

    # ---------------- DM lina ----------------
    def dm(peer: str, sender: str, direction: str, minutes: float, payload: dict, seq: int | None = None, read: int = 1):
        store.add_message("dm", peer, sender, direction, ago(minutes), payload, server_seq=seq, read=read)

    dm("lina", "lina", "in", 74, engine.text_payload("Salut ! Tu as pu tester le nouveau relais ?"), 101, 1)
    dm("lina", ME, "out", 71, engine.text_payload("Oui, la connexion passe nickel en wss. Latence ~40 ms."), 102, 1)
    dm("lina", "lina", "in", 69, engine.text_payload("Parfait. Et le chiffrement des groupes, la clé est bien emballée pour chaque membre ?"), 103, 1)
    dm("lina", ME, "out", 66, engine.text_payload("Oui : clé AES-256 générée à la création, puis wrap X25519 par membre. Le relais ne voit qu'une enveloppe."), 104, 1)
    dm("lina", "lina", "in", 63, engine.text_payload("Donc même l'admin du relais ne peut pas lire les messages ?"), 105, 1)
    dm("lina", ME, "out", 61, engine.text_payload("Exact. Le relais voit : qui parle à qui, quand, la taille. Jamais le contenu."), 106, 1)
    dm("lina", "lina", "in", 48, engine.text_payload("Je t'envoie le plan d'architecture, tu me diras ce que tu en penses."), 107, 1)
    file_payload = {
        "type": "file", "file_id": "f-demo-001", "name": "plan-reseau-v3.pdf", "size": 2_412_544,
        "cipher_size": 2_412_592, "sha256": hashlib.sha256(b"demo").hexdigest(),
        "key": cc.b64e(os.urandom(32)), "chunks": 10, "chunk_size": 256 * 1024, "sent_at": ago(47),
        "saved_to": os.path.join(PROFILE, "Downloads", "OllChat", "plan-reseau-v3.pdf"),
    }
    dm("lina", "lina", "in", 47, file_payload, 108, 1)
    dm("lina", ME, "out", 44, engine.text_payload("Reçu et déchiffré, le SHA-256 colle. Je regarde ça ce soir."), 109, 1)
    dm("lina", "lina", "in", 12, engine.text_payload("Tiens, un aperçu du tableau de bord ! Tu vois ce que je veux dire ?"), 110, 0)

    # ---------------- DM marc ----------------
    dm("marc", "marc", "in", 180, engine.text_payload("On tire la release 1.0.0 cette semaine ?"), 201, 1)
    dm("marc", ME, "out", 177, engine.text_payload("Oui, le setup et le portable sont prêts. Reste le tag v1.0.0."), 202, 1)
    dm("marc", "marc", "in", 175, engine.text_payload("Top. Je m'occupe de la page du site."), 203, 1)

    # ---------------- DM yuki ----------------
    dm("yuki", "yuki", "in", 300, engine.text_payload("Le code ami fonctionne sans annuaire public, c'est bien ça ?"), 301, 1)
    dm("yuki", ME, "out", 298, engine.text_payload("Oui, format SWBS-XXXX-XXXX. On se trouve uniquement avec le code."), 302, 1)
    dm("yuki", "yuki", "in", 290, engine.text_payload("Propre."), 303, 1)

    # ---------------- DM nadia ----------------
    dm("nadia", "nadia", "in", 820, engine.text_payload("Merci pour le coup de main sur l'install !"), 401, 1)
    dm("nadia", ME, "out", 815, engine.text_payload("Avec plaisir. Le relais tourne sur le VPS, tu peux te connecter."), 402, 1)

    # ---------------- Group Atelier SWBS ----------------
    def grp(gid: str, sender: str, direction: str, minutes: float, payload: dict, seq: int | None = None, read: int = 1):
        store.add_message("group", gid, sender, direction, ago(minutes), payload, server_seq=seq, read=read)

    grp("grp-atelier", ME, "in", 4200, engine.system_payload("Groupe « Atelier SWBS » créé. Clé AES-256 générée et emballée pour chaque membre."))
    grp("grp-atelier", ME, "out", 240, engine.text_payload("Salut l'équipe, le relais est en ligne sur relay.ollchat.fr. Qui teste ce soir ?"), 501, 1)
    grp("grp-atelier", "lina", "in", 236, engine.text_payload("Moi ! J'ai créé mon compte, code ami SWBS-4HRT-8M2P."), 502, 1)
    grp("grp-atelier", "marc", "in", 231, engine.text_payload("Présent. J'ai envoyé une demande à Lina, on teste les MP chiffrés."), 503, 1)
    grp("grp-atelier", "yuki", "in", 226, engine.text_payload("Vous avez vu ? Les messages de groupe sont déchiffrés avec la clé du groupe, chaque membre l'a déballée avec sa propre paire."), 504, 1)
    grp("grp-atelier", ME, "out", 221, engine.text_payload("C'est ça. Le relais stocke la clé emballée telle quelle, il ne peut pas l'ouvrir."), 505, 1)
    grp("grp-atelier", "lina", "in", 34, engine.text_payload("Je vous partage la maquette de la page d'accueil pour le lancement."), 506, 1)
    grp("grp-atelier", "lina", "in", 33, {
        "type": "file", "file_id": "f-demo-002", "name": "maquette-accueil-ollchat.png", "size": 864_312,
        "cipher_size": 864_360, "sha256": hashlib.sha256(b"demo2").hexdigest(),
        "key": cc.b64e(os.urandom(32)), "chunks": 4, "chunk_size": 256 * 1024, "sent_at": ago(33),
    }, 507, 0)
    grp("grp-atelier", "marc", "in", 18, engine.text_payload("Super propre. On garde la palette cyan / violet ?"), 508, 0)

    # ---------------- Group Équipe produit ----------------
    grp("grp-produit", "marc", "in", 1200, engine.system_payload("Tu as été ajouté au groupe « Équipe produit »."))
    grp("grp-produit", "marc", "out", 700, engine.text_payload("Prochaine étape : la page tarif (Gratuit vs Pro à vie 12,99 €)."), 601, 1)
    grp("grp-produit", "nadia", "in", 690, engine.text_payload("Je prépare la bannière et les 10 captures."), 602, 1)
    grp("grp-produit", "nadia", "in", 60, engine.text_payload("Les captures sont prêtes, je les mets dans le kit."), 603, 0)


def new_window(plan: str = "pro") -> main.MainWindow:
    global _counter
    _counter += 1
    win = main.MainWindow()
    win.cfg["last_username"] = ""
    win.cfg["relay_url"] = RELAY
    win.api = lambda *a, **k: None  # demo data only: never touch the relay
    store = Store(os.path.join(PROFILE, f"demo-{_counter}.db"))
    _stores.append(store)
    populate(store, plan)
    win.store = store
    win.priv = _me[0]
    win.profile = store.profile()
    win.my_pub_hex = _me[1].hex()
    win.resize(1326, 665)
    win._apply_profile_ui()
    win.stack.setCurrentIndex(1)
    win.set_status(f"Connecté · relais {RELAY}")
    win.lbl_version.setText(f"{theme.APP_NAME} 1.0.0 · relais {RELAY}")
    win.refresh_sidebar()
    win.show()
    pump(220)
    return win


def save_win(win: main.MainWindow, name: str) -> str:
    win.repaint()
    pump(160)
    path = os.path.join(OUT, name)
    if not win.grab().save(path, "PNG"):
        raise RuntimeError("cannot write " + path)
    print("saved", name)
    return path


# ---------------------------------------------------------------------------
# Screenshots 01..10
# ---------------------------------------------------------------------------

def shot_01() -> None:
    win = new_window("free")
    win.stack.setCurrentIndex(0)
    win.set_status("Hors ligne")
    auth = win.auth
    auth.set_url("wss://relay.ollchat.fr")
    auth._set_mode("register")
    auth.ed_user.setText("sambonou21")
    auth.ed_pass.setText("motdepasse-solide")
    auth.ed_pass2.setText("motdepasse-solide")
    auth.show_info("Génération de ta clé X25519…")
    save_win(win, "01-inscription.png")
    win.close()


def shot_02() -> None:
    win = new_window("free")
    win.stack.setCurrentIndex(0)
    win.set_status("Hors ligne")
    auth = win.auth
    auth.set_url("wss://relay.ollchat.fr")
    auth._set_mode("login")
    auth.ed_user.setText("sambonou21")
    auth.ed_pass.setText("motdepasse-solide")
    auth.show_info("Connexion au relais…")
    save_win(win, "02-connexion.png")
    win.close()


def shot_03() -> None:
    win = new_window("pro")
    win.open_conversation("dm", "lina")
    win.chat.show_typing("Ton contact")
    save_win(win, "03-conversation-dm.png")
    win.close()


def shot_04() -> None:
    win = new_window("pro")
    win.open_conversation("dm", "lina")
    win.chat.set_upload("captures-lancement.zip", 3, 8)
    win.set_status("Envoi chiffré — 3/8 morceaux · AES-256-GCM · 256 Ko par morceau")
    save_win(win, "04-fichier-chiffre.png")
    win.close()


def shot_05() -> None:
    win = new_window("pro")
    win.open_conversation("group", "grp-atelier")
    save_win(win, "05-groupe.png")
    win.close()


def shot_06() -> None:
    win = new_window("pro")
    win.open_conversation("dm", "yuki")
    win.details.show_dm(win.store.get_friend("yuki"))
    save_win(win, "06-details-contact.png")
    win.close()


def _composite_dialog(win: main.MainWindow, dlg, name: str) -> None:
    dlg.show()
    pump(180)
    dpix = dlg.grab()
    dlg.close()
    wpix = win.grab()
    img = QImage(wpix.size(), QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.drawPixmap(0, 0, wpix)
    p.fillRect(img.rect(), QColor(3, 6, 14, 150))
    dw, dh = dpix.width(), dpix.height()
    dx, dy = (img.width() - dw) // 2, (img.height() - dh) // 2
    for i in range(18, 0, -2):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, int(70 * (1 - i / 18) ** 2)))
        p.drawRoundedRect(QRectF(dx - i * 0.5, dy - i * 0.4 + i, dw + i, dh + i), 16 + i * 0.4, 16 + i * 0.4)
    p.drawPixmap(dx, dy, dpix)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(34, 211, 238, 140), 1.5))
    p.drawRoundedRect(QRectF(dx, dy, dw, dh), 6, 6)
    p.end()
    path = os.path.join(OUT, name)
    img.save(path, "PNG")
    print("saved", name)


def shot_07() -> None:
    win = new_window("pro")
    win.open_conversation("dm", "lina")
    dlg = main.AddFriendDialog(win, win)
    dlg._on_requests({"requests": [
        {"id": 1, "from": "nadia", "created_at": ago(4)},
        {"id": 2, "from": "marc", "created_at": ago(52)},
    ]}, None)
    dlg.ed_code.setText("SWBS-4HRT-8M2P")
    dlg._on_lookup({"user": {"username": "lina", "pub_key": ident("lina")[1].hex()}}, None)
    _composite_dialog(win, dlg, "07-ajouter-un-ami.png")
    win.close()


def shot_08() -> None:
    win = new_window("pro")
    win.open_conversation("group", "grp-atelier")
    dlg = main.NewGroupDialog(win.store.friends(), win)
    dlg.ed_name.setText("Lancement OllChat")
    for i in range(dlg.list.count()):
        it = dlg.list.item(i)
        if it.data(Qt.ItemDataRole.UserRole) in ("lina", "marc"):
            it.setCheckState(Qt.CheckState.Checked)
    _composite_dialog(win, dlg, "08-nouveau-groupe.png")
    win.close()


def shot_09() -> None:
    win = new_window("pro")
    win.open_conversation("group", "grp-atelier")
    dlg = main.SettingsDialog(win, win)
    dlg.chk_auto.setChecked(True)
    _composite_dialog(win, dlg, "09-reglages.png")
    win.close()


def shot_10() -> None:
    win = new_window("pro")
    win.open_conversation("group", "grp-produit")
    win.set_status("Connecté · relais wss://relay.ollchat.fr · 2 membres en ligne")
    save_win(win, "10-vue-generale.png")
    win.close()


# ---------------------------------------------------------------------------
# Banners
# ---------------------------------------------------------------------------

def rounded(p: QPainter, rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


def draw_dark_backdrop(p: QPainter, w: int, h: int) -> None:
    base = QLinearGradient(0, 0, w, h)
    base.setColorAt(0.0, QColor("#050912"))
    base.setColorAt(0.50, QColor("#08101f"))
    base.setColorAt(1.0, QColor("#0b0a1d"))
    p.fillRect(0, 0, w, h, base)
    for cx, cy, radius, color in (
        (0.92 * w, 0.02 * h, 0.52 * w, QColor(34, 211, 238, 82)),
        (0.04 * w, 0.98 * h, 0.50 * w, QColor(124, 58, 237, 104)),
        (0.72 * w, 0.86 * h, 0.36 * w, QColor(59, 130, 246, 46)),
        (0.20 * w, 0.06 * h, 0.34 * w, QColor(34, 211, 238, 30)),
    ):
        glow = QRadialGradient(QPointF(cx, cy), radius)
        glow.setColorAt(0.0, color)
        glow.setColorAt(0.55, QColor(color.red(), color.green(), color.blue(), int(color.alpha() * 0.28)))
        glow.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
        p.fillRect(0, 0, w, h, glow)
    p.setPen(Qt.PenStyle.NoPen)
    for gy in range(24, h, 44):
        for gx in range(24, w, 44):
            p.setBrush(QColor(150, 225, 255, 13))
            p.drawEllipse(QPointF(gx, gy), 1.2, 1.2)


def draw_icon(p: QPainter, x: float, y: float, size: float, glow: bool = True) -> None:
    icon = QPixmap(os.path.join(ROOT, "assets", "icon.png"))
    rect = QRectF(x, y, size, size)
    if glow:
        g = QRadialGradient(QPointF(x + size / 2, y + size / 2), size * 1.15)
        g.setColorAt(0.0, QColor(34, 211, 238, 90))
        g.setColorAt(1.0, QColor(34, 211, 238, 0))
        p.fillRect(QRectF(x - size, y - size, size * 3, size * 3), g)
    p.save()
    p.setClipPath(rounded(p, rect, size * 0.24))
    p.drawPixmap(rect.toRect(), icon.scaled(rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
    p.restore()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(126, 232, 247, 140), 1.6))
    p.drawPath(rounded(p, rect, size * 0.24))


def draw_pill(p: QPainter, x: float, y: float, text: str, font: QFont,
              fg: str = "#c8f6ff", bg: QColor | None = None, border: QColor | None = None) -> float:
    metrics = QFontMetrics(font)
    width = metrics.horizontalAdvance(text) + 34
    rect = QRectF(x, y, width, 34)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg or QColor(34, 211, 238, 26))
    p.drawPath(rounded(p, rect, 17))
    if border is not None:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(border, 1.2))
        p.drawPath(rounded(p, rect, 17))
    p.setPen(QColor(fg))
    p.setFont(font)
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
    return width


def draw_shot_card(p: QPainter, shot: QPixmap, x: float, y: float, width: float, radius: float = 16) -> float:
    height = width * shot.height() / max(1, shot.width())
    card = QRectF(x, y, width, height)
    glow = QRadialGradient(QPointF(card.center()), width * 0.72)
    glow.setColorAt(0.0, QColor(34, 211, 238, 66))
    glow.setColorAt(0.6, QColor(124, 58, 237, 40))
    glow.setColorAt(1.0, QColor(34, 211, 238, 0))
    p.fillRect(QRectF(x - width, y - height, width * 3, height * 3), glow)
    for i in range(22, 0, -2):
        alpha = int(90 * (1 - i / 22) ** 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(2, 5, 12, alpha))
        p.drawPath(rounded(p, card.adjusted(-i * 0.35, -i * 0.2 + i * 0.9, i * 0.35, i * 1.25 + i * 0.3),
                           radius + i * 0.35))
    p.save()
    p.setClipPath(rounded(p, card, radius))
    scaled = shot.scaled(int(card.width()), int(card.height()), Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    p.drawPixmap(int(card.left()), int(card.top()), scaled)
    p.restore()
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(126, 232, 247, 165), 2))
    p.drawPath(rounded(p, card, radius))
    return height


def fit_font(family: str, pixel: int, weight: QFont.Weight, text: str, max_width: float) -> QFont:
    size = pixel
    font = QFont(family)
    font.setPixelSize(size)
    font.setWeight(weight)
    while size > 12 and QFontMetrics(font).horizontalAdvance(text) > max_width:
        size -= 1
        font.setPixelSize(size)
    return font


def draw_banner_1600() -> str:
    W, H = 1600, 900
    shot = QPixmap(os.path.join(OUT, "03-conversation-dm.png"))
    image = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(image)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                     | QPainter.RenderHint.TextAntialiasing, True)
    draw_dark_backdrop(p, W, H)

    card_w = 860.0
    card_h = card_w * shot.height() / max(1, shot.width())
    card_x = W - card_w - 46.0
    card_y = (H - card_h) / 2 + 26.0
    chip_font = QFont("Segoe UI")
    chip_font.setPixelSize(12)
    chip_font.setWeight(QFont.Weight.Bold)
    chip_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.4)
    cx = card_x
    for label in ("AES-256-GCM", "Groupes chiffrés", "Fichiers", "Relais SWBS"):
        cw = draw_pill(p, cx, card_y - 44, label, chip_font, "#c8f6ff",
                       QColor(34, 211, 238, 24), QColor(126, 232, 247, 95))
        cx += cw + 8
    draw_shot_card(p, shot, card_x, card_y, card_w, 16)

    left = 80.0
    max_w = card_x - left - 32.0
    draw_icon(p, left, 62, 92)

    pill_font = QFont("Segoe UI")
    pill_font.setPixelSize(12)
    pill_font.setWeight(QFont.Weight.Bold)
    pill_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
    draw_pill(p, left, 178, "WINDOWS 10 / 11  ·  CHIFFRÉ DE BOUT EN BOUT  ·  RELAIS AUTO-HÉBERGÉ", pill_font,
              "#c8f6ff", QColor(34, 211, 238, 26), QColor(126, 232, 247, 100))

    title1 = fit_font("Segoe UI", 72, QFont.Weight.Black, "OllChat", max_w)
    grad = QLinearGradient(left, 0, left + 360, 0)
    grad.setColorAt(0.0, QColor("#7ee8f7"))
    grad.setColorAt(0.55, QColor("#22d3ee"))
    grad.setColorAt(1.0, QColor("#a78bfa"))
    p.setPen(QPen(QBrush(grad), 1))
    p.setFont(title1)
    p.drawText(QRectF(left - 4, 226, max_w, 86), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "OllChat")

    p.setPen(QColor("#c8f6ff"))
    sub_font = QFont("Segoe UI")
    sub_font.setPixelSize(21)
    sub_font.setWeight(QFont.Weight.DemiBold)
    p.setFont(sub_font)
    p.drawText(QRectF(left, 322, max_w, 32), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
               "Messagerie chiffrée entre utilisateurs")

    p.setPen(QColor("#b9c9de"))
    desc_font = QFont("Segoe UI")
    desc_font.setPixelSize(15)
    p.setFont(desc_font)
    p.drawText(QRectF(left, 366, max_w, 54), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
               "Texte, groupes et fichiers. Tes messages sont scellés en AES-256-GCM\n"
               "avant de quitter ton PC : le relais route les enveloppes sans jamais les lire.")

    features = [
        "Connexion par code ami SWBS — aucun annuaire public",
        "Groupes chiffrés : clé AES-256 emballée par membre (X25519)",
        "Fichiers découpés en morceaux de 256 Ko, chiffrés un par un",
        "Clé privée protégée par DPAPI, historique local chiffré côté serveur",
        "Gratuit · Pro à vie 12,99 € (2 Go par fichier, 10 Go de stockage)",
    ]
    y = 444.0
    for feat in features:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#22d3ee"))
        p.drawEllipse(QPointF(left + 6, y + 14), 4.5, 4.5)
        p.setPen(QColor("#f2f8ff"))
        p.setFont(fit_font("Segoe UI", 15, QFont.Weight.DemiBold, feat, max_w - 26))
        p.drawText(QRectF(left + 24, y, max_w - 26, 28), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, feat)
        y += 36.0

    p.setPen(QColor("#8ea3bd"))
    foot_font = QFont("Consolas")
    foot_font.setPixelSize(14)
    foot_font.setWeight(QFont.Weight.Bold)
    p.setFont(foot_font)
    p.drawText(QRectF(left, H - 92, max_w + 300, 26), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
               f"OLLTATERFX  ·  OLLCHAT  ·  {VERSION}")
    p.setPen(QColor("#71839b"))
    p.setFont(desc_font)
    p.drawText(QRectF(left, H - 62, max_w + 300, 24), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
               "Créé par Sam Web Business Services (SWBS)  ·  Mode B hybride : client + relais")

    acc = QLinearGradient(0, 0, W, 0)
    acc.setColorAt(0.0, QColor("#7ee8f7"))
    acc.setColorAt(0.5, QColor("#22d3ee"))
    acc.setColorAt(1.0, QColor("#7c3aed"))
    p.fillRect(0, H - 8, W, 8, acc)
    p.end()

    out = os.path.join(OUT, "banniere-1600x900.png")
    image.save(out, "PNG")

    social = image.scaled(1200, 675, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    social.copy(0, (675 - 630) // 2, 1200, 630).save(os.path.join(OUT, "banniere-1200x630.png"), "PNG")

    S = 1080
    sq = QImage(S, S, QImage.Format.Format_ARGB32_Premultiplied)
    sp = QPainter(sq)
    sp.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                      | QPainter.RenderHint.TextAntialiasing, True)
    draw_dark_backdrop(sp, S, S)

    draw_icon(sp, 60, 54, 86)
    name_font = fit_font("Segoe UI", 50, QFont.Weight.Black, "OllChat", 860)
    sp.setFont(name_font)
    sp.setPen(QColor("#ffffff"))
    sp.drawText(QRectF(166, 50, 860, 60), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "OllChat")
    sp.setPen(QColor("#c8f6ff"))
    sp.setFont(fit_font("Segoe UI", 17, QFont.Weight.DemiBold,
                        "Messagerie chiffrée entre utilisateurs  ·  Windows 10 / 11  ·  Relais SWBS", 950))
    sp.drawText(QRectF(62, 152, 960, 30), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "Messagerie chiffrée entre utilisateurs  ·  Windows 10 / 11  ·  Relais SWBS")

    draw_shot_card(sp, shot, 64, 218, 952, 18)

    tiles = [
        ("AES-256", "chiffrement de bout en bout, enveloppes opaques pour le relais"),
        ("Code ami", "ajout par SWBS-XXXX-XXXX, aucun annuaire public"),
        ("12,99 €", "Pro à vie : 2 Go par fichier, 10 Go, 999 groupes"),
    ]
    tile_w = 304.0
    gap = 20.0
    tx = 64.0
    for big, small in tiles:
        rect = QRectF(tx, 742, tile_w, 128)
        sp.setPen(Qt.PenStyle.NoPen)
        sp.setBrush(QColor(10, 18, 34, 180))
        sp.drawPath(rounded(sp, rect, 16))
        sp.setBrush(Qt.BrushStyle.NoBrush)
        sp.setPen(QPen(QColor(126, 232, 247, 80), 1.3))
        sp.drawPath(rounded(sp, rect, 16))
        sp.setPen(QColor("#ffffff"))
        sp.setFont(fit_font("Segoe UI", 34, QFont.Weight.Black, big, tile_w - 36))
        sp.drawText(QRectF(tx + 18, 756, tile_w - 36, 44), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, big)
        sp.setPen(QColor("#a9bcd4"))
        small_font = QFont("Segoe UI")
        small_font.setPixelSize(12)
        sp.setFont(small_font)
        sp.drawText(QRectF(tx + 18, 806, tile_w - 36, 50),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, small)
        tx += tile_w + gap

    sp.setPen(QColor("#8ea3bd"))
    sp.setFont(foot_font)
    sp.drawText(QRectF(64, 958, 952, 26), Qt.AlignmentFlag.AlignCenter,
                f"OLLTATERFX  ·  OLLCHAT  ·  {VERSION}  ·  SWBS")
    sp.setPen(QColor("#71839b"))
    sp.setFont(desc_font)
    sp.drawText(QRectF(64, 988, 952, 24), Qt.AlignmentFlag.AlignCenter,
                "Créé par Sam Web Business Services (SWBS)")
    acc2 = QLinearGradient(0, 0, S, 0)
    acc2.setColorAt(0.0, QColor("#7ee8f7"))
    acc2.setColorAt(0.5, QColor("#22d3ee"))
    acc2.setColorAt(1.0, QColor("#7c3aed"))
    sp.fillRect(0, S - 8, S, 8, acc2)
    sp.end()
    sq.save(os.path.join(OUT, "banniere-1080x1080.png"), "PNG")
    return out


def main_run() -> int:
    load_fonts()
    for shot in (shot_01, shot_02, shot_03, shot_04, shot_05, shot_06, shot_07, shot_08, shot_09, shot_10):
        shot()
    print("saved", os.path.relpath(draw_banner_1600()))
    print("saved banniere-1200x630.png")
    print("saved banniere-1080x1080.png")
    for s in _stores:
        s.close()
    shutil.rmtree(PROFILE, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main_run())
