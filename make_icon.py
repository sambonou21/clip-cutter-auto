"""Generate app icon + favicons for Clip Cutter Auto.

Outputs into .\assets :
  icon.ico        multi-size application / installer icon
  icon.png        256x256 master
  favicon.ico     16/32/48 browser favicon
  favicon-32.png, favicon-180.png, favicon-512.png
Mark: red tile with light-green clip frame, play glyph and cut line.
"""
from __future__ import annotations

import os
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF,
)
from PySide6.QtWidgets import QApplication

APP_SIZES = (16, 24, 32, 48, 64, 128, 256)
FAV_SIZES = (16, 32, 48)


def render(size: int, simple: bool = False) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    s = size / 256.0

    # Red identity tile.
    tile = QPainterPath()
    tile.addRoundedRect(QRectF(6 * s, 6 * s, 244 * s, 244 * s), 58 * s, 58 * s)
    grad = QLinearGradient(0, 0, 256 * s, 256 * s)
    grad.setColorAt(0.0, QColor("#f2415f"))
    grad.setColorAt(0.55, QColor("#d6284a"))
    grad.setColorAt(1.0, QColor("#a1122d"))
    p.fillPath(tile, grad)
    p.setPen(QPen(QColor(200, 247, 212, 150), max(1.2, 5 * s)))
    p.setBrush(Qt.NoBrush)
    p.drawPath(tile)

    # Light-green clip frame.
    frame = QRectF(60 * s, 42 * s, 136 * s, 118 * s)
    p.setPen(QPen(QColor("#c8f7d4"), max(1.6, 11 * s)))
    p.setBrush(QColor(200, 247, 212, 28))
    p.drawRoundedRect(frame, 20 * s, 20 * s)

    # Play triangle (light green).
    play = QPolygonF([
        QPointF(108 * s, 72 * s), QPointF(108 * s, 130 * s), QPointF(156 * s, 101 * s),
    ])
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#eafbe9"))
    p.drawPolygon(play)

    # Cut line: dashed light-green scissor trail below the clip.
    if not simple or size >= 32:
        pen = QPen(QColor("#c8f7d4"), max(1.6, 13 * s), Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        y = 204 * s
        for x0 in (52, 106, 160):
            p.drawLine(QPointF(x0 * s, y), QPointF((x0 + 36) * s, y))
        # Tiny blade notch at right end.
        p.setPen(QPen(QColor("#eafbe9"), max(1.4, 10 * s), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(204 * s, y), QPointF(216 * s, y - 8 * s))
        p.drawLine(QPointF(204 * s, y), QPointF(216 * s, y + 8 * s))
    p.end()
    return img


def png_bytes(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def write_ico(path: str, sizes: tuple[int, ...], simple: bool = False) -> None:
    blobs = [png_bytes(render(size, simple=simple)) for size in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for size, blob in zip(sizes, blobs):
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
    with open(path, "wb") as handle:
        handle.write(header + entries + b"".join(blobs))


def main() -> int:
    _app = QApplication(sys.argv)
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = os.path.join(here, "assets")
    os.makedirs(out_dir, exist_ok=True)

    write_ico(os.path.join(out_dir, "icon.ico"), APP_SIZES)
    write_ico(os.path.join(out_dir, "favicon.ico"), FAV_SIZES, simple=True)
    with open(os.path.join(out_dir, "icon.png"), "wb") as fh:
        fh.write(png_bytes(render(256)))
    for size in (32, 180, 512):
        with open(os.path.join(out_dir, f"favicon-{size}.png"), "wb") as fh:
            fh.write(png_bytes(render(size)))
    for name in ("icon.ico", "icon.png", "favicon.ico", "favicon-32.png", "favicon-180.png", "favicon-512.png"):
        path = os.path.join(out_dir, name)
        print("wrote", os.path.relpath(path), os.path.getsize(path), "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
