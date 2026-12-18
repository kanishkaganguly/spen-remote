"""Zero-dependency asyncio HTTP + RFC 6455 WebSocket server for spen-remote."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import pkgutil
import socket
import struct
from typing import Dict, Optional, Set, Tuple
from urllib.parse import parse_qs, urlsplit

from .display import DisplayMapper
from .uinput_pen import VirtualExpressKeys, VirtualStylus

log = logging.getLogger(__name__)

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# 16-byte little-endian pen sample:
# msg_type (u8), flags (u8), x (u16), y (u16), pressure (u16),
# distance (u16), tilt_x (i16), tilt_y (i16), reserved (u16)
PEN_FRAME_STRUCT = struct.Struct("<BBHHHHhhH")
PEN_FRAME_SIZE = PEN_FRAME_STRUCT.size  # 16 bytes

MSG_PEN_SAMPLE = 1
MSG_PEN_LEAVE = 2

FLAG_CONTACT = 0x01
FLAG_ERASER = 0x02
FLAG_BTN1 = 0x04
FLAG_BTN2 = 0x08

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BIN = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

WEB_FILES: Dict[str, str] = {
    "/": "index.html",
    "/index.html": "index.html",
    "/styles.css": "styles.css",
    "/app.js": "app.js",
    "/manifest.json": "manifest.json",
    "/icon.svg": "icon.svg",
}


def _unmask(data: bytes, mask: bytes) -> bytes:
    """Fast RFC 6455 payload unmasking."""
    n = len(data)
    if n == 0:
        return b""
    m0, m1, m2, m3 = mask
    out = bytearray(data)
    for i in range(0, n - 3, 4):
        out[i] ^= m0
        out[i + 1] ^= m1
        out[i + 2] ^= m2
        out[i + 3] ^= m3
    rem = n & 3
    if rem:
        base = n - rem
        for j in range(rem):
            out[base + j] ^= mask[j]
    return bytes(out)


def _encode_ws_frame(opcode: int, payload: bytes) -> bytes:
    """Encode an unmasked server-to-client RFC 6455 frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


class WSConnection:
    """Minimal RFC 6455 WebSocket connection over asyncio streams."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        peer: Tuple[str, int],
    ) -> None:
        self.reader = reader
        self.writer = writer
        self.peer = peer
        self.closed = False
        self._write_lock = asyncio.Lock()

    async def send_text(self, text: str) -> None:
        if self.closed:
            return
        frame = _encode_ws_frame(OP_TEXT, text.encode("utf-8"))
        async with self._write_lock:
            if not self.closed:
                self.writer.write(frame)
                await self.writer.drain()

    async def send_pong(self, payload: bytes) -> None:
        if self.closed:
            return
        frame = _encode_ws_frame(OP_PONG, payload[:125])
        async with self._write_lock:
            if not self.closed:
                self.writer.write(frame)
                await self.writer.drain()

    async def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            async with self._write_lock:
                self.writer.write(_encode_ws_frame(OP_CLOSE, struct.pack("!H", code)))
                await self.writer.drain()
        except Exception:
            pass
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass

    async def recv_message(self) -> Optional[Tuple[int, bytes]]:
        """Read one complete WebSocket message (handling fragmentation & pings)."""
        frag_opcode: Optional[int] = None
        chunks = []
        total_len = 0
        max_len = 262144

        while True:
            try:
                hdr = await self.reader.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                return None

            b0, b1 = hdr[0], hdr[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F

            try:
                if length == 126:
                    (length,) = struct.unpack("!H", await self.reader.readexactly(2))
                elif length == 127:
                    (length,) = struct.unpack("!Q", await self.reader.readexactly(8))

                if length > max_len:
                    await self.close(1009)
                    return None

                mask = await self.reader.readexactly(4) if masked else b""
                payload = await self.reader.readexactly(length) if length else b""
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                return None

            if masked and length:
                payload = _unmask(payload, mask)

            if opcode == OP_CLOSE:
                await self.close(1000)
                return None
            if opcode == OP_PING:
                await self.send_pong(payload)
                continue
            if opcode == OP_PONG:
                continue

            if opcode in (OP_TEXT, OP_BIN):
                if fin:
                    return (opcode, payload)
                frag_opcode = opcode
                chunks = [payload]
                total_len = len(payload)
            elif opcode == OP_CONT and frag_opcode is not None:
                total_len += len(payload)
                if total_len > max_len:
                    await self.close(1009)
                    return None
                chunks.append(payload)
                if fin:
                    return (frag_opcode, b"".join(chunks))


class SPenServer:
    """Serves the web pad UI and translates WebSocket pen frames into uinput events."""

    def __init__(
        self,
        stylus: VirtualStylus,
        keys: VirtualExpressKeys,
        mapper: DisplayMapper,
        host: str = "0.0.0.0",
        port: int = 8765,
        token: Optional[str] = None,
    ) -> None:
        self.stylus = stylus
        self.keys = keys
        self.mapper = mapper
        self.host = host
        self.port = port
        self.token = token

        self._clients: Set[WSConnection] = set()
        self._active_client: Optional[WSConnection] = None
        self._server: Optional[asyncio.AbstractServer] = None

    def _check_token(self, raw_path: str) -> bool:
        if not self.token:
            return True
        qs = parse_qs(urlsplit(raw_path).query)
        provided = qs.get("token", [None])[0]
        return provided == self.token

    def _state_message(self) -> str:
        return json.dumps(
            {
                "type": "state",
                "display": self.mapper.info_payload(),
                "device_name": self.stylus.name,
            }
        )

    async def _broadcast_state(self) -> None:
        if not self._clients:
            return
        msg = self._state_message()
        await asyncio.gather(
            *(c.send_text(msg) for c in list(self._clients)),
            return_exceptions=True,
        )

    async def _send_http(
        self,
        writer: asyncio.StreamWriter,
        status: str,
        content_type: str,
        body: bytes,
    ) -> None:
        headers = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Cache-Control: no-cache\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii")
        writer.write(headers + body)
        await writer.drain()

    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername") or ("unknown", 0)
        try:
            raw_hdr = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except Exception:
            writer.close()
            return

        lines = raw_hdr.decode("latin-1", errors="replace").split("\r\n")
        if not lines or " " not in lines[0]:
            writer.close()
            return

        parts = lines[0].split(" ")
        method = parts[0].upper()
        raw_path = parts[1] if len(parts) > 1 else "/"

        headers: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        clean_path = urlsplit(raw_path).path
        upgrade = headers.get("upgrade", "").lower()

        if clean_path == "/ws" and upgrade == "websocket":
            if not self._check_token(raw_path):
                await self._send_http(
                    writer, "403 Forbidden", "text/plain; charset=utf-8", b"Invalid token"
                )
                writer.close()
                return

            ws_key = headers.get("sec-websocket-key", "")
            if not ws_key:
                await self._send_http(
                    writer, "400 Bad Request", "text/plain; charset=utf-8", b"Missing WS key"
                )
                writer.close()
                return

            accept = base64.b64encode(
                hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")

            handshake = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n"
                "\r\n"
            ).encode("ascii")
            writer.write(handshake)
            await writer.drain()

            # Disable Nagle's algorithm so 16-byte stylus frames flush immediately
            try:
                sock = writer.get_extra_info("socket")
                if sock is not None:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass

            await self._ws_session(WSConnection(reader, writer, peer))
            return

        # Standard HTTP static file & health endpoint handling
        try:
            if method not in ("GET", "HEAD"):
                await self._send_http(
                    writer, "405 Method Not Allowed", "text/plain; charset=utf-8", b"Method not allowed"
                )
                return

            if clean_path == "/health":
                body = json.dumps({"ok": True, "clients": len(self._clients)}).encode()
                await self._send_http(
                    writer, "200 OK", "application/json", b"" if method == "HEAD" else body
                )
                return

            rel = WEB_FILES.get(clean_path)
            if not rel:
                await self._send_http(
                    writer, "404 Not Found", "text/plain; charset=utf-8", b"Not found"
                )
                return

            data = pkgutil.get_data("spen_remote", f"web/{rel}")
            if data is None:
                await self._send_http(
                    writer, "404 Not Found", "text/plain; charset=utf-8", b"Asset missing"
                )
                return

            mime, _ = mimetypes.guess_type(rel)
            if not mime:
                mime = "application/octet-stream"
            if mime.startswith("text/") or mime in (
                "application/javascript",
                "application/json",
                "image/svg+xml",
            ):
                content_type = f"{mime}; charset=utf-8"
            else:
                content_type = mime

            await self._send_http(
                writer, "200 OK", content_type, b"" if method == "HEAD" else data
            )
        except Exception as exc:
            log.debug("HTTP error from %s: %s", peer, exc)
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _handle_binary_frames(self, payload: bytes) -> None:
        length = len(payload)
        if length < PEN_FRAME_SIZE or (length % PEN_FRAME_SIZE) != 0:
            log.debug("Ignoring malformed binary payload of %d bytes", length)
            return

        unpack_from = PEN_FRAME_STRUCT.unpack_from
        stylus = self.stylus

        for offset in range(0, length, PEN_FRAME_SIZE):
            msg_type, flags, x, y, pressure, distance, tilt_x, tilt_y, _ = unpack_from(
                payload, offset
            )
            if msg_type == MSG_PEN_SAMPLE:
                stylus.update(
                    x=x,
                    y=y,
                    pressure=pressure,
                    distance=distance,
                    tilt_x=tilt_x,
                    tilt_y=tilt_y,
                    in_contact=bool(flags & FLAG_CONTACT),
                    eraser=bool(flags & FLAG_ERASER),
                    btn1=bool(flags & FLAG_BTN1),
                    btn2=bool(flags & FLAG_BTN2),
                )
            elif msg_type == MSG_PEN_LEAVE:
                stylus.leave()

    async def _handle_text_message(self, conn: WSConnection, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return

        mtype = msg.get("type")
        if mtype == "ping":
            await conn.send_text(json.dumps({"type": "pong", "t": msg.get("t", 0)}))
        elif mtype == "set_mapping":
            self.mapper.apply_mapping(
                monitor=msg.get("monitor"),
                scale=msg.get("scale"),
                center_x=msg.get("center_x"),
                center_y=msg.get("center_y"),
            )
            await self._broadcast_state()
        elif mtype == "refresh_monitors":
            self.mapper.apply_mapping()
            await self._broadcast_state()
        elif mtype == "shortcut":
            action = str(msg.get("action", ""))
            self.keys.tap_shortcut(action)
        elif mtype == "hold_key":
            key = str(msg.get("key", ""))
            pressed = bool(msg.get("pressed", False))
            self.keys.set_hold(key, pressed)
        elif mtype == "leave":
            self.stylus.leave()

    async def _ws_session(self, conn: WSConnection) -> None:
        log.info("Client connected: %s:%s", conn.peer[0], conn.peer[1])

        if self._active_client is not None and self._active_client is not conn:
            self.stylus.leave()
            self.keys.release_all()

        self._clients.add(conn)
        self._active_client = conn

        try:
            await conn.send_text(self._state_message())
            while True:
                item = await conn.recv_message()
                if item is None:
                    break
                if self._active_client is not conn:
                    self._active_client = conn
                opcode, payload = item
                if opcode == OP_BIN:
                    self._handle_binary_frames(payload)
                elif opcode == OP_TEXT:
                    await self._handle_text_message(
                        conn, payload.decode("utf-8", errors="replace")
                    )
        finally:
            self._clients.discard(conn)
            if self._active_client is conn:
                self._active_client = None
                self.stylus.leave()
                self.keys.release_all()
            await conn.close()
            log.info("Client disconnected: %s:%s", conn.peer[0], conn.peer[1])

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_connection,
            self.host,
            self.port,
            reuse_address=True,
        )

    async def stop(self) -> None:
        for c in list(self._clients):
            await c.close()
        self._clients.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self.stylus.leave()
        self.keys.release_all()
