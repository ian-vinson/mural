# mural/gui/look.py
# GPL v3 — see LICENSE
"""Colours and sizes that follow the desktop's colour scheme and font."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QWidget

# On a light and on a dark window. All are readable on Breeze, also in small letters.
_TONES = {
    "good": ("#1b6e36", "#4cd07d"),
    "warning": ("#8a4b00", "#ffb74d"),
    "bad": ("#b3261e", "#ff8a80"),
}
# The sizes below were chosen with a font of this height, 9 points on most desktops.
_DESIGN_HEIGHT = 17
_DESIGN_TEXT = 13


def is_dark() -> bool:
    return QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128


def mixed(share: float) -> QColor:
    """The window's colour with *share* (0 to 1) of its text's colour."""
    palette = QApplication.palette()
    window, text = palette.color(QPalette.ColorRole.Window), palette.color(QPalette.ColorRole.WindowText)
    parts = ((getattr(window, c)(), getattr(text, c)()) for c in ("red", "green", "blue"))
    return QColor(*(round(a + (b - a) * share) for a, b in parts))


def colour(tone: str) -> QColor:
    """``"plain"``, ``"muted"``, ``"good"``, ``"warning"`` or ``"bad"`` in the current colour scheme."""
    if tone in _TONES:
        return QColor(_TONES[tone][is_dark()])
    return mixed(0.72 if tone == "muted" else 1)


def grown(size: int) -> int:
    """*size* in pixels, larger if the desktop's font is."""
    return round(size * max(1.0, QFontMetrics(QApplication.font()).height() / _DESIGN_HEIGHT))


def font(size: int, bold: bool = False) -> QFont:
    """The desktop's font, where 13 is its normal size."""
    result = QApplication.font()
    if result.pointSizeF() > 0:
        result.setPointSizeF(result.pointSizeF() * size / _DESIGN_TEXT)
    else:
        result.setPixelSize(max(1, round(result.pixelSize() * size / _DESIGN_TEXT)))
    result.setBold(bold)
    return result


class _Look(QObject):
    """How a label was dressed, to do it again in :func:`refresh`."""

    def __init__(self, label: QLabel) -> None:
        super().__init__(label)
        self.tone, self.size, self.bold = "plain", _DESIGN_TEXT, False

    def dress(self) -> None:
        letters = font(self.size)
        unit = f"{letters.pointSizeF():.2f}pt" if letters.pointSizeF() > 0 else f"{letters.pixelSize()}px"
        # With "QLabel", so that the label's tooltip isn't dressed too.
        self.parent().setStyleSheet(
            f"QLabel {{ color: {colour(self.tone).name()}; font-size: {unit};"
            f" font-weight: {'bold' if self.bold else 'normal'}; }}"
        )


def text(label: QLabel, tone: str = "plain", size: int = _DESIGN_TEXT, bold: bool = False) -> None:
    """Give *label* a colour (see :func:`colour`) and a size, where 13 is the desktop's normal font."""
    look = label.findChild(_Look, options=Qt.FindChildOption.FindDirectChildrenOnly) or _Look(label)
    look.tone, look.size, look.bold = tone, size, bold
    look.dress()


def refresh(window: QWidget) -> None:
    """Dress everything in *window* again. Qt doesn't tell what has a style sheet about new colours or fonts."""
    for look in window.findChildren(_Look):
        look.dress()
    for widget in window.findChildren(QWidget):
        sheet = widget.styleSheet()
        if "palette(" in sheet:
            widget.setStyleSheet("")
            widget.setStyleSheet(sheet)


def fitted(
    picture: QPixmap, width: int, height: int,
    mode: Qt.AspectRatioMode = Qt.AspectRatioMode.KeepAspectRatio,
) -> QPixmap:
    """*picture* in this size, with as many pixels as the sharpest screen can show."""
    ratio = QApplication.instance().devicePixelRatio()
    result = picture.scaled(
        round(width * ratio), round(height * ratio), mode, Qt.TransformationMode.SmoothTransformation
    )
    result.setDevicePixelRatio(ratio)
    return result
