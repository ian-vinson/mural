# mural/gui/options_panel.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Everything that can be changed about one wallpaper on one monitor.

**Display** works for every wallpaper. **Wallpaper options** are the ones its
author provided. Changes are saved and shown while a control is being moved.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mural.core import options
from mural.core.options import WallpaperOptions
from mural.gui import look
from mural.gui.presets import PresetsButton
from mural.gui.shortcut_button import ShortcutButton
from mural.utils import saved
from mural.utils.conditions import holds
from mural.utils.placement import move, place
from mural.utils.properties import Project, WallpaperProperty, parse_properties, resolve

logger = logging.getLogger(__name__)

# Whether "More" was left open
PANEL_FILE = Path("~/.local/share/mural/panel.json").expanduser()
PANEL_VERSION = 1
# What is always there. Everything else is under "More".
FIRST = ("scaling", "speed", "volume")

# How long changes are collected before they are saved and shown.
_DELAY_MS = 50
_TYPING_DELAY_MS = 500

DEFAULTS: dict[str, Any] = {
    "scaling": "default", "x": 50.0, "y": 50.0, "zoom": 100.0, "flip-x": False, "flip-y": False,
    "speed": 100.0, "volume": 100.0, "muted": False, "audio-response": True, "repeat": True,
    "brightness": 100.0, "contrast": 100.0, "saturation": 100.0, "hue": 0.0, "border": "",
}
_SCALINGS = (
    ("Automatic", "default"), ("Fill the screen", "fill"), ("Show everything", "fit"),
    ("Stretch", "stretch"), ("Original size", "original"),
)
_PICTURES = "Pictures and videos (*.jpg *.jpeg *.png *.bmp *.gif *.webp *.avif *.mp4 *.webm *.mkv *.mov)"
_VIDEOS = "Videos (*.mp4 *.webm *.mkv *.mov *.avi *.m4v)"


def hidden_settings(kind: str, path: str) -> set[str]:
    """Display settings that can't do anything for this kind of wallpaper."""
    if kind == "web":
        return {"speed", "volume", "repeat"}  # a page's sound can only be on or off
    if kind == "image":
        silent = {"volume", "muted", "audio-response"}
        return silent if Path(path).suffix.lower() == ".gif" else silent | {"speed", "repeat"}
    if kind == "video":
        return {"audio-response"}
    return {"repeat"}


# ---------------------------------------------------------------------------
# Small controls
# ---------------------------------------------------------------------------


class _NoAccidentalWheel(QObject):
    """Scrolling the panel must not change the control below the pointer."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Wheel and not watched.hasFocus():  # type: ignore[attr-defined]
            event.ignore()
            return True
        return False


class Number(QWidget):
    """A slider and an exact number.

    Args:
        low: Smallest number that can be typed.
        high: Largest number that can be typed.
        step: One step of the slider and of the arrow keys.
        decimals: Digits after the point.
        unit: Shown behind the number.
        reach: The slider's end, if it should be before *high*.
    """

    changed: ClassVar[Signal] = Signal(float)

    def __init__(
        self, low: float, high: float, step: float, decimals: int, unit: str = "",
        reach: float | None = None,
    ) -> None:
        super().__init__()
        self._low = low
        self._step = step if step > 0 else 1.0
        self._wheel = _NoAccidentalWheel(self)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        end = high if reach is None else reach
        self.slider.setRange(0, max(1, min(100_000, round((end - low) / self._step))))
        self.box = QDoubleSpinBox()
        self.box.setDecimals(decimals)
        self.box.setRange(low, max(low, high))
        self.box.setSingleStep(self._step)
        self.box.setSuffix(unit)
        self.box.setKeyboardTracking(False)
        self.box.setFixedWidth(look.grown(92))
        for control in (self.slider, self.box):
            control.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            control.installEventFilter(self._wheel)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.slider, 1)
        row.addWidget(self.box)
        self.slider.valueChanged.connect(lambda at: self.box.setValue(low + at * self._step))
        self.box.valueChanged.connect(self._on_number)

    def _on_number(self, value: float) -> None:
        self._show_on_slider(value)
        self.changed.emit(value)

    def _show_on_slider(self, value: float) -> None:
        with QSignalBlocker(self.slider):
            self.slider.setValue(round((value - self._low) / self._step))

    def value(self) -> float:
        return self.box.value()

    def set_value(self, value: float) -> None:
        """Show *value* without reporting a change."""
        with QSignalBlocker(self.box):
            self.box.setValue(value)
        self._show_on_slider(self.box.value())


def _name(control: QWidget, name: str) -> None:
    """Tell screen readers the *name* that is written beside *control*."""
    if isinstance(control, Number):
        control.slider.setAccessibleName(name)
        control.box.setAccessibleName(name)
    elif isinstance(control, FilePicker):
        control.button.setAccessibleName(name)
    else:
        control.setAccessibleName(name)


class ColourButton(QPushButton):
    """Shows a colour and lets it be changed, live."""

    changed: ClassVar[Signal] = Signal(QColor)

    def __init__(self) -> None:
        super().__init__()
        self._colour = QColor("black")
        self.setFixedSize(look.grown(64), look.grown(24))
        self.clicked.connect(self._choose)

    def set_colour(self, colour: QColor) -> None:
        self._colour = colour
        self.setStyleSheet(f"background: {colour.name()}; border: 1px solid palette(mid); border-radius: 4px;")

    def _choose(self) -> None:
        before = self._colour
        dialog = QColorDialog(before, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        # Not every desktop's own dialog reports colours while it's open.
        dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog)
        dialog.currentColorChanged.connect(self._pick)
        dialog.rejected.connect(lambda: self._pick(before))
        dialog.open()

    def _pick(self, colour: QColor) -> None:
        self.set_colour(colour)
        self.changed.emit(colour)


class FilePicker(QWidget):
    """A file or folder, and a way back to none."""

    changed: ClassVar[Signal] = Signal(str)

    def __init__(self, kind: str, files: str = "") -> None:
        super().__init__()
        self._kind, self._files, self._path = kind, files, ""
        self.button = QPushButton()
        self.button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.button.clicked.connect(self._choose)
        self.clear = QPushButton("✕")
        self.clear.setFixedWidth(look.grown(28))
        self.clear.setToolTip("Use none")
        self.clear.setAccessibleName("Use none")
        self.clear.clicked.connect(lambda: self._set(""))
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.button, 1)
        row.addWidget(self.clear)
        self.show_path("")

    def show_path(self, path: str) -> None:
        self._path = path
        self.button.setText(Path(path).name if path else "Choose…")
        self.button.setToolTip(path)
        self.clear.setVisible(bool(path))

    def _set(self, path: str) -> None:
        self.show_path(path)
        self.changed.emit(path)

    def _choose(self) -> None:
        start = self._path or str(Path.home())
        if self._kind == "folder":
            path = QFileDialog.getExistingDirectory(self, "Choose a folder", start)
        else:
            path, _ = QFileDialog.getOpenFileName(
                self, "Choose a file", start, f"{self._files};;All files (*)"
            )
        if path:
            self._set(path)


# ---------------------------------------------------------------------------
# The picture on its screen
# ---------------------------------------------------------------------------


class PositionPreview(QWidget):
    """The wallpaper on its monitor, to be moved with mouse, wheel and arrow keys."""

    moved: ClassVar[Signal] = Signal(float, float)
    zoomed: ClassVar[Signal] = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        self._pixmap = QPixmap()
        self._text = "No preview"
        self._screen = QSize(1920, 1080)
        self._picture = QSize(1920, 1080)
        self._display = dict(DEFAULTS)
        self._editable = False
        self._grabbed: QPointF | None = None
        self.always_zooms = False  # else only with the focus, as the panel around it scrolls
        self.setFixedHeight(200)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Position of the wallpaper on its monitor")

    def show_text(self, text: str) -> None:
        self._pixmap, self._text = QPixmap(), text
        self.set_editable(False)

    def show_picture(self, path: str | None) -> None:
        self._text = "No preview"
        self._pixmap = QPixmap()
        if path:
            # The extension often doesn't match the format, so look at the content.
            reader = QImageReader(path)
            reader.setDecideFormatFromContent(True)
            image = reader.read()
            if not image.isNull():
                self._pixmap = QPixmap.fromImage(image)
        self.update()

    def show_image(self, image: QImage) -> None:
        self._pixmap = QPixmap.fromImage(image)
        self.update()

    def set_sizes(self, picture: QSize, screen: QSize) -> None:
        self._picture = picture if not picture.isEmpty() else screen
        self._screen = screen
        self.update()

    def set_display(self, display: dict[str, Any]) -> None:
        self._display = display
        self._update_cursor()
        self.update()

    def set_editable(self, editable: bool) -> None:
        self._editable = editable
        self.setToolTip(
            "Drag to move, scroll to zoom. The arrow keys move it a little, with Shift by one pixel."
            if editable else ""
        )
        self._update_cursor()
        self.update()

    def _update_cursor(self) -> None:
        shape = Qt.CursorShape.OpenHandCursor if self._editable else Qt.CursorShape.ArrowCursor
        self.setCursor(Qt.CursorShape.ClosedHandCursor if self._grabbed else shape)

    # Geometry: the screen is drawn in the middle, with some room around it.

    def _scale(self) -> float:
        return min(
            (self.width() - 24) / self._screen.width(), (self.height() - 24) / self._screen.height()
        )

    def _screen_rect(self) -> QRectF:
        scale = self._scale()
        width, height = self._screen.width() * scale, self._screen.height() * scale
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height)

    def _place(self) -> Any:
        return place(
            (self._picture.width(), self._picture.height()),
            (self._screen.width(), self._screen.height()),
            self._display,
        )

    def picture_rect(self) -> QRectF:
        """Where the wallpaper is drawn in this widget."""
        scale, screen, at = self._scale(), self._screen_rect(), self._place()
        return QRectF(
            screen.x() + at.x * scale, screen.y() + at.y * scale, at.width * scale, at.height * scale
        )

    def paintEvent(self, _event: QEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.fillRect(self.rect(), look.mixed(0.08))
        if self._pixmap.isNull():
            painter.setPen(look.colour("muted"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)
            if not self._editable:
                return
        screen, target = self._screen_rect(), self.picture_rect()
        # What reaches beyond the screen is shown faintly.
        painter.setOpacity(0.22)
        self._draw(painter, target)
        painter.setOpacity(1)
        painter.save()
        painter.setClipRect(screen)
        painter.fillRect(screen, QColor(self._display.get("border") or "#000000"))
        self._draw(painter, target)
        painter.restore()
        painter.setPen(
            QPen(self.palette().highlight(), 3) if self.hasFocus() else QPen(look.mixed(0.5), 2)
        )
        painter.drawRect(screen)

    def _draw(self, painter: QPainter, target: QRectF) -> None:
        if self._pixmap.isNull():
            return
        # Previews are often square. The middle of one has the wallpaper's shape.
        size = QSize(self._picture).scaled(self._pixmap.size(), Qt.AspectRatioMode.KeepAspectRatio)
        source = QRectF(
            (self._pixmap.width() - size.width()) / 2, (self._pixmap.height() - size.height()) / 2,
            size.width(), size.height(),
        )
        painter.save()
        painter.translate(target.center())
        painter.scale(-1 if self._display.get("flip-x") else 1, -1 if self._display.get("flip-y") else 1)
        painter.translate(-target.center())
        painter.drawPixmap(target, self._pixmap, source)
        painter.restore()

    def _move(self, dx: float, dy: float) -> None:
        """Move the wallpaper by pixels of its screen."""
        at = self._place()
        old = float(self._display.get("x", 50)), float(self._display.get("y", 50))
        new = (
            move(old[0], dx, at.width, self._screen.width()),
            move(old[1], dy, at.height, self._screen.height()),
        )
        if new != old:
            self.moved.emit(*new)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if self._editable and event.button() == Qt.MouseButton.LeftButton:
            self._grabbed = event.position()
            self._update_cursor()

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._grabbed is not None:
            way = (event.position() - self._grabbed) / self._scale()
            self._grabbed = event.position()
            self._move(way.x(), way.y())

    def mouseReleaseEvent(self, _event: Any) -> None:  # noqa: N802
        self._grabbed = None
        self._update_cursor()

    def wheelEvent(self, event: Any) -> None:  # noqa: N802
        if not self._editable or not (self.hasFocus() or self.always_zooms):
            event.ignore()  # the panel scrolls
            return
        zoom = float(self._display.get("zoom", 100)) * 1.05 ** (event.angleDelta().y() / 120)
        self.zoomed.emit(min(1000.0, max(10.0, round(zoom, 1))))
        event.accept()

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        way = {
            Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
            Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1),
        }.get(event.key())
        if way is None or not self._editable:
            super().keyPressEvent(event)
            return
        pixels = 1 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 10
        self._move(way[0] * pixels, way[1] * pixels)


class MoreButton(QToolButton):
    """Opens and closes what's below it, remembers that, and says if something in there was changed."""

    def __init__(self) -> None:
        super().__init__()
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.set_changed(0)
        self.setChecked(saved.read(PANEL_FILE, PANEL_VERSION).get("more") is True)
        self._show_arrow(self.isChecked())
        self.toggled.connect(self._show_arrow)
        self.toggled.connect(self._remember)

    def set_changed(self, count: int) -> None:
        self.setText(f"More  ● {count} changed" if count else "More")
        self.setToolTip(
            "Position, zoom, colours, and what the wallpaper's author provides"
            + ("\nSomething in here differs from its default" if count else "")
        )

    def _show_arrow(self, is_open: bool) -> None:
        self.setArrowType(Qt.ArrowType.DownArrow if is_open else Qt.ArrowType.RightArrow)

    @staticmethod
    def _remember(is_open: bool) -> None:
        try:
            saved.write(PANEL_FILE, PANEL_VERSION, {"more": is_open})
        except OSError as exc:
            logger.warning("Can't note whether More is open: %s", exc)


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------


class OptionsPanel(QWidget):
    """The options of one wallpaper on one monitor.

    Args:
        preview: Shows the position, and changes it.
    """

    # Monitor and wallpaper whose saved options changed.
    changed: ClassVar[Signal] = Signal(str, str)

    def __init__(self, preview: PositionPreview, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._preview = preview
        self._wallpaper = self._monitor = ""
        self._project = Project("")
        self._properties: list[WallpaperProperty] = []
        self._chosen = WallpaperOptions()
        self._display_rows: dict[str, QWidget] = {}
        self._show_display: dict[str, Callable[[Any], None]] = {}
        self._rows: list[tuple[WallpaperProperty, QWidget]] = []
        self._has_shortcuts = False  # until the engine says so
        self._wheel = _NoAccidentalWheel(self)

        self._unsaved = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.flush)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._note = QLabel()
        self._note.setWordWrap(True)
        look.text(self._note, "warning", 11)
        self._note.hide()
        self.display_reset = self._heading(layout, "Display", self.reset_display)
        layout.addWidget(self._note)
        self._first_area, self._display_area = QWidget(), QWidget()
        layout.addWidget(self._first_area)
        self.more = MoreButton()
        layout.addWidget(self.more)
        self._more_area = QWidget()
        self._more_area.setVisible(self.more.isChecked())
        self.more.toggled.connect(self._more_area.setVisible)
        layout.addWidget(self._more_area)
        layout = QVBoxLayout(self._more_area)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.presets = PresetsButton(lambda: self._chosen, self.use)
        layout.addWidget(self.presets)
        self._build_display(self._first_area, self._display_area)
        layout.addWidget(self._display_area)
        self._options_box = QWidget()
        box = QVBoxLayout(self._options_box)
        box.setContentsMargins(0, 6, 0, 0)
        self.options_reset = self._heading(box, "Wallpaper options", self.reset_properties)
        self._options_layout = QVBoxLayout()
        self._options_layout.setSpacing(6)
        box.addLayout(self._options_layout)
        layout.addWidget(self._options_box)
        self._options_box.hide()

        preview.moved.connect(self._on_moved)
        preview.zoomed.connect(lambda zoom: self._choose_display("zoom", zoom, show=True))

    @staticmethod
    def _heading(layout: QVBoxLayout, text: str, reset: Callable[[], None]) -> QPushButton:
        row = QHBoxLayout()
        label = QLabel(text)
        look.text(label, "plain", bold=True)
        button = QPushButton("Reset")
        _make_small(button)
        button.setToolTip(f"Put everything under “{text}” back to its default")
        button.clicked.connect(reset)
        row.addWidget(label, 1)
        row.addWidget(button)
        layout.addLayout(row)
        return button

    # ------------------------------------------------------------------
    # Display
    # ------------------------------------------------------------------

    def _build_display(self, first: QWidget, more: QWidget) -> None:
        grids = QGridLayout(first), QGridLayout(more)
        for each in grids:
            each.setContentsMargins(0, 0, 0, 0)
            each.setColumnStretch(1, 1)

        def add(label: str, control: QWidget, *keys: str) -> None:
            grid = grids[0 if set(keys) & set(FIRST) else 1]
            row = grid.rowCount()
            name = QLabel(label)
            look.text(name, "plain", 12)
            grid.addWidget(name, row, 0)
            grid.addWidget(control, row, 1)
            for key in keys:
                self._display_rows[key] = control
            control.setProperty("name_label", name)
            _name(control, label)

        self.scaling = QComboBox()
        for label, value in _SCALINGS:
            self.scaling.addItem(label, value)
        self.scaling.installEventFilter(self._wheel)
        self.scaling.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.scaling.setToolTip(
            "Automatic — suits most wallpapers\n"
            "Fill the screen — never leaves a gap, may cut off edges\n"
            "Show everything — may leave bars\n"
            "Stretch — may distort\n"
            "Original size — one pixel for each pixel"
        )
        self.scaling.currentIndexChanged.connect(
            lambda: self._choose_display("scaling", self.scaling.currentData())
        )
        self._show_display["scaling"] = lambda value: self.scaling.setCurrentIndex(
            max(0, self.scaling.findData(value))
        )
        add("Size", self.scaling, "scaling")

        alignment = QWidget()
        cells = QGridLayout(alignment)
        cells.setContentsMargins(0, 0, 0, 0)
        cells.setSpacing(2)
        self.alignment: dict[tuple[int, int], QPushButton] = {}
        names = {0: ("left", "top"), 50: ("centre", "middle"), 100: ("right", "bottom")}
        arrows = ("↖", "↑", "↗", "←", "•", "→", "↙", "↓", "↘")
        for i, (y, x) in enumerate((y, x) for y in (0, 50, 100) for x in (0, 50, 100)):
            button = QPushButton(arrows[i])
            button.setCheckable(True)
            button.setFixedSize(look.grown(30), look.grown(20))
            button.setToolTip(f"{names[y][1]} {names[x][0]}".capitalize())
            button.setAccessibleName(button.toolTip())
            _make_small(button)
            button.clicked.connect(lambda _on, at=(x, y): self._on_moved(*map(float, at)))
            cells.addWidget(button, i // 3, i % 3)
            self.alignment[(x, y)] = button
        cells.setColumnStretch(3, 1)
        add("Alignment", alignment)

        self.numbers: dict[str, Number] = {}
        for key, label, control in (
            ("x", "Horizontal", Number(0, 100, 0.5, 2, " %")),
            ("y", "Vertical", Number(0, 100, 0.5, 2, " %")),
            ("zoom", "Zoom", Number(10, 1000, 1, 1, " %", reach=400)),
        ):
            self._add_number(add, key, label, control)

        flip = QWidget()
        row = QHBoxLayout(flip)
        row.setContentsMargins(0, 0, 0, 0)
        for key, label in (("flip-x", "Left to right"), ("flip-y", "Upside down")):
            row.addWidget(self._add_switch(key, label))
        row.addStretch()
        add("Flip", flip, "flip-x", "flip-y")

        for key, label, control in (
            ("speed", "Speed", Number(5, 1000, 5, 0, " %", reach=400)),
            ("volume", "Volume", Number(0, 100, 1, 0, " %")),
        ):
            self._add_number(add, key, label, control)
        add("", self._add_switch("muted", "Mute"), "muted")
        add("", self._add_switch("audio-response", "React to sound"), "audio-response")
        add("", self._add_switch("repeat", "Start again at the end"), "repeat")
        for key, label, control in (
            ("brightness", "Brightness", Number(0, 400, 1, 0, " %", reach=200)),
            ("contrast", "Contrast", Number(0, 400, 1, 0, " %", reach=200)),
            ("saturation", "Saturation", Number(0, 400, 1, 0, " %", reach=200)),
            ("hue", "Hue", Number(-180, 180, 1, 0, "°")),
        ):
            self._add_number(add, key, label, control)

        border = QWidget()
        row = QHBoxLayout(border)
        row.setContentsMargins(0, 0, 0, 0)
        self.border = ColourButton()
        self.border.setAccessibleName("Colour of the border")
        self.border.changed.connect(lambda colour: self._choose_display("border", colour.name()))
        row.addWidget(self.border)
        own = QPushButton("Wallpaper's own")
        _make_small(own)
        own.clicked.connect(lambda: self._choose_display("border", "", show=True))
        row.addWidget(own)
        row.addStretch()
        self._show_display["border"] = lambda value: self.border.set_colour(QColor(value or "#000000"))
        border.setToolTip("The colour where the wallpaper doesn't reach")
        add("Border", border, "border")

    def _add_number(self, add: Callable[..., None], key: str, label: str, control: Number) -> None:
        self.numbers[key] = control
        control.changed.connect(lambda value: self._choose_display(key, value))
        self._show_display[key] = lambda value: control.set_value(float(value))
        add(label, control, key)

    def _add_switch(self, key: str, label: str) -> QCheckBox:
        box = QCheckBox(label)
        box.toggled.connect(lambda on: self._choose_display(key, on))
        self._show_display[key] = lambda value: box.setChecked(bool(value))
        box.setObjectName(key)
        return box

    def _base(self) -> dict[str, Any]:
        return {**DEFAULTS, **self._project.display}

    def display(self) -> dict[str, Any]:
        """All display settings, with what was chosen."""
        return {**self._base(), **self._chosen.display}

    def _choose_display(self, key: str, value: Any, show: bool = False) -> None:
        # Only what differs is saved, so that later versions can change a default.
        if value == self._base()[key]:
            self._chosen.display.pop(key, None)
        else:
            self._chosen.display[key] = value
        if show:
            self._show_values(key)
        self._after_display_change()
        self._save_soon()

    def _on_moved(self, x: float, y: float) -> None:
        self._choose_display("x", x, show=True)
        self._choose_display("y", y, show=True)

    def _show_values(self, *keys: str) -> None:
        display = self.display()
        for key in keys or self._show_display:
            control = self._display_rows[key]
            blocked = [QSignalBlocker(control)]
            blocked += [QSignalBlocker(child) for child in control.findChildren(QCheckBox)]
            self._show_display[key](display[key])
            del blocked

    def _after_display_change(self) -> None:
        display = self.display()
        self._preview.set_display(display)
        for (x, y), button in self.alignment.items():
            button.setChecked((display["x"], display["y"]) == (x, y))
        self.display_reset.setEnabled(bool(self._chosen.display))
        self._mark_changes()
        self.presets.refresh()

    def _mark_changes(self) -> None:
        """Count what was changed under "More"."""
        chosen = self._chosen
        self.more.set_changed(len(set(chosen.display) - set(FIRST)) + len(chosen.properties) + len(chosen.shortcuts))

    def reset_display(self) -> None:
        self._chosen.display.clear()
        self._show_values()
        self._after_display_change()
        self._save_soon()

    # ------------------------------------------------------------------
    # The author's options
    # ------------------------------------------------------------------

    def _build_properties(self) -> None:
        while (item := self._options_layout.takeAt(0)) is not None:
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self._rows = []
        for option in self._properties:
            widget = self._create(option)
            if widget is not None:
                self._options_layout.addWidget(widget)
                self._rows.append((option, widget))
        self._options_box.setVisible(any(option.has_value or option.type == "shortcut" for option, _ in self._rows))
        self._show_matching()

    def _create(self, option: WallpaperProperty) -> QWidget | None:
        value = self._chosen.properties.get(option.key, option.value)

        def choose(new: str, delay: int = _DELAY_MS) -> None:
            self._choose_property(option, new, delay)

        if option.type == "group":
            heading = QLabel(option.label)
            look.text(heading, "muted", 12, bold=True)
            heading.setWordWrap(True)
            return heading
        if option.type == "divider":
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setFrameShadow(QFrame.Shadow.Sunken)
            return line
        if option.type == "image":
            picture = QPixmap(option.image)
            if picture.isNull():
                return None
            label = QLabel()
            label.setPixmap(
                picture.scaled(
                    300, 120, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                ) if picture.width() > 300 or picture.height() > 120 else picture
            )
            return label
        if option.type == "text":
            if not option.label:
                return None
            text = QLabel(option.label)
            text.setTextFormat(Qt.TextFormat.PlainText)
            text.setWordWrap(True)
            look.text(text, "muted", 11)
            return text
        if option.type == "bool":
            box = QCheckBox(option.label.replace("&", "&&"))
            box.setChecked(bool(option.typed(value)))
            box.toggled.connect(lambda on: choose("1" if on else "0"))
            return box

        control: QWidget
        if option.type == "slider":
            number = Number(option.min_val, option.max_val, option.step, option.decimals)
            try:
                number.set_value(float(value))
            except ValueError:
                number.set_value(option.min_val)
            number.changed.connect(lambda new: choose(f"{new:.{max(option.decimals, 0)}f}"))
            control = number
        elif option.type == "combo":
            combo = QComboBox()
            combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            combo.installEventFilter(self._wheel)
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            for label, choice in option.choices:
                combo.addItem(label, choice)
            combo.setCurrentIndex(combo.findData(value))
            combo.currentIndexChanged.connect(lambda: choose(str(combo.currentData())))
            control = combo
        elif option.type == "color":
            button = ColourButton()
            button.set_colour(_colour(value))
            button.changed.connect(
                lambda c: choose(f"{c.redF():.5f} {c.greenF():.5f} {c.blueF():.5f}")
            )
            control = button
        elif option.type in ("picture", "file", "folder"):
            files = _VIDEOS if option.file_type == "video" else _PICTURES
            picker = FilePicker(option.type, files)
            picker.show_path(value)
            picker.changed.connect(choose)
            control = picker
        elif option.type == "textinput":
            line_edit = QLineEdit(value)
            # Not for every letter
            line_edit.textEdited.connect(lambda new: choose(new, _TYPING_DELAY_MS))
            control = line_edit
        else:
            shortcut = ShortcutButton(self._chosen.shortcuts.get(option.key, ""))
            shortcut.changed.connect(lambda new: self._choose_shortcut(option.key, new))
            control = shortcut

        row = QWidget()
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)
        name = QLabel(option.label)
        name.setTextFormat(Qt.TextFormat.PlainText)
        look.text(name, "plain", 12)
        name.setWordWrap(True)
        layout.addWidget(name)
        layout.addWidget(control)
        _name(control, option.label)
        return row

    def _choose_property(self, option: WallpaperProperty, value: str, delay: int) -> None:
        if value == option.value:
            self._chosen.properties.pop(option.key, None)
        else:
            self._chosen.properties[option.key] = value
        self._show_matching()
        self._save_soon(delay)

    def _choose_shortcut(self, key: str, target: str) -> None:
        self._chosen.shortcuts.pop(key, None)
        if target:
            self._chosen.shortcuts[key] = target
        self._show_matching()
        self._save_soon()

    def _show_matching(self) -> None:
        """Show the options whose conditions are true with the current values."""
        values = {
            option.key: option.typed(self._chosen.properties.get(option.key, option.value))
            for option in self._properties if option.has_value
        }
        heading: QWidget | None = None
        for option, widget in self._rows:
            visible = holds(option.condition, values) and (option.type != "shortcut" or self._has_shortcuts)
            widget.setVisible(visible)
            if option.type == "group":
                heading = widget if visible else None
                widget.setVisible(False)  # until something below it is shown
            elif heading is not None and visible and option.type != "divider":
                heading.setVisible(True)
        self.options_reset.setEnabled(bool(self._chosen.properties or self._chosen.shortcuts))
        self._mark_changes()
        self.presets.refresh()

    def reset_properties(self) -> None:
        self._chosen.properties.clear()
        self._chosen.shortcuts.clear()
        self._build_properties()
        self._save_soon()

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def show_wallpaper(self, wallpaper: str, kind: str, monitor: str) -> None:
        """Show the options saved for *wallpaper* on *monitor*."""
        self.flush()
        self._wallpaper, self._monitor = wallpaper, monitor
        self._project = resolve(wallpaper)
        self._properties = parse_properties(wallpaper)
        self._chosen = options.load(wallpaper, monitor)
        self.presets.set_wallpaper(wallpaper)
        # Its own file says whether a picture can move.
        hidden = hidden_settings(kind, self._project.path)
        for key, control in self._display_rows.items():
            for widget in (control, control.property("name_label")):
                widget.setVisible(key not in hidden)
        self._show_values()
        self._after_display_change()
        self._build_properties()
        self._preview.set_editable(True)

    def use(self, chosen: WallpaperOptions) -> None:
        """Replace all options with *chosen*, for example a preset."""
        self._chosen = WallpaperOptions(
            dict(chosen.display), dict(chosen.properties), dict(chosen.shortcuts)
        )
        self._show_values()
        self._after_display_change()
        self._build_properties()
        self._save_soon()

    def set_engine(self, engine: dict[str, Any]) -> None:
        """Only offer what the engine in use can do."""
        able = not engine or "set-display" in engine.get("commands", ())
        self._has_shortcuts = "shortcut" in engine.get("events", ())
        self._show_matching()
        for key, control in self._display_rows.items():
            control.setEnabled(able or key == "scaling")
        for button in self.alignment.values():
            button.setEnabled(able)
        self._preview.set_editable(able and bool(self._wallpaper))
        self._note.setText("" if able else "The engine in use can only change the size, not the rest.")
        self._note.setVisible(not able)

    @property
    def target(self) -> tuple[str, str]:
        """The monitor and wallpaper shown here."""
        return self._monitor, self._wallpaper

    def _save_soon(self, delay: int = _DELAY_MS) -> None:
        self._unsaved = True
        # Not started again by every change, so that something happens while dragging.
        if not self._timer.isActive() or delay > _DELAY_MS:
            self._timer.start(delay)

    def flush(self) -> None:
        """Save changes that are still waiting."""
        self._timer.stop()
        if self._unsaved and self._wallpaper:
            self._unsaved = False
            options.save(self._wallpaper, self._monitor, self._chosen)
            self.changed.emit(self._monitor, self._wallpaper)


def _make_small(button: QPushButton) -> None:
    # A style sheet would take the desktop's look away from the button.
    font = button.font()
    font.setPointSizeF(font.pointSizeF() * 0.85)
    button.setFont(font)


def _colour(value: str) -> QColor:
    """A colour the way authors write it, three numbers from 0 to 1."""
    try:
        red, green, blue = (min(1.0, max(0.0, float(part))) for part in value.split()[:3])
        return QColor.fromRgbF(red, green, blue)
    except ValueError:
        return QColor("white")
