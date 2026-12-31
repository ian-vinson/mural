# mural/gui/placed.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Draws a wallpaper's picture where it is on its monitor."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, QSizeF, Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPixmap

from mural.gui import look
from mural.utils import colours
from mural.utils.placement import place
from mural.utils.properties import read_project

CREATORS = "Creator's preview"


def read(path: str | Path | None) -> QImage:
    if not path:
        return QImage()
    # The extension often doesn't match the format, so look at the content.
    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    return reader.read()


def recoloured(image: QImage, display: Mapping[str, Any]) -> QImage:
    """*image* with the brightness, contrast, saturation and hue of *display*."""
    from PIL import Image

    plain = image.convertToFormat(QImage.Format.Format_RGB888)
    size = plain.width(), plain.height()
    before = Image.frombuffer("RGB", size, bytes(plain.constBits()), "raw", "RGB", plain.bytesPerLine(), 1)
    after = colours.changed(before, dict(display))
    return QImage(after.tobytes(), *size, 3 * size[0], QImage.Format.Format_RGB888).copy()


class Shown:
    """The picture of a wallpaper, or what its creator made for the Workshop.

    Attributes:
        is_real: Whether all of the wallpaper is on it, in its own shape. A creator's preview is
            often square and shows only a part, so it can't be placed exactly.
    """

    def __init__(self) -> None:
        self._image, self.is_real = QImage(), False
        self._fitted = QImage()
        self._ready = QPixmap()
        self._colours: tuple[Any, ...] = ()

    def set(self, image: QImage, is_real: bool) -> None:
        self._image, self.is_real = image, is_real
        self._fitted, self._ready = QImage(), QPixmap()

    def is_null(self) -> bool:
        return self._image.isNull()

    def _pixmap(self, size: QSize, display: Mapping[str, Any]) -> QPixmap:
        # Made smaller only once, and better than the painter does it. It makes it larger well enough.
        size = size.boundedTo(self._image.size())
        now = tuple(display.get(key) for key in colours.KEYS) if self.is_real else ()
        if self._fitted.size() != size:
            self._fitted = self._image.scaled(
                size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._ready = QPixmap()
        if self._ready.isNull() or now != self._colours:
            usual = all(value in (None, standard) for value, standard in zip(now, (100, 100, 100, 0), strict=False))
            self._ready = QPixmap.fromImage(self._fitted if usual else recoloured(self._fitted, display))
            self._colours = now
        return self._ready

    def draw(self, painter: QPainter, target: QRectF, display: Mapping[str, Any]) -> None:
        """Draw it over *target*. What isn't the real picture is drawn whole in the middle of it."""
        if self._image.isNull() or target.isEmpty():
            return
        if not self.is_real:
            size = QSizeF(self._image.size()).scaled(target.size(), Qt.AspectRatioMode.KeepAspectRatio)
            middle = target.center()
            target = QRectF(QPointF(), size)
            target.moveCenter(middle)
            display = {}
        ratio = painter.device().devicePixelRatioF()
        pixmap = self._pixmap(
            QSize(max(1, round(target.width() * ratio)), max(1, round(target.height() * ratio))), display)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(target.center())
        painter.scale(-1 if display.get("flip-x") else 1, -1 if display.get("flip-y") else 1)
        painter.translate(-target.center())
        painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
        painter.restore()


def fills_the_screen(path: str) -> bool:
    """Whether the engine fills the screen with the wallpaper at *path* unless told otherwise. It does so with scenes."""
    return str(read_project(Path(path)).get("type") or "").lower() == "scene"


def as_shown(display: Mapping[str, Any], fills: bool) -> dict[str, Any]:
    """*display* with what "Automatic" stands for, see :func:`fills_the_screen`."""
    automatic = display.get("scaling", "default") == "default"
    return {**display, "scaling": "fill"} if fills and automatic else dict(display)


def target(area: QRectF, screen: QSize, picture: QSize, display: Mapping[str, Any]) -> QRectF:
    """Where a wallpaper of the size *picture* is, if *area* is its monitor."""
    at = place((picture.width(), picture.height()), (screen.width(), screen.height()), dict(display))
    across, down = area.width() / screen.width(), area.height() / screen.height()
    return QRectF(area.x() + at.x * across, area.y() + at.y * down, at.width * across, at.height * down)


def draw_note(painter: QPainter, area: QRectF, text: str) -> None:
    """Write *text* on a dark label in the lower left corner of *area*."""
    painter.save()
    painter.setFont(look.font(10))
    metrics = painter.fontMetrics()
    room = QRectF(0, 0, min(area.width(), metrics.horizontalAdvance(text) + 12), metrics.height() + 4)
    room.moveBottomLeft(area.bottomLeft())
    painter.fillRect(room, QColor(0, 0, 0, 170))
    painter.setPen(QColor("#ffffff"))
    painter.drawText(room, Qt.AlignmentFlag.AlignCenter,
                     metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(room.width()) - 6))
    painter.restore()
