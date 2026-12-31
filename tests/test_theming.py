# tests/test_theming.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Other programs that match the wallpaper: lights, borders, terminals and Waybar."""

from __future__ import annotations

import json
import runpy
import socket
import struct
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from mural.core import theming
from mural.core.theming import Theming
from mural.utils import hyprland, matugen, openrgb, palette, thumbnail_gen, tools
from mural.utils.tools import ToolError

RED, BLUE, GREEN, YELLOW = (200, 30, 30), (20, 40, 220), (30, 170, 60), (240, 200, 40)


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    monkeypatch.setattr(theming, "PALETTE_FILE", tmp_path / "cache/current_palette.json")
    monkeypatch.setattr(palette, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(thumbnail_gen, "_CACHE_DIR", tmp_path / "cache/thumbnails")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    monkeypatch.setattr(openrgb, "OPENRGB_PORT", 1)  # nobody listens there


def _wallpaper(folder: Path, name: str, main, second, preview="preview.jpg") -> str:
    path = folder / name
    path.mkdir(parents=True)
    image = Image.new("RGB", (100, 100), main)
    image.paste(second, (0, 70, 100, 100))
    more = {"save_all": True, "append_images": [Image.new("RGB", (100, 100), YELLOW)]} if preview[-3:] == "gif" else {}
    image.save(path / preview, **more)
    (path / "project.json").write_text(json.dumps({"preview": preview, "title": f"{name} & <co>"}))
    return str(path)


def _near(colour: str, expected) -> bool:
    return all(abs(a - b) < 14 for a, b in zip(bytes.fromhex(colour[1:]), expected, strict=True))


# --- colours --------------------------------------------------------------------

def test_colours_come_from_the_picture_in_the_folder(tmp_path):
    colours = palette.palette_of(_wallpaper(tmp_path, "one", RED, BLUE))
    assert _near(colours[0], RED) and _near(palette.pick(colours, "secondary"), BLUE)


def test_no_black_that_is_not_there(tmp_path):
    Image.new("RGB", (50, 50), RED).save(tmp_path / "plain.png")
    assert palette.extract_palette(str(tmp_path / "plain.png")) == ["#c81e1e"]


def test_one_colour(tmp_path):
    assert palette.pick(["#000000", "#102030"], "average") == "#081018"
    assert palette.pick(["#000000", "#102030"], "tertiary") == "#102030"


def test_wallpaper_without_a_picture(tmp_path):
    video = tmp_path / "cat.mp4"
    video.write_bytes(b"x")
    with pytest.raises(ToolError, match="no picture"):
        palette.palette_of(str(video))
    made = thumbnail_gen.thumbnail_cache_path(str(video))
    made.parent.mkdir(parents=True)
    Image.new("RGB", (50, 50), GREEN).save(made)
    assert _near(palette.palette_of(str(video))[0], GREEN)


def test_animations_become_one_image(tmp_path):
    folder = _wallpaper(tmp_path, "moving", RED, BLUE, "preview.gif")
    copy = palette.still(palette.picture_of(folder))
    with Image.open(copy) as image:
        assert copy.suffix == ".png" and image.getpixel((5, 5)) == RED
    assert palette.still(copy) == copy


# --- lights -----------------------------------------------------------------------

def _text(value: str) -> bytes:
    raw = value.encode() + b"\0"
    return struct.pack("<H", len(raw)) + raw


def _device(lights: int, version: int) -> bytes:
    """A device as OpenRGB's documentation describes it."""
    mode = _text("Rainbow") + struct.pack("<iI", 7, 1) + struct.pack("<2I", 1, 9)
    mode += struct.pack("<2I", 0, 100) if version >= 3 else b""
    mode += struct.pack("<3I", 1, 1, 5) + (struct.pack("<I", 50) if version >= 3 else b"")
    mode += struct.pack("<2I", 0, 2) + struct.pack("<H", 1) + bytes(4)
    matrix = struct.pack("<2I", 2, 3) + struct.pack("<6I", *range(6))
    zone = _text("Keys") + struct.pack("<i3I", 2, 0, lights, lights) + struct.pack("<H", len(matrix)) + matrix
    body = struct.pack("<i", 5) + _text("Kéyboard")
    body += _text("Vendor") if version >= 1 else b""
    body += b"".join(map(_text, ("About it", "1.0", "serial", "HID: /dev/hidraw0")))
    body += struct.pack("<Hi", 2, 1) + mode * 2 + struct.pack("<H", 1) + zone
    body += struct.pack("<H", lights) + b"".join(_text(f"Key {i}") + struct.pack("<I", i) for i in range(lights))
    body += struct.pack("<H", lights) + bytes(4 * lights)
    return struct.pack("<I", 4 + len(body)) + body


class PretendOpenRGB:
    """An SDK server without hardware."""

    def __init__(self, lights, version=5):
        self.lights, self.version = lights, version
        self.colours: dict[int, set[bytes]] = {}
        self.modes: list[int] = []
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                client, _ = self._server.accept()
            except OSError:
                return
            with client, client.makefile("rb") as stream:
                while len(head := stream.read(16)) == 16:
                    _, device, packet, size = struct.unpack("<4sIII", head)
                    self._answer(client, device, packet, stream.read(size))

    def _answer(self, client, device, packet, data):
        def send(what, content):
            client.sendall(b"ORGB" + struct.pack("<III", device, what, len(content)) + content)

        if packet == 40:
            send(40, struct.pack("<I", self.version))
        elif packet == 0:
            send(100, b"")  # the list of devices has changed: may come at any time
            send(0, struct.pack("<I", len(self.lights)))
        elif packet == 1:
            asked = struct.unpack("<I", data)[0] if data else 0
            assert asked <= self.version
            send(1, _device(self.lights[device], asked))
        elif packet == 1100:
            self.modes.append(device)
        elif packet == 1050:
            size, count = struct.unpack_from("<IH", data)
            assert size == len(data) and count == self.lights[device]
            self.colours[device] = {data[6 + 4 * i:10 + 4 * i] for i in range(count)}

    def close(self):
        self._server.close()


def _until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        time.sleep(0.01)
    assert check()


@pytest.mark.parametrize("version", [1, 2, 3, 5])
def test_every_light_gets_the_colour(monkeypatch, version):
    server = PretendOpenRGB([6, 0, 104], version)
    monkeypatch.setattr(openrgb, "OPENRGB_PORT", server.port)
    assert openrgb.is_available() and openrgb.set_color_from_hex("#c81e28") == 2
    _until(lambda: server.colours == {0: {b"\xc8\x1e\x28\0"}, 2: {b"\xc8\x1e\x28\0"}})
    assert server.modes == [0, 2]
    server.close()


def test_lights_say_what_is_wrong(monkeypatch):
    with pytest.raises(ToolError, match="isn't running"):
        openrgb.set_all_devices_color(1, 2, 3)
    server = PretendOpenRGB([])
    monkeypatch.setattr(openrgb, "OPENRGB_PORT", server.port)
    with pytest.raises(ToolError, match="found no lights"):
        openrgb.set_all_devices_color(1, 2, 3)
    server.close()


# --- borders ------------------------------------------------------------------------

class PretendHyprland:
    def __init__(self, folder: Path, name: str, answers):
        self.heard: list[str] = []
        path = folder / "hypr" / name / ".socket.sock"
        path.parent.mkdir(parents=True)
        self._server = socket.socket(socket.AF_UNIX)
        self._server.bind(str(path))
        self._server.listen()
        self._answers = answers
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                client, _ = self._server.accept()
            except OSError:
                return
            with client:
                if text := client.recv(4096).decode():
                    self.heard.append(text)
                    client.sendall(self._answers(text).encode())

    def close(self):
        # Closing alone doesn't wake a thread that waits in accept(): it would answer once more.
        self._server.shutdown(socket.SHUT_RDWR)
        self._server.close()


@pytest.fixture
def runtime(monkeypatch):
    # The path of a socket can't be long.
    import tempfile
    with tempfile.TemporaryDirectory(prefix="m") as folder:
        monkeypatch.setenv("XDG_RUNTIME_DIR", folder)
        yield Path(folder)


def test_borders_in_new_and_old_hyprland(runtime):
    PretendHyprland(runtime, "ended", None).close()  # leaves its socket behind
    new = PretendHyprland(runtime, "new", lambda text: "ok" if text.startswith("eval ") else "unknown request")
    hyprland.set_borders("#c81e1e", "#1428dc")
    assert new.heard == ['eval hl.config({ general = { col = { active_border = "rgba(c81e1eff)", '
                         'inactive_border = "rgba(1428dc88)" } } })']
    new.close()
    old = PretendHyprland(runtime, "old", lambda text: "ok" if text.startswith("keyword ") else "unknown request")
    hyprland.set_borders("#c81e1e", "#1428dc")
    assert old.heard[1:] == ["keyword general:col.active_border rgba(c81e1eff)",
                             "keyword general:col.inactive_border rgba(1428dc88)"]
    old.close()


def test_borders_say_what_is_wrong(runtime):
    with pytest.raises(ToolError, match="isn't running"):
        hyprland.set_borders("#c81e1e")
    server = PretendHyprland(runtime, "one", lambda _text: "config option doesn't exist")
    with pytest.raises(ToolError, match="refused the colour: config option"):
        hyprland.set_borders("#c81e1e")
    server.close()


# --- pywal and matugen ------------------------------------------------------------------

def _program(tmp_path, name, script):
    file = tmp_path / "bin" / name
    file.parent.mkdir(exist_ok=True)
    file.write_text(f"#!/bin/sh\n{script}\n")
    file.chmod(0o755)
    return tmp_path / f"{name}.log"


def test_pywal(tmp_path, monkeypatch):
    picture = palette.picture_of(_wallpaper(tmp_path, "one", RED, BLUE, "preview.gif"))
    with pytest.raises(ToolError, match="isn't installed"):
        palette.apply_pywal(picture)
    log = _program(tmp_path, "wal", f'echo "$@" >> {tmp_path}/wal.log')
    palette.apply_pywal(picture)
    assert log.read_text().split()[:4] == ["--backend", "wal", "-i", str(palette.still(picture))]
    assert log.read_text().split()[-1] == "-n"  # the wallpaper is Mural's
    _program(tmp_path, "wal", 'printf "\\033[31merror: Imagemagick not found\\033[0m\\nerror: Try another backend\\n"; exit 1')
    with pytest.raises(ToolError, match="^wal failed: error: Imagemagick not found$"):
        palette.apply_pywal(picture)


def test_programs_of_the_user_are_found(tmp_path):
    (tmp_path / "home/.local/bin").mkdir(parents=True)
    program = tmp_path / "home/.local/bin/wal"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    assert tools.find("wal") == str(program)


def test_a_program_that_hangs(tmp_path):
    _program(tmp_path, "slow", "while :; do :; done")
    with pytest.raises(ToolError, match="took too long"):
        tools.run([str(tmp_path / "bin/slow")], timeout=0.3)


def test_matugen(tmp_path):
    picture = palette.picture_of(_wallpaper(tmp_path, "one", RED, BLUE))
    with pytest.raises(ToolError, match="isn't installed"):
        matugen.apply_matugen(picture)
    log = _program(tmp_path, "matugen", f'echo "$@" >> {tmp_path}/matugen.log')
    with pytest.raises(ToolError, match="no templates"):
        matugen.apply_matugen(picture)
    (tmp_path / "config/matugen").mkdir(parents=True)
    (tmp_path / "config/matugen/config.toml").write_text("")
    matugen.apply_matugen(picture)
    assert log.read_text() == f"image {picture} --source-color-index 0\n"
    # Before version 4
    _program(tmp_path, "matugen", 'for a; do [ "$a" = --source-color-index ] && '
                                  "{ echo \"error: unexpected argument '--source-color-index' found\"; exit 2; }; done\n"
                                  f'echo "$@" > {tmp_path}/old.log')
    matugen.apply_matugen(picture)
    assert (tmp_path / "old.log").read_text() == f"image {picture}\n"


# --- all of them ------------------------------------------------------------------------

def _waybar(capsys) -> dict:
    module = runpy.run_path(str(Path(theming.__file__).parent.parent / "waybar/mural-waybar.py"))
    module["main"].__globals__["PALETTE_FILE"] = theming.PALETTE_FILE
    module["main"]()
    return json.loads(capsys.readouterr().out)


def test_waybar_follows_every_change(tmp_path, capsys):
    theme = Theming({}.get)
    assert _waybar(capsys)["text"] == ""
    for name, colour in (("one", RED), ("two", GREEN)):
        theme.changed(_wallpaper(tmp_path, name, colour, BLUE), main_monitor=True)
        _until(lambda n=name: theming.PALETTE_FILE.exists() and n in theming.PALETTE_FILE.read_text())
        assert _near(json.loads(theming.PALETTE_FILE.read_text())["colors"][0], colour)
        text = _waybar(capsys)
        assert f"{name} &amp; &lt;co&gt;" in text["text"] and f"{name} &amp; &lt;co&gt;" in text["tooltip"]


@pytest.mark.parametrize(("settings", "main", "other"), [
    ({}, {"palette"}, set()),
    ({"pywal_source": "primary", "matugen_sync": True, "hyprland_sync": True, "openrgb_sync": True},
     {"palette", "pywal", "matugen", "hyprland", "openrgb"}, {"openrgb"}),
    ({"pywal_source": "last"}, {"palette", "pywal"}, {"pywal"}),
])
def test_who_follows_which_monitor(settings, main, other):
    theme = Theming(settings.get)
    assert {tool for tool in theming.SETTINGS if theme.wants(tool, True)} == main
    assert {tool for tool in theming.SETTINGS if theme.wants(tool, False)} == other


def test_the_last_change_wins(tmp_path):
    log = _program(tmp_path, "wal", f'echo "$4" >> {tmp_path}/wal.log; read x < {tmp_path}/go')
    import os
    os.mkfifo(tmp_path / "go")
    theme = Theming({"pywal_source": "last"}.get)
    folders = [_wallpaper(tmp_path, name, RED, BLUE) for name in ("one", "two", "three")]
    theme.changed(folders[0], main_monitor=False)
    _until(log.exists)
    theme.changed(folders[1], main_monitor=False)
    theme.changed(folders[2], main_monitor=False)
    for count in (1, 2):
        # the one before may still be holding the pipe, and would take this away from the next
        _until(lambda count=count: len(log.read_text().splitlines()) == count)
        with (tmp_path / "go").open("w") as go:
            go.write("\n")
    _until(lambda: not theme._busy)
    assert [Path(line).parent.name for line in log.read_text().splitlines()] == ["one", "three"]
    assert theme.status()["pywal"] == {"ok": True, "text": "The terminals match the wallpaper."}


def test_new_settings_show_at_once(tmp_path):
    settings = {"openrgb_sync": False}
    theme = Theming(settings.get)
    folder = _wallpaper(tmp_path, "one", RED, BLUE)
    theme.settings_changed(folder)
    assert not theme.status()
    settings["openrgb_sync"] = True
    theme.settings_changed(folder)
    _until(lambda: "openrgb" in theme.status())
    assert theme.status() == {"openrgb": {"ok": False, "text": "OpenRGB isn't running, or its SDK server is off."}}
    settings["openrgb_sync"] = False
    theme.settings_changed(folder)
    assert not theme.status()


# --- the engine's pictures ------------------------------------------------------------------

@pytest.mark.parametrize("works", [True, False])
def test_engine_that_never_ends(tmp_path, monkeypatch, works):
    Image.new("RGB", (64, 48), RED).save(tmp_path / "ready.jpg")
    monkeypatch.setenv("PATH", "/usr/bin")
    _program(tmp_path, "engine", (
        '[ $# -lt 2 ] && exit 1\n'
        f'echo $$ > {tmp_path}/pid; echo "$@" > {tmp_path}/said\n'
        'while [ "$1" != --screenshot ]; do shift; done\n'
        + (f'head -c 300 {tmp_path}/ready.jpg > "$2"; sleep 0.3; cp {tmp_path}/ready.jpg "$2"\n' if works else "")
        + "exec sleep 60"))
    out = tmp_path / "out/picture.jpg"
    started = time.monotonic()
    assert thumbnail_gen.take_picture(
        str(tmp_path / "bin/engine"), "/w", str(out), size=(1920, 1080), timeout=5 if works else 0.5) is works
    assert time.monotonic() - started < 4
    assert "--window 0x0x1920x1080" in (tmp_path / "said").read_text()
    assert not Path(f"/proc/{(tmp_path / 'pid').read_text().strip()}").exists()
    if works:
        with Image.open(out) as image:
            image.load()
            assert image.size == (64, 48)
