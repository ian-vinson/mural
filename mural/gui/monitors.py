# mural/gui/monitors.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Where the monitors are, and widgets that say it next to their names.

A monitor's name is what the service and the engine know it by. It's never read
from what a widget shows: :class:`MonitorCombo` has it as data, and
:class:`MonitorBox` in ``monitor``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QPainter, QPalette, QScreen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStyleOptionViewItem,
    QStylePainter,
    QWidget,
)

from mural.core.monitor_manager import normalize_monitor_name
from mural.gui import look

NAME = Qt.ItemDataRole.UserRole
_GAP = 8
_SMALL = 11


def places(monitors: Mapping[str, QRect]) -> dict[str, str]:
    """Where each monitor is: "Top", "Bottom Left", "Middle" between two others, or nothing if it's the only one."""
    return {
        name: _in_words(
            _side(rect.left(), rect.width(), [(r.left(), r.width()) for r in monitors.values()]),
            _side(rect.top(), rect.height(), [(r.top(), r.height()) for r in monitors.values()]),
        )
        for name, rect in monitors.items()
    }


def _side(start: int, length: int, others: Iterable[tuple[int, int]]) -> int | None:
    """-1 before, 1 after and 0 between other monitors. ``None`` if all of them are beside it the other way."""
    before = after = False
    for other, size in others:
        # Edges that don't match exactly don't make a monitor stand beside another.
        slack = min(length, size) // 10
        before |= other + size <= start + slack
        after |= start + length <= other + slack
    return {(False, True): -1, (True, False): 1, (True, True): 0}.get((before, after))


def _in_words(across: int | None, down: int | None) -> str:
    words = [{-1: "Top", 0: "Middle", 1: "Bottom"}.get(down, ""), {-1: "Left", 0: "Middle", 1: "Right"}.get(across, "")]
    return " ".join(dict.fromkeys(word for word in words if word))


class Layout(QObject):
    """The arrangement of the monitors now.

    Signals:
        changed: A monitor came, went or was moved.
    """

    changed = Signal()

    def __init__(self, app: QGuiApplication) -> None:
        super().__init__(app)
        self.monitors: dict[str, QRect] = {}
        self._places: dict[str, str] = {}
        # Moving one monitor moves others as well.
        self._soon = QTimer(self)
        self._soon.setSingleShot(True)
        self._soon.setInterval(100)
        self._soon.timeout.connect(self.read)
        app.screenAdded.connect(self._on_added)
        app.screenRemoved.connect(lambda _screen: self._soon.start())
        for screen in app.screens():
            screen.geometryChanged.connect(self._soon.start)
        self.read()

    def _on_added(self, screen: QScreen) -> None:
        screen.geometryChanged.connect(self._soon.start)
        self._soon.start()

    @staticmethod
    def _rects() -> dict[str, QRect]:
        return {normalize_monitor_name(s.name()): s.geometry() for s in QGuiApplication.screens()}

    def read(self) -> None:
        """Look at the monitors again."""
        now = self._rects()
        if now != self.monitors:
            self.monitors, self._places = now, places(now)
            self.changed.emit()

    def together(self) -> QRect:
        """All monitors as one."""
        whole = QRect()
        for rect in self.monitors.values():
            whole = whole.united(rect)
        return whole if not whole.isEmpty() else QRect(0, 0, 1920, 1080)

    def pixels(self, monitor: str) -> QSize:
        """How many pixels *monitor* has."""
        for screen in QGuiApplication.screens():
            if normalize_monitor_name(screen.name()) == monitor:
                return screen.geometry().size() * screen.devicePixelRatio()
        rect = self.monitors.get(monitor)
        return rect.size() if rect else QSize(1920, 1080)

    def place(self, monitor: str) -> str:
        """Where *monitor* is, or an empty text."""
        return self._places.get(monitor, "")


_layout: Layout | None = None


def layout() -> Layout:
    """The one :class:`Layout` of the app."""
    global _layout
    if _layout is None:
        _layout = Layout(QApplication.instance())
    return _layout


def called(monitor: str) -> str:
    """*monitor* and where it is, for sentences and menus."""
    place = layout().place(monitor)
    return f"{monitor} ({place})" if place else monitor


# --- widgets --------------------------------------------------------------------


def _draw(painter: QPainter, area: QRect, monitor: str, colour: QColor, small_colour: QColor) -> None:
    """The name, and small beside it the place."""
    middle = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
    painter.save()
    painter.setPen(colour)
    metrics = painter.fontMetrics()
    painter.drawText(area, middle, metrics.elidedText(monitor, Qt.TextElideMode.ElideRight, area.width()))
    painter.setPen(small_colour)
    painter.setFont(look.font(_SMALL))
    painter.drawText(area.adjusted(metrics.horizontalAdvance(monitor) + _GAP, 0, 0, 0), middle, layout().place(monitor))
    painter.restore()


def _more_width(monitor: str) -> int:
    place = layout().place(monitor)
    return QFontMetrics(look.font(_SMALL)).horizontalAdvance(place) + _GAP if place else 0


class MonitorDelegate(QStyledItemDelegate):
    """Draws the monitors in lists and tables whose items have their name as :data:`NAME`."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:  # noqa: ANN001
        monitor = index.data(NAME)
        if not monitor:
            super().paint(painter, option, index)
            return
        self.initStyleOption(option, index)
        option.text = ""
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        colour = option.palette.color(QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, option, option.widget) + 3
        painter.setFont(option.font)
        _draw(painter, option.rect.adjusted(margin, 0, 0, 0), monitor, colour,
              colour if selected else look.colour("muted"))

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: ANN001, N802
        return super().sizeHint(option, index) + QSize(_more_width(index.data(NAME) or ""), 0)


class MonitorCombo(QComboBox):
    """Chooses one of the monitors.

    Signals:
        chosen: Name of the monitor, or an empty text.
    """

    chosen = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName("Monitor")
        self.setItemDelegate(MonitorDelegate(self))
        self.currentIndexChanged.connect(lambda _at: self.chosen.emit(self.monitor()))
        layout().changed.connect(self._name_items)

    def set_monitors(self, monitors: Iterable[str]) -> None:
        """Offer *monitors*. The chosen one stays if it's one of them. Doesn't emit :attr:`chosen`."""
        before, blocked = self.monitor(), self.blockSignals(True)
        self.clear()
        for monitor in monitors:
            self.addItem(monitor, monitor)
        if not self.count():
            self.addItem("(no monitors detected)", "")
        self._name_items()
        self.setCurrentIndex(max(0, self.findData(before)))
        self.blockSignals(blocked)

    def _name_items(self) -> None:
        for at in range(self.count()):
            if monitor := self.itemData(at):
                self.setItemText(at, called(monitor))  # for screen readers
        self.update()

    def monitors(self) -> list[str]:
        """The names of all monitors in here."""
        return [name for at in range(self.count()) if (name := self.itemData(at))]

    def monitor(self) -> str:
        """The name of the chosen monitor, or an empty text."""
        return self.currentData() or ""

    def choose(self, monitor: str) -> bool:
        """Choose *monitor*, if it's in here."""
        at = self.findData(monitor)
        if at >= 0:
            self.setCurrentIndex(at)
        return at >= 0

    def paintEvent(self, event) -> None:  # noqa: ANN001, N802
        if not self.monitor():
            super().paintEvent(event)
            return
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentText = ""
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        area = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, self)
        plain = self.palette().color(self.foregroundRole())
        _draw(painter, area.adjusted(3, 0, 0, 0), self.monitor(), plain, look.colour("muted"))


class MonitorBox(QCheckBox):
    """A check box for one monitor, whose name is :attr:`monitor`."""

    def __init__(self, monitor: str, parent: QWidget | None = None) -> None:
        super().__init__(monitor.replace("&", "&&"), parent)
        self.monitor = monitor
        layout().changed.connect(self._place_changed)
        self._place_changed()

    def _place_changed(self) -> None:
        self.setAccessibleName(called(self.monitor))
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return super().sizeHint() + QSize(_more_width(self.monitor), 0)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def hitButton(self, at: QPoint) -> bool:  # noqa: N802
        return self.rect().contains(at)

    def paintEvent(self, event) -> None:  # noqa: ANN001, N802
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        area = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxContents, option, self)
        area.setRight(self.width())
        # The style has drawn the name.
        area.adjust(self.fontMetrics().horizontalAdvance(self.monitor) + _GAP, 0, 0, 0)
        painter = QPainter(self)
        painter.setFont(look.font(_SMALL))
        painter.setPen(look.colour("muted"))
        painter.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, layout().place(self.monitor))
