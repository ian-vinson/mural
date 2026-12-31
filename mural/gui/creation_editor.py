# mural/gui/creation_editor.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The page where a wallpaper is made of a picture or video: a preview beside a few controls."""

from __future__ import annotations

import io
import json
import logging
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from mural.backend import discovery
from mural.backend.control import EngineControl
from mural.core import creations
from mural.core.options import WallpaperOptions
from mural.gui import look, monitors
from mural.gui.monitors import MonitorCombo
from mural.gui.notices import ENGINE_MISSING
from mural.gui.options_panel import OptionsPanel, PositionPreview, hidden_settings
from mural.gui.preview_run import PreviewRun
from mural.gui.workers import Worker
from mural.utils import colours, creation, thumbnail_gen
from mural.utils.creation import Creation, CreationError
from mural.utils.properties import Project

if TYPE_CHECKING:
    from PIL.Image import Image

logger = logging.getLogger(__name__)

_PREVIEW_SIDE = 1600
_THUMBNAIL_SIDE = 640
_WINDOW_WIDTH = 1280
_PANEL_WIDTH = 430
OLD_ENGINE = "Your engine can't look into videos without opening a window. A newer one can."


class Job(Worker):
    """Does something slow. *work* gets a function that says whether to give up.

    Signals:
        done: What *work* returned.
        failed: Why it didn't work, for people. Empty if somebody gave up.
    """

    done: ClassVar[Signal] = Signal(object)
    failed: ClassVar[Signal] = Signal(str)

    def __init__(self, work: Callable[[creations.Stop], Any]) -> None:
        super().__init__()
        self._work = work
        self._given_up = threading.Event()

    def stop(self) -> None:
        self._given_up.set()

    def run(self) -> None:
        try:
            result = self._work(self._given_up.is_set)
        except creations.Stopped:
            self.failed.emit("")
        except CreationError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            logger.exception("Unexpected trouble with a creation")
            self.failed.emit(f"Something went wrong: {exc}")
        else:
            self.done.emit(result)


def say(parent: QWidget, title: str, text: str, icon: QMessageBox.Icon = QMessageBox.Icon.Warning) -> None:
    box = QMessageBox(icon, title, text, QMessageBox.StandardButton.Ok, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)  # it has names from files
    box.exec()


def ask(parent: QWidget, title: str, text: str, *answers: str) -> str:
    """The chosen one of *answers*. The last one is for whoever isn't sure."""
    box = QMessageBox(QMessageBox.Icon.Question, title, text, QMessageBox.StandardButton.NoButton, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    buttons = {}
    for at, answer in enumerate(answers):
        last = at == len(answers) - 1
        role = QMessageBox.ButtonRole.RejectRole if last else QMessageBox.ButtonRole.AcceptRole
        buttons[answer] = box.addButton(answer, role)
        if last:
            box.setDefaultButton(buttons[answer])
            box.setEscapeButton(buttons[answer])
    box.exec()
    return next((answer for answer, button in buttons.items() if button is box.clickedButton()), answers[-1])


def heading(text: str) -> QLabel:
    label = QLabel(text)
    font = label.font()
    font.setPointSizeF(font.pointSizeF() * 1.3)
    font.setBold(True)
    label.setFont(font)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def load_media(file: Path, kind: str, stop: creations.Stop) -> tuple[Image, tuple[int, int]]:
    """A picture of *file* for the preview, and how large the original is."""
    if kind == creation.VIDEO:
        engine = discovery.find_lwe_binary()
        if not engine:
            raise CreationError(ENGINE_MISSING)
        if not thumbnail_gen.can_hide(str(engine)):
            raise CreationError(OLD_ENGINE)
        # Unlike a scene, a video has everything in its first picture.
        found = thumbnail_gen.whole_picture(str(engine), str(file), stop, enough=1)
        if stop():
            raise creations.Stopped
        if found is None:
            raise CreationError(f"The engine can't show {file.name}. It may be damaged, or in an unusual format.")
        found.image.thumbnail((_PREVIEW_SIDE, _PREVIEW_SIDE))
        return found.image, found.size
    try:
        image = thumbnail_gen.clearest(file)
    except OSError as exc:
        raise CreationError(f"{file.name} can't be read: {exc}") from exc
    size = image.size
    image.thumbnail((_PREVIEW_SIDE, _PREVIEW_SIDE))
    return image, size


def thumbnail_of(image: Image, display: dict[str, Any]) -> bytes:
    """All of the wallpaper, with its colours."""
    small = image.copy()
    small.thumbnail((_THUMBNAIL_SIDE, _THUMBNAIL_SIDE))
    file = io.BytesIO()
    colours.changed(small, display).save(file, "JPEG", quality=90)
    return file.getvalue()


class LookPanel(OptionsPanel):
    """The same controls as beside the Library, for a wallpaper's own look."""

    look_changed: ClassVar[Signal] = Signal()

    def __init__(self, preview: PositionPreview) -> None:
        super().__init__(preview)
        self.presets.hide()

    def show_look(self, file: Path, kind: str, chosen: dict[str, Any]) -> None:
        self._timer.stop()
        self._wallpaper, self._project = str(file), Project(str(file))
        self._chosen = WallpaperOptions(display=creation.display_of(chosen))
        hidden = hidden_settings("image" if kind == creation.PICTURE else "video", str(file)) | {"audio-response"}
        for key, control in self._display_rows.items():
            for widget in (control, control.property("name_label")):
                widget.setVisible(key not in hidden)
        self._show_values()
        self._after_display_change()

    def look(self) -> dict[str, Any]:
        """Only what was changed."""
        return creation.look_of(self._chosen.display)

    def flush(self) -> None:
        """Nothing is saved here, see :meth:`Editor.save`."""
        self._timer.stop()
        if self._unsaved:
            self._unsaved = False
            self.look_changed.emit()


class _Play:
    """The engine in a window, which takes over changes while it runs."""

    def __init__(self, command: list[str], display: dict[str, Any], has_control: bool, ended: Callable[[], None]) -> None:
        self._folder = tempfile.TemporaryDirectory(prefix="mural-play-", ignore_cleanup_errors=True)
        self._control = EngineControl(Path(self._folder.name) / "engine.sock") if has_control else None
        if self._control:
            command = [command[0], "--control-socket", str(self._control.path), *command[1:]]
        self._wanted, self._shown = display, display
        self._changed = threading.Condition()
        self._over = False
        try:
            self.run = PreviewRun(command)
        except OSError:
            self._folder.cleanup()
            raise
        self.run.ended.connect(ended)
        if self._control:
            threading.Thread(target=self._send, name="play-changes", daemon=True).start()

    def show(self, display: dict[str, Any]) -> None:
        with self._changed:
            self._wanted = display
            self._changed.notify()

    def end(self) -> None:
        self.run.stop()
        self.over()

    def over(self) -> None:
        with self._changed:
            self._over = True
            self._changed.notify()
        if self._control is None:
            self._folder.cleanup()

    def _send(self) -> None:
        """Send the latest change, and leave out those it couldn't keep up with."""
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._over or self._wanted != self._shown)
                if self._over:
                    break
                wanted = self._wanted
            try:
                self._control.request("set-display", screen="default", display=wanted)
                self._shown = wanted
            except (OSError, ConnectionError):  # still starting, or gone
                with self._changed:
                    self._changed.wait_for(lambda: self._over, 0.2)
        self._folder.cleanup()


class Editor(QWidget):
    """Makes or changes one wallpaper.

    Signals:
        closed: Back to the list.
        saved: The folder that was saved.
        apply_wanted: Folder and monitor to show it on.
    """

    closed: ClassVar[Signal] = Signal()
    saved: ClassVar[Signal] = Signal(str)
    apply_wanted: ClassVar[Signal] = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self._folder: Path | None = None  # none until it's saved for the first time
        self._source = Path()
        self._kind = creation.PICTURE
        self._image: Image | None = None
        self._size = QSize(1920, 1080)
        self._before: Any = None
        self._engine: dict[str, Any] = {}
        self._play: _Play | None = None
        self._job: Job | None = None
        self._build()

    # --- the page -------------------------------------------------------------------

    def _build(self) -> None:
        column = QVBoxLayout(self)
        top = QHBoxLayout()
        self.back = QPushButton("‹ My Creations")
        self.back.clicked.connect(self.leave)
        self._title = heading("")
        self._title.setMinimumWidth(1)  # a long name is cut off
        self.state = QLabel()
        for widget in (self.back, self._title, self.state):
            top.addWidget(widget)
        top.addStretch()
        column.addLayout(top)

        self._work = QWidget()
        middle = QHBoxLayout(self._work)
        middle.setContentsMargins(0, 0, 0, 0)
        middle.addLayout(self._build_preview(), 1)
        middle.addWidget(self._build_controls())
        column.addWidget(self._work, 1)

        bottom = QHBoxLayout()
        self.hint = QLabel()
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setWordWrap(True)
        bottom.addWidget(self.hint, 1)
        self.give_up = QPushButton("Cancel")
        self.give_up.clicked.connect(self._give_up)
        self.give_up.hide()
        bottom.addWidget(self.give_up)
        self.export, self.apply, self.save_button = (
            QPushButton(text) for text in ("Export…", "Set as Wallpaper", "Save to Library"))
        for button, tip, action in (
            (self.export, "Saves it, and makes one file of it for others", self._export),
            (self.apply, "Saves it, and shows it on the monitor chosen here", self._apply),
            (self.save_button, "Ctrl+S", self.save),
        ):
            button.setToolTip(tip)
            button.setMinimumHeight(32)
            button.clicked.connect(lambda _=False, act=action: act())
            bottom.addWidget(button)
        self.save_button.setShortcut("Ctrl+S")
        self.save_button.setToolTip("Ctrl+S")
        column.addLayout(bottom)

    def _build_preview(self) -> QVBoxLayout:
        column = QVBoxLayout()
        self.preview = PositionPreview()
        self.preview.always_zooms = True
        self.preview.setMinimumHeight(look.grown(200))
        self.preview.setMaximumHeight(16777215)
        self.preview.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        column.addWidget(self.preview, 1)
        row = QHBoxLayout()
        self.play = QPushButton("▶ Play It")
        self.play.setToolTip("Shows the real wallpaper in a window, with speed and sound")
        self.play.clicked.connect(self._on_play)
        row.addWidget(self.play)
        note = QLabel("Drag to move, scroll to zoom.")
        look.text(note, "muted", 12)
        row.addWidget(note)
        row.addStretch()
        note = QLabel("Shown as on:")
        look.text(note, "muted", 12)
        row.addWidget(note)
        self.monitor = MonitorCombo()
        self.monitor.chosen.connect(lambda _name: self._show_sizes())
        row.addWidget(self.monitor)
        column.addLayout(row)
        return column

    def _build_controls(self) -> QWidget:
        side = QWidget()
        side.setFixedWidth(look.grown(_PANEL_WIDTH))
        column = QVBoxLayout(side)
        column.setContentsMargins(14, 0, 0, 0)
        column.addWidget(heading("About it"))
        form = QFormLayout()
        self.name, self.creator, self.tags = QLineEdit(), QLineEdit(), QLineEdit()
        for field in (self.name, self.creator):
            field.setMaxLength(creation.MAX_TEXT)
        self.tags.setPlaceholderText("Separated by commas")
        self.rating = QComboBox()
        self.rating.setPlaceholderText("Choose…")
        self.rating.addItems(creation.RATINGS)
        self.rating.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for text, field in (
            ("Name", self.name), ("Creator", self.creator), ("Tags", self.tags), ("Age rating", self.rating),
        ):
            form.addRow(text, field)
            field.setAccessibleName(text)
        for field in (self.name, self.creator, self.tags):
            field.textChanged.connect(self._show_state)
        self.rating.currentIndexChanged.connect(self._show_state)
        column.addLayout(form)
        column.addSpacing(8)
        column.addWidget(heading("Look"))
        self.look = LookPanel(self.preview)
        self.look.look_changed.connect(self._on_look)
        inside = QWidget()
        box = QVBoxLayout(inside)
        box.setContentsMargins(0, 0, 8, 0)
        box.addWidget(self.look)
        box.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(inside)
        column.addWidget(scroll, 1)
        return side

    # --- opening --------------------------------------------------------------------

    def start(self, source: Path, creator: str = "") -> None:
        """Make a new wallpaper of the picture or video *source*. Raises :class:`CreationError`."""
        self._kind, _shape = creation.kind_of(source)
        self._folder = None
        name = "".join(c for c in source.stem if c.isprintable())[: creation.MAX_TEXT].strip()
        self._open(source, Creation("", name, "", self._kind, "", creator))

    def edit(self, folder: Path) -> None:
        """Change the wallpaper in *folder*. Raises :class:`CreationError`."""
        made = creation.read(folder)
        self._folder, self._kind = folder, made.type
        self._open(folder / made.file, made)

    def _open(self, source: Path, made: Creation) -> None:
        self._end_play()
        self._source, self._image = source, None
        self.name.setText(made.name)
        self.name.setCursorPosition(0)
        self.creator.setText(made.creator)
        self.tags.setText(", ".join(made.tags))
        # Nothing is chosen for a new one: somebody has to decide that.
        self.rating.setCurrentIndex(self.rating.findText(made.age_rating) if made.age_rating else -1)
        self.look.show_look(source, self._kind, made.look)
        self.look.set_engine(self._engine)
        self._before = self._now() if self._folder else None
        self.preview.show_text("Looking at it…")
        self._run(lambda stop: load_media(source, self._kind, stop), self._on_loaded, "Looking at it…", self._on_unreadable)

    def _on_loaded(self, loaded: tuple[Image, tuple[int, int]]) -> None:
        self._image, size = loaded
        self._size = QSize(*size)
        small = self._image.convert("RGB")
        data = small.tobytes()
        # It gets its colours where it's drawn.
        self.preview.show_image(
            QImage(data, small.width, small.height, 3 * small.width, QImage.Format.Format_RGB888).copy())
        self._show_sizes()
        self.look.set_engine(self._engine)
        self.preview.setFocus()

    def _on_unreadable(self, why: str) -> None:
        if why:
            say(self, "Can't Use This", why)
        self._before = self._now()  # there is nothing to lose
        self.closed.emit()

    def set_engine(self, engine: dict[str, Any]) -> None:
        """Only offer what the engine in use can do."""
        if engine != self._engine:
            self._engine = engine
            self.look.set_engine(engine)

    def set_monitors(self, names: list[str], chosen: str) -> None:
        self.monitor.set_monitors(names)
        self.monitor.choose(chosen)
        self._show_sizes()

    # --- what is shown --------------------------------------------------------------

    def _screen(self) -> QSize:
        rect = monitors.layout().monitors.get(self.monitor.monitor())
        return rect.size() if rect else QSize(1920, 1080)

    def _show_sizes(self) -> None:
        self.preview.set_sizes(self._size, self._screen())

    def _on_look(self) -> None:
        if self._play:
            self._play.show(self._display())
        self._show_state()

    def _display(self) -> dict[str, Any]:
        return creation.display_of(self.look.look())

    def _tags(self) -> list[str]:
        return list(dict.fromkeys(tag.strip() for tag in self.tags.text().split(",") if tag.strip()))

    def _now(self) -> tuple[Any, ...]:
        return (self.name.text().strip(), self.creator.text().strip(), self._tags(), self.rating.currentText(),
                self.look.look())

    def is_changed(self) -> bool:
        """Whether something would be lost."""
        self.look.flush()
        return self._before != self._now()

    def _missing(self) -> str:
        if not self.name.text().strip():
            return "Give it a name to save it."
        if self.rating.currentIndex() < 0:
            return "Choose an age rating to save it."
        tags = self._tags()
        if len(tags) > creation.MAX_TAGS:
            return f"There can be {creation.MAX_TAGS} tags at most."
        if any(len(tag) > creation.MAX_TAG for tag in tags):
            return f"A tag can have {creation.MAX_TAG} letters at most."
        return ""

    def _show_state(self) -> None:
        busy, missing, changed = self._job is not None, self._missing(), self._before != self._now()
        self._title.setText(self.name.text().strip() or "Untitled")
        self._work.setEnabled(not busy or self._image is None)
        self.play.setEnabled(not busy)
        self.state.setText("• not saved yet" if self._folder is None else "• changed" if changed else "")
        look.text(self.state, "warning", 12)
        if not busy:
            self.hint.setText(missing)
            look.text(self.hint, "warning", 12)
        for button in (self.export, self.apply):
            button.setEnabled(not busy and not missing)
        self.save_button.setEnabled(not busy and not missing and changed)

    # --- slow work ------------------------------------------------------------------

    def _run(
        self, work: Callable[[creations.Stop], Any], done: Callable[[Any], None], text: str,
        failed: Callable[[str], None] | None = None,
    ) -> None:
        job = self._job = Job(work)

        def _finish(result: Any, then: Callable[[Any], None]) -> None:
            if self._job is not job:
                return
            self._job = None
            self.give_up.hide()
            self._show_state()
            then(result)

        job.done.connect(lambda result: _finish(result, done))
        job.failed.connect(lambda why: _finish(why, failed or (lambda w: w and say(self, "That Didn't Work", w))))
        self._show_state()
        self.hint.setText(text)
        look.text(self.hint, "muted", 12)
        self.give_up.setEnabled(True)
        self.give_up.show()
        job.start()

    def _give_up(self) -> None:
        if self._job:
            self.give_up.setEnabled(False)
            self._job.stop()

    # --- saving ---------------------------------------------------------------------

    def save(self, then: Callable[[], None] | None = None) -> None:
        """Save it in the background, and do *then* afterwards."""
        self.look.flush()
        if self._job or self._missing() or self._image is None:
            return
        if self._before == self._now():
            if then:
                then()
            return
        name, creator, tags, rating, chosen = now = self._now()
        made = Creation("", name, rating, self._kind, "", creator, tags, "", chosen)
        image, display, folder, source = self._image, self.look.display(), self._folder, self._source

        def _work(stop: creations.Stop) -> Path:
            picture = thumbnail_of(image, display)
            return creations.save(folder, made, picture) if folder else creations.save_new(made, source, picture, stop)

        def _done(path: Path) -> None:
            self._folder, self._before = path, now
            # From now on its own copy counts: the original may be moved or deleted.
            self._source = path / creation.read(path).file
            self._show_state()
            self.hint.setText("Saved to your Library")
            look.text(self.hint, "good", 12)
            self.saved.emit(str(path))
            if then:
                then()

        self._run(_work, _done, "Saving…")

    def _apply(self) -> None:
        if not self.monitor.monitor():
            say(self, "No Monitor", "No monitor was found to show it on.")
            return
        self.save(lambda: self.apply_wanted.emit(str(self._folder), self.monitor.monitor()))

    def _export(self) -> None:
        self.save(lambda: self.export_to(self._folder))

    def export_to(self, folder: Path) -> None:
        """Ask where to, and make one file of the wallpaper in *folder*."""
        target = ask_where(self, folder)
        if target:
            self._run(
                lambda stop: creations.export(folder, target, stop),
                lambda _none: say(self, "Exported", f"Saved as {target}", QMessageBox.Icon.Information), "Exporting…",
            )

    # --- playing --------------------------------------------------------------------

    def _on_play(self) -> None:
        if self._play:
            self._end_play()
            return
        engine = discovery.find_lwe_binary()
        if not engine:
            say(self, "Engine Missing", ENGINE_MISSING)
            return
        self.look.flush()
        known, screen, display = self._engine.get("options", ()), self._screen(), self._display()
        command = [str(engine), "--window", f"0x0x{_WINDOW_WIDTH}x{_WINDOW_WIDTH * screen.height() // screen.width()}"]
        if "--window-title" in known:
            command.append(f"--window-title={self.name.text().strip() or 'Untitled'}")
        if "--display" in known:
            command += ["--display", json.dumps(display)]
        has_control = "set-display" in self._engine.get("commands", ())
        try:
            self._play = _Play([*command, str(self._source)], display, has_control, self._on_play_ended)
        except OSError as exc:
            say(self, "It Can't Be Played", str(exc))
            return
        self.play.setText("■ Stop")

    def _on_play_ended(self) -> None:
        if self._play and self.sender() in (None, self._play.run):
            self._play.over()
            self._play = None
            self.play.setText("▶ Play It")

    def _end_play(self) -> None:
        play, self._play = self._play, None
        if play:
            play.end()
        self.play.setText("▶ Play It")

    # --- leaving --------------------------------------------------------------------

    def leave(self) -> None:
        """Back to the list, but not without asking if something would be lost."""
        if self._job:
            self._give_up()
            if self._image is not None:
                return  # it's just being saved or exported
        elif self.is_changed():
            can_save = not self._missing()
            text = "" if can_save else f"\n\n{self._missing()}"
            answers = ("Save", "Discard", "Keep Editing") if can_save else ("Discard", "Keep Editing")
            answer = ask(self, "Not Saved", f"“{self.name.text().strip() or 'Untitled'}” has unsaved changes.{text}", *answers)
            if answer == "Keep Editing":
                return
            if answer == "Save":
                self.save(self._close)
                return
        self._close()

    def _close(self) -> None:
        self._end_play()
        self._image = None
        self._before = self._now()
        self.closed.emit()

    def stop(self) -> None:
        """Mural is being closed or hidden."""
        self._end_play()


def ask_where(parent: QWidget, folder: Path) -> Path | None:
    """Where to export the wallpaper in *folder* to."""
    name = "".join("-" if c in '/\\:' else c for c in creation.read(folder).name).lstrip(".- ")[:80] or "Wallpaper"
    ending = creations.ENDING
    path, _ = QFileDialog.getSaveFileName(
        parent, "Export", str(Path.home() / f"{name}{ending}"), f"Wallpapers made with Mural (*{ending})")
    if not path:
        return None
    target = Path(path if path.endswith(ending) else path + ending)
    if str(target) != path and target.exists():
        if ask(parent, "Export", f"Replace {target.name}?", "Replace", "Cancel") != "Replace":
            return None
    return target
