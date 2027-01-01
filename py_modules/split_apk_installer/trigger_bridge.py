#!/usr/bin/env python3
"""Steam Input -> Android Lepton uinput gamepad bridge for ArmadaOS.

Steam's virtual Xbox 360 gamepad (28de:11ff) only emits analog trigger axes
(ABS_Z / ABS_RZ) and has no digital BTN_TL2 / BTN_TR2 buttons. Many Android
games (including Unity / HoYoverse titles) require digital BUTTON_L2 / BUTTON_R2
key events from a real gamepad InputDevice.

This launch wrapper:
1. Creates a virtual uinput gamepad with vendor=0x28de, product=0x11fe (so
   ArmadaOS's liblepton-armada.sh bind-mounts it into the Lepton container, and
   Android loads Generic.kl which maps both BRAKE/GAS axes AND BUTTON_L2/R2).
2. Grabs (EVIOCGRAB) Steam's 28de:11ff virtual gamepad(s) so Android does not
   receive duplicate inputs.
3. Forwards all buttons/sticks/dpad with Generic.kl axis layout and synthesizes
   digital BTN_TL2 (312) / BTN_TR2 (313) presses when triggers cross threshold.
4. Launches the wrapped game command and cleans up on exit.
"""

import errno
import fcntl
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Linux input/uinput constants (verified on 64-bit Linux x86_64 & aarch64)
EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03

SYN_REPORT = 0x00

# Gamepad buttons (Generic.kl)
BTN_A = 0x130  # 304
BTN_B = 0x131  # 305
BTN_X = 0x133  # 307
BTN_Y = 0x134  # 308
BTN_TL = 0x136  # 310 (L1)
BTN_TR = 0x137  # 311 (R1)
BTN_TL2 = 0x138  # 312 (L2)
BTN_TR2 = 0x139  # 313 (R2)
BTN_SELECT = 0x13A  # 314
BTN_START = 0x13B  # 315
BTN_MODE = 0x13C  # 316
BTN_THUMBL = 0x13D  # 317
BTN_THUMBR = 0x13E  # 318

ALL_KEYS = (
    BTN_A,
    BTN_B,
    BTN_X,
    BTN_Y,
    BTN_TL,
    BTN_TR,
    BTN_TL2,
    BTN_TR2,
    BTN_SELECT,
    BTN_START,
    BTN_MODE,
    BTN_THUMBL,
    BTN_THUMBR,
)

# Linux ABS codes
ABS_X = 0x00
ABS_Y = 0x01
ABS_Z = 0x02
ABS_RX = 0x03
ABS_RY = 0x04
ABS_RZ = 0x05
ABS_GAS = 0x09
ABS_BRAKE = 0x0A
ABS_HAT0X = 0x10
ABS_HAT0Y = 0x11

# uinput / evdev ioctls
EVIOCGRAB = 0x40044590
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_ABSBIT = 0x40045567
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_DEV_SETUP = 0x405C5503
UI_ABS_SETUP = 0x401C5504

BUS_USB = 0x03
STEAM_VENDOR = 0x28DE
STEAM_VIRTUAL_PRODUCT = 0x11FF
BRIDGE_PRODUCT = 0x11FE

INPUT_EVENT_FMT = "llHHi"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)

# Hysteresis thresholds on 0..255 analog trigger axes
TRIGGER_PRESS_THRESHOLD = 64
TRIGGER_RELEASE_THRESHOLD = 32


class TriggerTranslator:
    """Translates Steam Xbox 360 evdev events to Android Generic.kl + digital L2/R2."""

    def __init__(self) -> None:
        self.l2_down = False
        self.r2_down = False

    def translate(self, ev_type: int, code: int, value: int) -> List[Tuple[int, int, int]]:
        if ev_type == EV_SYN:
            return [(EV_SYN, code, value)]

        if ev_type == EV_KEY:
            if code in ALL_KEYS:
                return [(EV_KEY, code, value)]
            return []

        if ev_type == EV_ABS:
            # Left stick: ABS_X / ABS_Y -> ABS_X / ABS_Y (Generic.kl X / Y)
            if code in (ABS_X, ABS_Y, ABS_HAT0X, ABS_HAT0Y):
                return [(EV_ABS, code, value)]
            # Right stick: Steam ABS_RX(3)/ABS_RY(4) -> Generic.kl ABS_Z(2)/ABS_RZ(5)
            if code == ABS_RX:
                return [(EV_ABS, ABS_Z, value)]
            if code == ABS_RY:
                return [(EV_ABS, ABS_RZ, value)]
            # Left trigger: Steam ABS_Z(2) -> Generic.kl ABS_BRAKE(10) + digital BTN_TL2(312)
            if code == ABS_Z:
                out: List[Tuple[int, int, int]] = [(EV_ABS, ABS_BRAKE, value)]
                if not self.l2_down and value >= TRIGGER_PRESS_THRESHOLD:
                    self.l2_down = True
                    out.append((EV_KEY, BTN_TL2, 1))
                elif self.l2_down and value < TRIGGER_RELEASE_THRESHOLD:
                    self.l2_down = False
                    out.append((EV_KEY, BTN_TL2, 0))
                return out
            # Right trigger: Steam ABS_RZ(5) -> Generic.kl ABS_GAS(9) + digital BTN_TR2(313)
            if code == ABS_RZ:
                out = [(EV_ABS, ABS_GAS, value)]
                if not self.r2_down and value >= TRIGGER_PRESS_THRESHOLD:
                    self.r2_down = True
                    out.append((EV_KEY, BTN_TR2, 1))
                elif self.r2_down and value < TRIGGER_RELEASE_THRESHOLD:
                    self.r2_down = False
                    out.append((EV_KEY, BTN_TR2, 0))
                return out

        return []


def _create_uinput_gamepad() -> int:
    fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_ABS)
        fcntl.ioctl(fd, UI_SET_EVBIT, EV_SYN)

        for key in ALL_KEYS:
            fcntl.ioctl(fd, UI_SET_KEYBIT, key)

        abs_specs = [
            # (code, min, max, fuzz, flat)
            (ABS_X, -32768, 32767, 16, 4096),
            (ABS_Y, -32768, 32767, 16, 4096),
            (ABS_Z, -32768, 32767, 16, 4096),  # Right Stick X under Generic.kl
            (ABS_RZ, -32768, 32767, 16, 4096),  # Right Stick Y under Generic.kl
            (ABS_BRAKE, 0, 255, 0, 0),  # Left Trigger under Generic.kl
            (ABS_GAS, 0, 255, 0, 0),  # Right Trigger under Generic.kl
            (ABS_HAT0X, -1, 1, 0, 0),
            (ABS_HAT0Y, -1, 1, 0, 0),
        ]
        for code, mn, mx, fuzz, flat in abs_specs:
            fcntl.ioctl(fd, UI_SET_ABSBIT, code)
            # struct uinput_abs_setup { __u16 code; __u16 pad; struct input_absinfo absinfo; }
            # struct input_absinfo { __s32 value, minimum, maximum, fuzz, flat, resolution; }
            abs_setup = struct.pack("<HHiiiiii", code, 0, 0, mn, mx, fuzz, flat, 0)
            fcntl.ioctl(fd, UI_ABS_SETUP, abs_setup)

        # struct uinput_setup { struct input_id id; char name[80]; __u32 ff_effects_max; }
        name_bytes = b"Xbox Wireless Controller".ljust(80, b"\x00")[:80]
        setup = struct.pack(
            "<HHHH80sI",
            BUS_USB,
            STEAM_VENDOR,
            BRIDGE_PRODUCT,
            0x0001,
            name_bytes,
            0,
        )
        fcntl.ioctl(fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(fd, UI_DEV_CREATE)
        return fd
    except Exception:
        os.close(fd)
        raise


def _find_steam_virtual_pads() -> List[str]:
    pads: List[str] = []
    base = Path("/sys/devices/virtual/input")
    if not base.is_dir():
        return pads
    for input_dir in sorted(base.glob("input*")):
        try:
            vendor = (input_dir / "id" / "vendor").read_text().strip().lower()
            product = (input_dir / "id" / "product").read_text().strip().lower()
        except OSError:
            continue
        if vendor != f"{STEAM_VENDOR:04x}" or product != f"{STEAM_VIRTUAL_PRODUCT:04x}":
            continue
        for ev_dir in input_dir.glob("event*"):
            dev_path = f"/dev/input/{ev_dir.name}"
            if os.access(dev_path, os.R_OK):
                pads.append(dev_path)
    return pads


def _emit_events(uinput_fd: int, events: List[Tuple[int, int, int]]) -> None:
    if not events:
        return
    buf = bytearray()
    for ev_type, code, value in events:
        buf.extend(struct.pack(INPUT_EVENT_FMT, 0, 0, ev_type, code, value))
    try:
        os.write(uinput_fd, buf)
    except OSError:
        pass


def _bridge_loop(uinput_fd: int, stop_event: threading.Event) -> None:
    open_pads: Dict[str, Tuple[int, TriggerTranslator]] = {}
    last_scan = 0.0

    try:
        while not stop_event.is_set():
            now = time.monotonic()
            if now - last_scan >= 0.5:
                last_scan = now
                for dev_path in _find_steam_virtual_pads():
                    if dev_path in open_pads:
                        continue
                    try:
                        fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
                        try:
                            fcntl.ioctl(fd, EVIOCGRAB, 1)
                        except OSError:
                            pass
                        open_pads[dev_path] = (fd, TriggerTranslator())
                    except OSError:
                        pass

            if not open_pads:
                time.sleep(0.1)
                continue

            fd_map = {fd: (dev_path, trans) for dev_path, (fd, trans) in open_pads.items()}
            try:
                ready, _, _ = select.select(list(fd_map.keys()), [], [], 0.2)
            except (OSError, ValueError):
                ready = []

            for fd in ready:
                dev_path, trans = fd_map[fd]
                try:
                    data = os.read(fd, INPUT_EVENT_SIZE * 64)
                except OSError as err:
                    if err.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                        continue
                    data = b""

                if not data:
                    try:
                        fcntl.ioctl(fd, EVIOCGRAB, 0)
                    except OSError:
                        pass
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    open_pads.pop(dev_path, None)
                    continue

                out_events: List[Tuple[int, int, int]] = []
                for offset in range(0, len(data) - (len(data) % INPUT_EVENT_SIZE), INPUT_EVENT_SIZE):
                    _, _, ev_type, code, value = struct.unpack_from(INPUT_EVENT_FMT, data, offset)
                    out_events.extend(trans.translate(ev_type, code, value))
                _emit_events(uinput_fd, out_events)
    finally:
        for _path, (fd, _trans) in list(open_pads.items()):
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 0)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


def main(argv: List[str]) -> int:
    if "--" in argv:
        idx = argv.index("--")
        cmd = argv[idx + 1 :]
    else:
        cmd = argv[1:]

    if not cmd:
        print("Usage: trigger_bridge.py -- <command> [args...]", file=sys.stderr)
        return 2

    uinput_fd: Optional[int] = None
    try:
        uinput_fd = _create_uinput_gamepad()
    except OSError as err:
        print(f"trigger_bridge: unable to open /dev/uinput ({err}); launching directly", file=sys.stderr)
        os.execvp(cmd[0], cmd)

    # Give udev/sysfs a moment so liblepton-armada.sh sees our 28de:11fe event node
    time.sleep(0.2)

    stop_event = threading.Event()
    worker = threading.Thread(target=_bridge_loop, args=(uinput_fd, stop_event), daemon=True)
    worker.start()

    child: Optional[subprocess.Popen] = None

    def _forward_signal(signum: int, _frame: object) -> None:
        if child and child.poll() is None:
            try:
                child.send_signal(signum)
            except OSError:
                pass

    signal.signal(signal.SIGTERM, _forward_signal)
    signal.signal(signal.SIGINT, _forward_signal)

    try:
        child = subprocess.Popen(cmd)
        return child.wait()
    finally:
        stop_event.set()
        worker.join(timeout=1.5)
        if uinput_fd is not None:
            try:
                fcntl.ioctl(uinput_fd, UI_DEV_DESTROY)
            except OSError:
                pass
            try:
                os.close(uinput_fd)
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
