"""Zero-dependency virtual Wacom-compatible stylus, eraser, and express keys via /dev/uinput."""

from __future__ import annotations

import fcntl
import logging
import os
import struct
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

log = logging.getLogger(__name__)

# Linux asm-generic/ioctl.h encoding
_IOC_NONE = 0
_IOC_WRITE = 1


def _ioc(direction: int, ioc_type: str, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord(ioc_type) << 8) | nr


def _io(ioc_type: str, nr: int) -> int:
    return _ioc(_IOC_NONE, ioc_type, nr, 0)


def _iow(ioc_type: str, nr: int, size: int) -> int:
    return _ioc(_IOC_WRITE, ioc_type, nr, size)


# Struct layouts matching <linux/uinput.h> and <linux/input.h>
_UINPUT_SETUP_STRUCT = struct.Struct("HHHH80sI")  # 92 bytes: input_id + name[80] + ff_effects_max
_UINPUT_ABS_SETUP_STRUCT = struct.Struct("H2x6i")  # 28 bytes: code + pad + input_absinfo
_INPUT_EVENT_STRUCT = struct.Struct("llHHi")  # 24 bytes (64-bit) or 16 bytes (32-bit)

UI_DEV_CREATE = _io("U", 1)
UI_DEV_DESTROY = _io("U", 2)
UI_DEV_SETUP = _iow("U", 3, _UINPUT_SETUP_STRUCT.size)
UI_ABS_SETUP = _iow("U", 4, _UINPUT_ABS_SETUP_STRUCT.size)
UI_SET_EVBIT = _iow("U", 100, 4)
UI_SET_KEYBIT = _iow("U", 101, 4)
UI_SET_ABSBIT = _iow("U", 103, 4)
UI_SET_PROPBIT = _iow("U", 110, 4)

# Event types (<linux/input-event-codes.h>)
EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03

SYN_REPORT = 0

# Bus & input properties
BUS_USB = 0x03
INPUT_PROP_POINTER = 0x00

# Stylus / tablet buttons
BTN_TOOL_PEN = 0x140
BTN_TOOL_RUBBER = 0x141
BTN_TOUCH = 0x14A
BTN_STYLUS = 0x14B
BTN_STYLUS2 = 0x14C

# Absolute axes
ABS_X = 0x00
ABS_Y = 0x01
ABS_PRESSURE = 0x18
ABS_DISTANCE = 0x19
ABS_TILT_X = 0x1A
ABS_TILT_Y = 0x1B

# Keyboard keycodes for Express Keys
KEY_ESC = 1
KEY_0 = 11
KEY_MINUS = 12
KEY_EQUAL = 13
KEY_BACKSPACE = 14
KEY_LEFTBRACE = 26
KEY_RIGHTBRACE = 27
KEY_ENTER = 28
KEY_LEFTCTRL = 29
KEY_S = 31
KEY_LEFTSHIFT = 42
KEY_Z = 44
KEY_LEFTALT = 56
KEY_SPACE = 57
KEY_DELETE = 111

# Tablet axis limits
MAX_X = 65535
MAX_Y = 65535
MAX_PRESSURE = 4095
MAX_DISTANCE = 255
MIN_TILT = -90
MAX_TILT = 90

# Wacom Intuos S USB IDs ensure X11 xf86-input-wacom creates dedicated
# "stylus" and "eraser" pointer slave devices with full pressure & tilt.
DEFAULT_VENDOR = 0x056A
DEFAULT_PRODUCT = 0x0374


@dataclass(frozen=True)
class AbsAxis:
    code: int
    minimum: int
    maximum: int
    resolution: int = 0
    fuzz: int = 0
    flat: int = 0


def _clamp(val: int, lo: int, hi: int) -> int:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


class _RawUInput:
    """Minimal pure-stdlib wrapper over /dev/uinput (requires Linux kernel >= 4.5)."""

    def __init__(
        self,
        name: str,
        keys: Sequence[int] = (),
        abs_axes: Sequence[AbsAxis] = (),
        input_props: Sequence[int] = (),
        bustype: int = BUS_USB,
        vendor: int = 0x0001,
        product: int = 0x0001,
        version: int = 1,
    ) -> None:
        self._fd: Optional[int] = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            if keys:
                fcntl.ioctl(self._fd, UI_SET_EVBIT, EV_KEY)
                for code in keys:
                    fcntl.ioctl(self._fd, UI_SET_KEYBIT, code)

            if abs_axes:
                fcntl.ioctl(self._fd, UI_SET_EVBIT, EV_ABS)
                for axis in abs_axes:
                    fcntl.ioctl(self._fd, UI_SET_ABSBIT, axis.code)
                    abs_setup = _UINPUT_ABS_SETUP_STRUCT.pack(
                        axis.code,
                        0,
                        axis.minimum,
                        axis.maximum,
                        axis.fuzz,
                        axis.flat,
                        axis.resolution,
                    )
                    fcntl.ioctl(self._fd, UI_ABS_SETUP, abs_setup)

            for prop in input_props:
                fcntl.ioctl(self._fd, UI_SET_PROPBIT, prop)

            encoded_name = name.encode("utf-8")[:79]
            dev_setup = _UINPUT_SETUP_STRUCT.pack(
                bustype,
                vendor,
                product,
                version,
                encoded_name,
                0,
            )
            fcntl.ioctl(self._fd, UI_DEV_SETUP, dev_setup)
            fcntl.ioctl(self._fd, UI_DEV_CREATE)
        except Exception:
            self.close()
            raise

    def emit_batch(self, events: Iterable[Tuple[int, int, int]]) -> None:
        """Write a batch of (type, code, value) events plus SYN_REPORT in one syscall."""
        if self._fd is None:
            return
        pack = _INPUT_EVENT_STRUCT.pack
        buf = bytearray()
        for ev_type, code, value in events:
            buf.extend(pack(0, 0, ev_type, code, value))
        buf.extend(pack(0, 0, EV_SYN, SYN_REPORT, 0))
        os.write(self._fd, buf)

    def close(self) -> None:
        if self._fd is not None:
            fd = self._fd
            self._fd = None
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


class VirtualStylus:
    """Emulates a pressure- and tilt-sensitive graphics tablet stylus + eraser."""

    def __init__(
        self,
        name: str = "SPen-Remote",
        vendor: int = DEFAULT_VENDOR,
        product: int = DEFAULT_PRODUCT,
    ) -> None:
        self.name = name
        self._ui = _RawUInput(
            name=name,
            keys=(
                BTN_TOOL_PEN,
                BTN_TOOL_RUBBER,
                BTN_TOUCH,
                BTN_STYLUS,
                BTN_STYLUS2,
            ),
            abs_axes=(
                AbsAxis(ABS_X, 0, MAX_X, resolution=400),
                AbsAxis(ABS_Y, 0, MAX_Y, resolution=400),
                AbsAxis(ABS_PRESSURE, 0, MAX_PRESSURE, resolution=0),
                AbsAxis(ABS_DISTANCE, 0, MAX_DISTANCE, resolution=0),
                AbsAxis(ABS_TILT_X, MIN_TILT, MAX_TILT, resolution=57),
                AbsAxis(ABS_TILT_Y, MIN_TILT, MAX_TILT, resolution=57),
            ),
            input_props=(INPUT_PROP_POINTER,),
            bustype=BUS_USB,
            vendor=vendor,
            product=product,
        )
        self._in_proximity = False
        self._active_tool = BTN_TOOL_PEN
        self._in_contact = False
        self._btn1 = False
        self._btn2 = False

    def update(
        self,
        x: int,
        y: int,
        pressure: int,
        distance: int,
        tilt_x: int,
        tilt_y: int,
        in_contact: bool,
        eraser: bool,
        btn1: bool,
        btn2: bool,
    ) -> None:
        """Emit a single stylus frame."""
        desired_tool = BTN_TOOL_RUBBER if eraser else BTN_TOOL_PEN

        # Cleanly leave proximity before switching tools so Wacom/libinput
        # never sees PEN and RUBBER active at the same time.
        if self._in_proximity and desired_tool != self._active_tool:
            self.leave()

        batch: List[Tuple[int, int, int]] = []

        if not self._in_proximity:
            batch.append((EV_KEY, desired_tool, 1))
            self._in_proximity = True
            self._active_tool = desired_tool

        cx = _clamp(x, 0, MAX_X)
        cy = _clamp(y, 0, MAX_Y)
        cp = _clamp(pressure, 0, MAX_PRESSURE) if in_contact else 0
        cd = 0 if in_contact else _clamp(distance, 0, MAX_DISTANCE)
        ctx = _clamp(tilt_x, MIN_TILT, MAX_TILT)
        cty = _clamp(tilt_y, MIN_TILT, MAX_TILT)

        batch.extend(
            (
                (EV_ABS, ABS_X, cx),
                (EV_ABS, ABS_Y, cy),
                (EV_ABS, ABS_PRESSURE, cp),
                (EV_ABS, ABS_DISTANCE, cd),
                (EV_ABS, ABS_TILT_X, ctx),
                (EV_ABS, ABS_TILT_Y, cty),
            )
        )

        if in_contact != self._in_contact:
            batch.append((EV_KEY, BTN_TOUCH, 1 if in_contact else 0))
            self._in_contact = in_contact

        if btn1 != self._btn1:
            batch.append((EV_KEY, BTN_STYLUS, 1 if btn1 else 0))
            self._btn1 = btn1

        if btn2 != self._btn2:
            batch.append((EV_KEY, BTN_STYLUS2, 1 if btn2 else 0))
            self._btn2 = btn2

        self._ui.emit_batch(batch)

    def leave(self) -> None:
        """Release all buttons and exit stylus proximity."""
        if not self._in_proximity:
            return

        batch: List[Tuple[int, int, int]] = []
        if self._in_contact:
            batch.append((EV_KEY, BTN_TOUCH, 0))
            self._in_contact = False
        if self._btn1:
            batch.append((EV_KEY, BTN_STYLUS, 0))
            self._btn1 = False
        if self._btn2:
            batch.append((EV_KEY, BTN_STYLUS2, 0))
            self._btn2 = False

        batch.append((EV_ABS, ABS_PRESSURE, 0))
        batch.append((EV_KEY, self._active_tool, 0))
        self._ui.emit_batch(batch)
        self._in_proximity = False

    def close(self) -> None:
        try:
            self.leave()
        finally:
            self._ui.close()


# Supported express-key shortcut combos and holdable keys
SHORTCUT_COMBOS: Dict[str, List[int]] = {
    "undo": [KEY_LEFTCTRL, KEY_Z],
    "redo": [KEY_LEFTCTRL, KEY_LEFTSHIFT, KEY_Z],
    "save": [KEY_LEFTCTRL, KEY_S],
    "zoom_in": [KEY_LEFTCTRL, KEY_EQUAL],
    "zoom_out": [KEY_LEFTCTRL, KEY_MINUS],
    "zoom_reset": [KEY_LEFTCTRL, KEY_0],
    "brush_down": [KEY_LEFTBRACE],
    "brush_up": [KEY_RIGHTBRACE],
    "escape": [KEY_ESC],
    "backspace": [KEY_BACKSPACE],
    "delete": [KEY_DELETE],
    "enter": [KEY_ENTER],
}

HOLDABLE_KEYS: Dict[str, int] = {
    "space": KEY_SPACE,
    "ctrl": KEY_LEFTCTRL,
    "shift": KEY_LEFTSHIFT,
    "alt": KEY_LEFTALT,
}


class VirtualExpressKeys:
    """Emulates a small keyboard for touch-only Express Keys on the phone UI."""

    def __init__(self, name: str = "SPen-Remote Keys") -> None:
        all_keys: Set[int] = set(HOLDABLE_KEYS.values())
        for combo in SHORTCUT_COMBOS.values():
            all_keys.update(combo)

        self._ui = _RawUInput(
            name=name,
            keys=sorted(all_keys),
            bustype=BUS_USB,
        )
        self._held: Set[int] = set()

    def tap_shortcut(self, action: str) -> bool:
        """Press and release a named shortcut combo."""
        keys = SHORTCUT_COMBOS.get(action)
        if not keys:
            return False

        self._ui.emit_batch((EV_KEY, k, 1) for k in keys)
        time.sleep(0.012)
        releases = [(EV_KEY, k, 0) for k in reversed(keys) if k not in self._held]
        if releases:
            self._ui.emit_batch(releases)
        return True

    def set_hold(self, name: str, pressed: bool) -> bool:
        """Press or release a holdable key (e.g., space for panning, ctrl, shift)."""
        code = HOLDABLE_KEYS.get(name)
        if code is None:
            return False

        if pressed and code not in self._held:
            self._ui.emit_batch(((EV_KEY, code, 1),))
            self._held.add(code)
        elif not pressed and code in self._held:
            self._ui.emit_batch(((EV_KEY, code, 0),))
            self._held.discard(code)
        return True

    def release_all(self) -> None:
        """Release any currently held keys (safe cleanup on disconnect)."""
        if not self._held:
            return
        self._ui.emit_batch((EV_KEY, code, 0) for code in list(self._held))
        self._held.clear()

    def close(self) -> None:
        try:
            self.release_all()
        finally:
            self._ui.close()
