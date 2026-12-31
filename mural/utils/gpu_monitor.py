# mural/utils/gpu_monitor.py
# GPL v3 — see LICENSE
"""How much graphics memory is free, from the AMD driver, nvidia-smi or rocm-smi."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

_CARDS = Path("/sys/class/drm")
_MIB = 1024 * 1024


@dataclass
class GpuMemory:
    total_mb: int
    used_mb: int
    free_mb: int
    vendor: str


def _from_amd_driver() -> GpuMemory | None:
    """What the kernel says about the AMD card with the most memory: beside it, the processor's own is small."""
    found: list[GpuMemory] = []
    for file in _CARDS.glob("card*/device/mem_info_vram_total"):
        try:
            total = int(file.read_text()) // _MIB
            used = int(file.with_name("mem_info_vram_used").read_text()) // _MIB
        except (OSError, ValueError):
            continue
        if total > 0:
            found.append(GpuMemory(total, used, max(0, total - used), "amd"))
    return max(found, key=lambda card: card.total_mb, default=None)


def get_gpu_memory() -> GpuMemory | None:
    """Return VRAM stats, or None if nothing here can tell."""
    # NVIDIA
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.total,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            timeout=3,
            stderr=subprocess.DEVNULL,
        ).decode()
        parts = [p.strip() for p in out.strip().split(",")]
        if len(parts) == 3:
            return GpuMemory(
                total_mb=int(parts[0]),
                used_mb=int(parts[1]),
                free_mb=int(parts[2]),
                vendor="nvidia",
            )
    except Exception:
        pass

    if card := _from_amd_driver():
        return card

    # AMD via rocm-smi
    try:
        out = subprocess.check_output(
            ["rocm-smi", "--showmeminfo", "vram", "--json"],
            timeout=3,
            stderr=subprocess.DEVNULL,
        ).decode()
        import json
        data = json.loads(out)
        # rocm-smi JSON: {"card0": {"VRAM Total Memory (B)": ..., "VRAM Total Used Memory (B)": ...}}
        for card_data in data.values():
            total_b = int(card_data.get("VRAM Total Memory (B)", 0))
            used_b = int(card_data.get("VRAM Total Used Memory (B)", 0))
            if total_b > 0:
                total_mb = total_b // (1024 * 1024)
                used_mb = used_b // (1024 * 1024)
                return GpuMemory(
                    total_mb=total_mb,
                    used_mb=used_mb,
                    free_mb=max(0, total_mb - used_mb),
                    vendor="amd",
                )
    except Exception:
        pass

    return None

