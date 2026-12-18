"""Open one wired client stream through the local Linux usbmuxd.

Use the usbmuxd v1 XML plist protocol directly. Only ListDevices and Connect
are needed. No listener, pairing record, device identifier storage or network
fallback. The caller still authenticates its own app over the returned socket.
"""

import plistlib
import socket
import struct
import time
from contextlib import ExitStack

from .runtime import iphone_usb_snapshot

_DAEMON = "/run/usbmuxd"
_HEADER = struct.Struct("<IIII")
_PLIST = 8
_MAX_PACKET = 64 * 1024
_BAD_REPLY = "Unexpected USB service response. Reconnect the iPhone and try again."
_NOT_ATTACHED = "Connect and unlock one iPhone by USB. Trust this computer on the phone if asked."
_MULTIPLE = "Leave only the intended iPhone connected by USB and retry."


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError
    return left


def _receive(stream, size, deadline):
    # Stop exactly at the frame boundary. After Connect the next bytes belong
    # to the phone app, even if they arrived with the acknowledgement.
    data = bytearray()
    while len(data) < size:
        stream.settimeout(_remaining(deadline))
        part = stream.recv(size - len(data))
        if not part:
            raise ConnectionError
        data.extend(part)
    return bytes(data)


def _request(stream, deadline, tag, command, **fields):
    payload = plistlib.dumps({"MessageType": command, **fields}, fmt=plistlib.FMT_XML)
    stream.settimeout(_remaining(deadline))
    stream.sendall(_HEADER.pack(_HEADER.size + len(payload), 1, _PLIST, tag) + payload)
    length, version, kind, reply_tag = _HEADER.unpack(_receive(stream, _HEADER.size, deadline))
    if not _HEADER.size < length <= _MAX_PACKET or (version, kind, reply_tag) != (1, _PLIST, tag):
        raise ValueError(_BAD_REPLY)
    raw = _receive(stream, length - _HEADER.size, deadline)
    try:
        result = plistlib.loads(raw, fmt=plistlib.FMT_XML)
    except Exception:
        # libexpat and plistlib can include portions of a device record in errors.
        raise ValueError(_BAD_REPLY) from None
    if not isinstance(result, dict):
        raise ValueError(_BAD_REPLY)
    return result


def _wired_device(reply, pin=None):
    devices = reply.get("DeviceList")
    if not isinstance(devices, list) or len(devices) > 64:
        raise ValueError(_BAD_REPLY)
    selected = None
    for device in devices:
        props = device.get("Properties") if isinstance(device, dict) else None
        if not isinstance(props, dict):
            raise ValueError(_BAD_REPLY)
        if props.get("ConnectionType") == "Network":
            continue
        ident = device.get("DeviceID")
        if (
            props.get("ConnectionType") != "USB"
            or type(ident) is not int
            or not 1 <= ident <= 0xFFFFFFFF
            or type(props.get("DeviceID", ident)) is not int
            or props.get("DeviceID", ident) != ident
        ):
            raise ValueError(_BAD_REPLY)
        if selected is not None:
            raise ValueError(_MULTIPLE)
        selected = ident
        serial = props.get("SerialNumber")
    if selected is None:
        raise ValueError(_NOT_ATTACHED)
    if pin is not None:
        # The temporary agent must recognize this connection before sending
        # a bearer key or prompt. The scratchpad does not need an identifier.
        if not isinstance(serial, str) or not serial or not serial.isascii():
            raise ValueError("Cannot verify this USB connection. Reconnect and authorize again.")
        pin(selected, serial)
    return selected


def open_usb(port: int, timeout: float, *, pin=None) -> socket.socket:
    """Connect to a user-selected phone app port. The caller owns the socket."""
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Choose an iPhone app port between 1024 and 65535.")
    if type(timeout) not in (int, float) or not 0 < timeout <= 300:
        raise ValueError("Choose a positive connection timeout of up to 300 seconds.")
    links = iphone_usb_snapshot()["links_mbps"]
    if not links:
        raise ValueError(_NOT_ATTACHED)
    if len(links) != 1:
        raise ValueError(_MULTIPLE)
    deadline = time.monotonic() + min(timeout, 5.0)
    try:
        with ExitStack() as cleanup:
            stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            cleanup.callback(stream.close)
            stream.settimeout(_remaining(deadline))
            stream.connect(_DAEMON)
            device = _wired_device(_request(stream, deadline, 1, "ListDevices"), pin)
            # usbmuxd stores the TCP port in network byte order inside the plist.
            ack = _request(
                stream, deadline, 2, "Connect", DeviceID=device, PortNumber=socket.htons(port)
            )
            if ack.get("MessageType") != "Result" or type(ack.get("Number")) is not int:
                raise ValueError(_BAD_REPLY)
            if ack["Number"] != 0:
                raise ValueError(
                    "The iPhone refused the USB connection. Keep its local API server open "
                    "and check the port and trust prompt."
                )
            stream.settimeout(timeout)
            cleanup.pop_all()
            return stream
    except TimeoutError:
        raise ValueError("The USB connection timed out. Reconnect the iPhone and retry.") from None
    except OSError:
        raise ValueError(
            "Could not reach the iPhone over USB. Check the cable and the local usbmuxd service."
        ) from None
