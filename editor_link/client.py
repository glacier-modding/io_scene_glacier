"""A WebSocket client for the server of ZHMModSDK's Editor mod, with nothing to install beside Blender's Python."""

import base64
import json
import os
import queue
import socket
import struct
import threading

PORT = 46735


class EditorClient:
    """Connects on a thread of its own, which puts what the Editor says in a queue for Blender's main thread."""

    def __init__(self, port=PORT):
        self.messages = queue.Queue()
        self.is_connected = False
        self._port = port
        self._is_closing = False
        self._socket = None
        self._lock = threading.Lock()
        threading.Thread(target=self._run, name="Glacier Editor connection", daemon=True).start()

    def send(self, **message):
        self._send_frame(0x1, json.dumps(message).encode())

    def close(self):
        self._is_closing = True
        self.is_connected = False
        connection = self._socket
        if connection:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # it is closed already

    def _run(self):
        try:
            with socket.create_connection(("127.0.0.1", self._port), timeout=5) as connection:
                self._socket = connection
                self._shake_hands()
                connection.settimeout(None)
                self.send(type="hello", identifier="Blender")
                self.is_connected = not self._is_closing
                while not self._is_closing:
                    self.messages.put(json.loads(self._read_message()))
        except (OSError, ValueError) as error:
            if not self._is_closing:
                self.messages.put({"type": "disconnected", "message": str(error)})
        finally:
            self.is_connected = False

    def _shake_hands(self):
        key = base64.b64encode(os.urandom(16)).decode()
        self._socket.sendall(
            (
                "GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (self._port, key)
            ).encode()
        )
        reply = b""
        while not reply.endswith(b"\r\n\r\n"):
            reply += self._read(1)
        if b" 101 " not in reply.split(b"\r\n")[0]:
            raise ConnectionError("what answered is not the Editor")

    def _send_frame(self, opcode, data):
        if len(data) < 126:
            header = bytes([0x80 | opcode, 0x80 | len(data)])
        elif len(data) < 65536:
            header = bytes([0x80 | opcode, 0xFE]) + struct.pack(">H", len(data))
        else:
            header = bytes([0x80 | opcode, 0xFF]) + struct.pack(">Q", len(data))
        mask = os.urandom(4)
        key = (mask * (len(data) // 4 + 1))[: len(data)]
        masked = (int.from_bytes(data, "little") ^ int.from_bytes(key, "little")).to_bytes(len(data), "little")
        with self._lock:
            self._socket.sendall(header + mask + masked)

    def _read(self, count):
        data = bytearray()
        while len(data) < count:
            chunk = self._socket.recv(count - len(data))
            if not chunk:
                raise ConnectionError("the Editor closed the connection")
            data += chunk
        return bytes(data)

    def _read_message(self):
        message = b""
        while True:
            first, length = self._read(2)
            length &= 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            data = self._read(length)
            opcode = first & 0x0F
            if opcode == 0x8:
                raise ConnectionError("the Editor closed the connection")
            if opcode == 0x9:  # a ping: the Editor closes connections that don't answer it
                self._send_frame(0xA, data)
            elif opcode < 0x8:
                message += data
                if first & 0x80:
                    return message.decode("utf-8", "replace")
