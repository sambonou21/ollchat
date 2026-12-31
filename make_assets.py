"""Generate OllChat icon, favicons and app background into .\\assets.

Outputs:
  icon.ico        multi-size application / installer icon
  icon.png        256x256 master
  favicon.ico     16/32/48 browser favicon
  favicon-32.png, favicon-180.png, favicon-512.png
  bg.png          1920x1080 backdrop (deep navy, cyan / violet glow, dot grid)

Mark: cyan-to-violet rounded tile with a white chat bubble (three dots) and a
small padlock badge; pure geometry, no font dependency.
"""
from __future__ import annotations

import os
import random
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

APP_SIZES = (16, 24, 32, 48, 64, 128, 256)
FAV_SIZES = (16, 32, 48)

CYAN = "#22d3ee"
CYAN_LIGHT = "#8eeeff"
VIOLET = "#7c3aed"
DEEP = "#070b14"

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "assets")


def _app() -> QApplication:
    app = QApplication.instance()
    return app if app is not None else QApplication(sys.argv[:1])


def draw_mark(p: QPainter, size: float) -> None:
    """Paint the mark into a size x size square (coordinates 0..256 scaled)."""
    s = size / 256.0
    p.save()
    p.scale(s, s)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    tile = QRectF(10, 10, 236, 236)
    grad = QLinearGradient(tile.topLeft(), tile.bottomRight())
    grad.setColorAt(0.0, QColor(CYAN))
    grad.setColorAt(0.55, QColor("#3b82f6"))
    grad.setColorAt(1.0, QColor(VIOLET))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(tile, 58, 58)

    glow = QRadialGradient(QPointF(78, 60), 150)
    glow.setColorAt(0.0, QColor(255, 255, 255, 70))
    glow.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setBrush(glow)
    p.drawRoundedRect(tile, 58, 58)

    # Chat bubble (white) with tail bottom-left
    bubble = QPainterPath()
    body = QRectF(48, 58, 160, 112)
    bubble.addRoundedRect(body, 34, 34)
    tail = QPainterPath()
    tail.moveTo(86, 158)
    tail.lineTo(70, 204)
    tail.lineTo(128, 164)
    tail.closeSubpath()
    bubble = bubble.united(tail)
    p.setBrush(QColor("#ffffff"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawPath(bubble)

    # Three dots
    if size >= 24:
        p.setBrush(QColor("#1d4ed8"))
        for cx in (90, 128, 166):
            p.drawEllipse(QPointF(cx, 114), 11, 11)
    else:
        p.setBrush(QColor("#1d4ed8"))
        p.drawEllipse(QPointF(90, 114), 12, 12)
        p.drawEllipse(QPointF(166, 114), 12, 12)

    # Padlock badge (bottom-right)
    badge = QRectF(150, 146, 78, 78)
    p.setBrush(QColor(DEEP))
    p.setPen(QPen(QColor(CYAN_LIGHT), 5))
    p.drawEllipse(badge)
    p.setBrush(QColor(CYAN_LIGHT))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(170, 180, 38, 30), 7, 7)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(CYAN_LIGHT), 6))
    p.drawRoundedRect(QRectF(177, 166, 24, 26), 11, 11)
    p.setBrush(QColor(DEEP))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(189, 194), 5, 5)
    p.restore()


def render_icon(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    draw_mark(p, float(size))
    p.end()
    return img


def write_ico(path: str, images: list[QImage]) -> None:
    """Write an ICO containing PNG-compressed entries (Vista+ format)."""
    entries = []
    blobs = []
    for img in images:
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        blobs.append(bytes(buf.data()))
        buf.close()
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for img, blob in zip(images, blobs):
        w = 0 if img.width() >= 256 else img.width()
        h = 0 if img.height() >= 256 else img.height()
        entries.append(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(blob), offset))
        offset += len(blob)
    with open(path, "wb") as fh:
        fh.write(header + b"".join(entries) + b"".join(blobs))


def make_background(w: int = 1920, h: int = 1080) -> QImage:
    img = QImage(w, h, QImage.Format.Format_RGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    base = QLinearGradient(0, 0, w, h)
    base.setColorAt(0.0, QColor("#050912"))
    base.setColorAt(0.5, QColor("#08101f"))
    base.setColorAt(1.0, QColor("#0a0a1c"))
    p.fillRect(0, 0, w, h, base)

    g1 = QRadialGradient(QPointF(w * 0.86, h * 0.08), w * 0.55)
    g1.setColorAt(0.0, QColor(34, 211, 238, 72))
    g1.setColorAt(0.5, QColor(34, 211, 238, 20))
    g1.setColorAt(1.0, QColor(34, 211, 238, 0))
    p.fillRect(0, 0, w, h, g1)

    g2 = QRadialGradient(QPointF(w * 0.08, h * 0.96), w * 0.52)
    g2.setColorAt(0.0, QColor(124, 58, 237, 92))
    g2.setColorAt(0.55, QColor(124, 58, 237, 24))
    g2.setColorAt(1.0, QColor(124, 58, 237, 0))
    p.fillRect(0, 0, w, h, g2)

    rng = random.Random(20261231)
    p.setPen(Qt.PenStyle.NoPen)
    for gx in range(0, w, 44):
        for gy in range(0, h, 44):
            a = 12 + rng.randint(0, 22)
            p.setBrush(QColor(140, 220, 255, a))
            p.drawEllipse(QPointF(gx + 22, gy + 22), 1.2, 1.2)

    # thin diagonal constellation lines
    p.setPen(QPen(QColor(34, 211, 238, 22), 1))
    for i in range(7):
        x0 = -200 + i * 330
        p.drawLine(int(x0), h, int(x0 + 900), 0)
    p.end()
    return img


def main() -> int:
    _app()
    os.makedirs(ASSETS, exist_ok=True)
    master = render_icon(256)
    master.save(os.path.join(ASSETS, "icon.png"), "PNG")
    write_ico(os.path.join(ASSETS, "icon.ico"), [render_icon(s) for s in APP_SIZES])
    write_ico(os.path.join(ASSETS, "favicon.ico"), [render_icon(s) for s in FAV_SIZES])
    for s in (32, 180, 512):
        render_icon(s).save(os.path.join(ASSETS, f"favicon-{s}.png"), "PNG")
    make_background().save(os.path.join(ASSETS, "bg.png"), "PNG")
    print("assets:", ", ".join(sorted(os.listdir(ASSETS))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
