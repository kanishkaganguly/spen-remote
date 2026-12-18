"""CLI entry point for spen-remote."""

from __future__ import annotations

import argparse
import asyncio
import logging
import secrets
import signal
import socket
import sys
import time
from typing import Optional

from . import __version__
from .display import DisplayMapper
from .qr import render_terminal_qr
from .server import SPenServer
from .uinput_pen import VirtualExpressKeys, VirtualStylus

log = logging.getLogger("spen_remote")


def detect_lan_ip() -> str:
    """Ask the kernel routing table for the primary local LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="spen-remote",
        description="Use your Samsung S-Pen over local WiFi as a Linux graphics tablet.",
    )
    p.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    p.add_argument("--port", type=int, default=8765, help="HTTP/WebSocket port (default: 8765)")
    p.add_argument(
        "--monitor",
        default=None,
        help="Initial X11 monitor to map stylus to (e.g. DP-0, HDMI-0, or 'all'). Defaults to primary.",
    )
    p.add_argument(
        "--scale",
        type=float,
        default=1.0,
        help="Initial active area scale 0.25..1.0 (default: 1.0)",
    )
    p.add_argument(
        "--token",
        default=None,
        help="Optional secret token required to connect (appended to QR URL).",
    )
    p.add_argument(
        "--random-token",
        action="store_true",
        help="Generate a random one-time pairing token for this session.",
    )
    p.add_argument(
        "--device-name",
        default="SPen-Remote",
        help="Virtual uinput device name (default: SPen-Remote)",
    )
    p.add_argument("--no-qr", action="store_true", help="Do not print a QR code in the terminal")
    p.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    p.add_argument("--version", action="version", version=f"spen-remote {__version__}")
    return p.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    token = args.token
    if args.random_token and not token:
        token = secrets.token_urlsafe(6)

    try:
        stylus = VirtualStylus(name=args.device_name)
        keys = VirtualExpressKeys(name=f"{args.device_name} Keys")
    except PermissionError:
        log.error(
            "Permission denied opening /dev/uinput.\n"
            "Fix with a udev rule or grant ACL:\n"
            "  sudo setfacl -m u:$USER:rw /dev/uinput"
        )
        return 1

    mapper = DisplayMapper(device_name=args.device_name)

    # Give X11 / udev a short moment to register the new uinput stylus & eraser
    if mapper.has_x11:
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if mapper._find_xinput_ids():
                break
            await asyncio.sleep(0.1)

    initial_mon = args.monitor or mapper.default_monitor_name()
    state = mapper.apply_mapping(monitor=initial_mon, scale=args.scale)

    server = SPenServer(
        stylus=stylus,
        keys=keys,
        mapper=mapper,
        host=args.host,
        port=args.port,
        token=token,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        await server.start()

        lan_ip = detect_lan_ip()
        qs = f"?token={token}" if token else ""
        url = f"http://{lan_ip}:{args.port}/{qs}"

        print()
        print("╔══════════════════════════════════════════════════════════╗")
        print("║                  S-Pen Remote Ready                      ║")
        print("╚══════════════════════════════════════════════════════════╝")
        print(f"  Open on your S26 Ultra : {url}")
        print(f"  Virtual tablet device  : {args.device_name} (stylus + eraser)")
        if mapper.has_x11:
            mon_summary = ", ".join(
                f"{m.name}{'*' if m.primary else ''}({m.width}x{m.height})"
                for m in mapper.monitors
            )
            print(f"  Detected X11 monitors  : {mon_summary}")
            print(
                f"  Active mapping         : {state.monitor} "
                f"({state.target_width}x{state.target_height}, {int(state.scale * 100)}%)"
            )
        print("  Press Ctrl+C to stop.")
        print()

        if not args.no_qr:
            qr_text = render_terminal_qr(url)
            if qr_text:
                for line in qr_text.splitlines():
                    print("  " + line)
                print()

        await stop_event.wait()
    finally:
        print("\nShutting down S-Pen Remote...")
        await server.stop()
        stylus.close()
        keys.close()

    return 0


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
