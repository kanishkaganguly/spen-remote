"""X11 monitor discovery and stylus-to-monitor/region coordinate mapping."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

# Matches lines from `xrandr --listmonitors`, e.g.:
#  0: +*DP-0 2560/700x1440/390+1920+0  DP-0
_MONITOR_RE = re.compile(
    r"^\s*\d+:\s+(?P<flags>[+*]*)(?P<id>\S+)\s+"
    r"(?P<w>\d+)(?:/\d+)?x(?P<h>\d+)(?:/\d+)?\+(?P<x>-?\d+)\+(?P<y>-?\d+)\s+"
    r"(?P<name>\S+)\s*$"
)


@dataclass
class Monitor:
    name: str
    width: int
    height: int
    x: int
    y: int
    primary: bool = False

    def to_dict(self) -> Dict[str, object]:
        d = asdict(self)
        d["aspect"] = round(self.width / self.height, 6) if self.height else 1.777778
        return d


@dataclass
class MappingState:
    monitor: str  # monitor name or "all"
    scale: float = 1.0  # 0.25 .. 1.0 (precision/writing zone)
    center_x: float = 0.5  # 0.0 .. 1.0 within selected monitor
    center_y: float = 0.5  # 0.0 .. 1.0 within selected monitor
    target_width: int = 1920
    target_height: int = 1080

    @property
    def aspect(self) -> float:
        return self.target_width / self.target_height if self.target_height else 16 / 9

    def to_dict(self) -> Dict[str, object]:
        return {
            "monitor": self.monitor,
            "scale": round(self.scale, 4),
            "center_x": round(self.center_x, 4),
            "center_y": round(self.center_y, 4),
            "target_width": self.target_width,
            "target_height": self.target_height,
            "aspect": round(self.aspect, 6),
        }


class DisplayMapper:
    """Discovers X11 monitors and applies Coordinate Transformation Matrices."""

    def __init__(self, device_name: str = "SPen-Remote") -> None:
        self.device_name = device_name
        self._has_x11 = bool(
            os.environ.get("DISPLAY")
            and shutil.which("xrandr")
            and shutil.which("xinput")
        )
        self.monitors: List[Monitor] = []
        self.total_width: int = 1920
        self.total_height: int = 1080
        self.state = MappingState(monitor="all")
        self.refresh_monitors()

    @property
    def has_x11(self) -> bool:
        return self._has_x11

    def refresh_monitors(self) -> List[Monitor]:
        if not self._has_x11:
            self.monitors = []
            return self.monitors

        try:
            out = subprocess.check_output(
                ["xrandr", "--listmonitors"], text=True, timeout=3
            )
        except Exception as exc:
            log.warning("xrandr --listmonitors failed: %s", exc)
            return self.monitors

        parsed: List[Monitor] = []
        for line in out.splitlines():
            m = _MONITOR_RE.match(line)
            if not m:
                continue
            parsed.append(
                Monitor(
                    name=m.group("name"),
                    width=int(m.group("w")),
                    height=int(m.group("h")),
                    x=int(m.group("x")),
                    y=int(m.group("y")),
                    primary="*" in m.group("flags"),
                )
            )

        if parsed:
            self.monitors = parsed
            self.total_width = max(mon.x + mon.width for mon in parsed)
            self.total_height = max(mon.y + mon.height for mon in parsed)
        return self.monitors

    def default_monitor_name(self) -> str:
        for mon in self.monitors:
            if mon.primary:
                return mon.name
        if self.monitors:
            return self.monitors[0].name
        return "all"

    def _find_xinput_ids(self) -> List[Tuple[str, str]]:
        """Find all pointer slave devices belonging to our virtual tablet."""
        if not self._has_x11:
            return []
        try:
            out = subprocess.check_output(
                ["xinput", "list", "--short"], text=True, timeout=3
            )
        except Exception as exc:
            log.warning("xinput list failed: %s", exc)
            return []

        results: List[Tuple[str, str]] = []
        for line in out.splitlines():
            if self.device_name in line and "pointer" in line and "Keys" not in line:
                id_match = re.search(r"id=(\d+)", line)
                if id_match:
                    dev_id = id_match.group(1)
                    label = line.split("id=")[0].strip(" ↳⎜⎡⎣")
                    results.append((dev_id, label))
        return results

    def apply_mapping(
        self,
        monitor: Optional[str] = None,
        scale: Optional[float] = None,
        center_x: Optional[float] = None,
        center_y: Optional[float] = None,
    ) -> MappingState:
        """Map both stylus and eraser to a monitor (or 'all') and optional zoomed region."""
        self.refresh_monitors()

        mon_name = monitor if monitor is not None else self.state.monitor
        sc = max(0.25, min(1.0, float(scale if scale is not None else self.state.scale)))
        cx = max(0.0, min(1.0, float(center_x if center_x is not None else self.state.center_x)))
        cy = max(0.0, min(1.0, float(center_y if center_y is not None else self.state.center_y)))

        base_x, base_y, base_w, base_h = 0, 0, self.total_width, self.total_height
        chosen_name = "all"

        if mon_name != "all":
            for m in self.monitors:
                if m.name == mon_name:
                    base_x, base_y, base_w, base_h = m.x, m.y, m.width, m.height
                    chosen_name = m.name
                    break
            else:
                # Requested monitor not found; fall back to primary or all
                fallback = self.default_monitor_name()
                if fallback != "all":
                    for m in self.monitors:
                        if m.name == fallback:
                            base_x, base_y, base_w, base_h = m.x, m.y, m.width, m.height
                            chosen_name = m.name
                            break

        rw = base_w * sc
        rh = base_h * sc
        rx = base_x + max(0.0, min(base_w - rw, cx * base_w - rw / 2.0))
        ry = base_y + max(0.0, min(base_h - rh, cy * base_h - rh / 2.0))

        self.state = MappingState(
            monitor=chosen_name,
            scale=sc,
            center_x=cx,
            center_y=cy,
            target_width=max(1, int(round(rw))),
            target_height=max(1, int(round(rh))),
        )

        if not self._has_x11 or self.total_width <= 0 or self.total_height <= 0:
            return self.state

        c0 = rw / self.total_width
        c2 = rx / self.total_width
        c4 = rh / self.total_height
        c5 = ry / self.total_height
        matrix = [
            f"{c0:.8f}", "0", f"{c2:.8f}",
            "0", f"{c4:.8f}", f"{c5:.8f}",
            "0", "0", "1",
        ]

        dev_ids = self._find_xinput_ids()
        if not dev_ids:
            log.warning("No xinput pointer devices found yet for %s", self.device_name)
        for dev_id, label in dev_ids:
            try:
                subprocess.run(
                    [
                        "xinput",
                        "set-prop",
                        dev_id,
                        "Coordinate Transformation Matrix",
                        *matrix,
                    ],
                    check=True,
                    capture_output=True,
                    timeout=3,
                )
                log.info(
                    "Mapped %s (id=%s) -> %s (scale=%.0f%%, %dx%d)",
                    label,
                    dev_id,
                    chosen_name,
                    sc * 100,
                    self.state.target_width,
                    self.state.target_height,
                )
            except Exception as exc:
                log.warning("Failed to set matrix on %s (id=%s): %s", label, dev_id, exc)

        return self.state

    def info_payload(self) -> Dict[str, object]:
        return {
            "has_x11": self._has_x11,
            "monitors": [m.to_dict() for m in self.monitors],
            "total_width": self.total_width,
            "total_height": self.total_height,
            "mapping": self.state.to_dict(),
        }
