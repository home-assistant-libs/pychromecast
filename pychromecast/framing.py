"""
Blocking reads and writes of framed cast messages.

Each message on the wire is prefixed with its Big-Endian 4 byte length. These
are used while connecting, before the socket client's thread reads the socket.
"""

import socket
import ssl
import time
from struct import pack, unpack

from google.protobuf.message import DecodeError

# pylint: disable-next=no-name-in-module
from .generated.cast_channel_pb2 import CastMessage

# Largest message accepted, as in Chromium
MAX_MESSAGE_SIZE = 65536


class ConnectionClosed(ConnectionError):
    """The device closed the connection."""


def write_message(sock: socket.socket, message: CastMessage) -> None:
    """Write a message."""
    sock.sendall(pack(">I", message.ByteSize()) + message.SerializeToString())


def read_message(sock: ssl.SSLSocket, deadline: float) -> CastMessage:
    """Read one message before the deadline, a time.monotonic() value.

    Raises TimeoutError if the deadline passes, ConnectionClosed if the device
    closes the connection and ValueError if the message is malformed.
    """
    socket_timeout = sock.gettimeout()
    try:
        (length,) = unpack(">I", _read_exact(sock, 4, deadline))
        if length == 0 or length > MAX_MESSAGE_SIZE:
            raise ValueError(f"invalid message length {length}")
        message = CastMessage()
        try:
            message.ParseFromString(_read_exact(sock, length, deadline))
        except DecodeError as err:
            raise ValueError(f"message can't be parsed: {err}") from err
        return message
    finally:
        sock.settimeout(socket_timeout)


def _read_exact(sock: ssl.SSLSocket, size: int, deadline: float) -> bytes:
    """Read exactly size bytes before the deadline."""
    data = b""
    while len(data) < size:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise TimeoutError
        sock.settimeout(timeout)
        try:
            chunk = sock.recv(size - len(data))
        except ssl.SSLEOFError as err:
            raise ConnectionClosed from err
        if not chunk:
            raise ConnectionClosed
        data += chunk
    return data
