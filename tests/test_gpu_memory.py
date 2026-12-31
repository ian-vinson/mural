# tests/test_gpu_memory.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""Free graphics memory, and stopping the wallpapers when it is low."""

from __future__ import annotations

from mural.core import service
from mural.core.service import MuralCoreService
from mural.utils import gpu_monitor


def _card(root, name, total, used):
    device = root / name / "device"
    device.mkdir(parents=True)
    (device / "mem_info_vram_total").write_text(f"{total << 20}\n")
    (device / "mem_info_vram_used").write_text(f"{used << 20}\n")


def test_memory_from_the_amd_driver(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu_monitor, "_CARDS", tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))  # no other tool
    assert gpu_monitor.get_gpu_memory() is None
    _card(tmp_path, "card0", 512, 100)  # the processor's own
    _card(tmp_path, "card1", 16000, 15900)
    (tmp_path / "card1-DP-1").mkdir()
    memory = gpu_monitor.get_gpu_memory()
    assert (memory.total_mb, memory.free_mb, memory.vendor) == (16000, 100, "amd")


def test_low_memory_does_not_make_wallpapers_come_and_go(monkeypatch):
    settings = {"pause_on_vram_exhausted": True, "vram_threshold_mb": 256}
    monkeypatch.setattr(service, "_cfg", settings)
    core = MuralCoreService.__new__(MuralCoreService)
    core._pause_reasons, core._vram_at_stop, core._vram_freed, done = set(), 0, None, []
    core._stand_still = lambda how: done.append(how)
    core._apply_all = lambda: done.append("start")

    def check(free):
        monkeypatch.setattr(service, "get_gpu_memory", lambda: gpu_monitor.GpuMemory(8000, 8000 - free, free, "amd"))
        core._check_vram_pause()
        return done

    assert check(3000) == []
    assert check(100) == ["stop"]
    # 900 are free, but 800 of them only because the wallpapers stopped.
    assert check(900) == check(950) == ["stop"]
    assert check(2000) == ["stop", "start"]  # the game was closed
    check(100)
    settings["pause_on_vram_exhausted"] = False
    assert check(100) == ["stop", "start", "stop", "start"]
