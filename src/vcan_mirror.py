"""
Mirror raw CAN frames onto local SocketCAN interfaces (usually vcan0/vcan1)
so other programs on the Pi -- e.g. the Zelos agent's CAN extension, candump,
or anything python-can -- can read the bus without opening the neoVI hardware.

The logger stays the only program that talks to the neoVI. Sends are
non-blocking: if nothing is draining the virtual bus fast enough, the frame is
dropped and counted, and capture/logging is never slowed down.

Linux only (AF_CAN). Set up the interfaces with scripts/setup_vcan.sh.
"""

import socket
import struct

CAN_EFF_FLAG = 0x80000000  # extended (29-bit) identifier
CAN_RTR_FLAG = 0x40000000  # remote transmission request
CAN_SFF_MASK = 0x000007FF
CAN_EFF_MASK = 0x1FFFFFFF

# struct can_frame { u32 can_id; u8 len; u8 pad; u8 res0; u8 len8_dlc; u8 data[8]; }
_CAN_FRAME = struct.Struct("=IB3x8s")


def pack_frame(arb_id: int, data: bytes, extended: bool, remote: bool = False) -> bytes:
    """Build a classic-CAN struct can_frame (16 bytes)."""
    if len(data) > 8:
        raise ValueError(f"classic CAN payload is at most 8 bytes, got {len(data)}")
    if extended:
        can_id = (arb_id & CAN_EFF_MASK) | CAN_EFF_FLAG
    else:
        can_id = arb_id & CAN_SFF_MASK
    if remote:
        can_id |= CAN_RTR_FLAG
    return _CAN_FRAME.pack(can_id, len(data), bytes(data).ljust(8, b"\x00"))


def unpack_frame(raw: bytes) -> tuple[int, bytes, bool, bool]:
    """Inverse of pack_frame: (arb_id, data, extended, remote)."""
    can_id, dlc, data = _CAN_FRAME.unpack(raw[: _CAN_FRAME.size])
    extended = bool(can_id & CAN_EFF_FLAG)
    remote = bool(can_id & CAN_RTR_FLAG)
    arb_id = can_id & (CAN_EFF_MASK if extended else CAN_SFF_MASK)
    return arb_id, data[:dlc], extended, remote


class VcanMirror:
    """
    Maps a source key (an ics NETID, or a channel name) to a SocketCAN interface.

        mirror = VcanMirror({ics.NETID_HSCAN: "vcan0", ics.NETID_HSCAN2: "vcan1"})
        mirror.send(net_id, arb_id, data, extended)
        ...
        mirror.close()

    An interface that can't be opened at start-up raises; a send that fails
    later (buffer full, interface down) is dropped and counted.
    """

    def __init__(self, mapping: dict, socket_factory=None):
        factory = socket_factory or (lambda: socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW))
        self.mapping = dict(mapping)
        self.sent = 0
        self.dropped = 0
        self.errors: dict[str, int] = {}
        self._socks = {}
        by_iface = {}
        try:
            for key, iface in self.mapping.items():
                if iface not in by_iface:
                    s = factory()
                    s.setblocking(False)
                    s.bind((iface,))
                    by_iface[iface] = s
                self._socks[key] = by_iface[iface]
        except Exception:
            for s in by_iface.values():
                s.close()
            raise
        self._ifaces = by_iface

    def send(self, key, arb_id: int, data: bytes, extended: bool, remote: bool = False) -> bool:
        s = self._socks.get(key)
        if s is None:
            return False
        try:
            s.send(pack_frame(arb_id, data, extended, remote))
        except (BlockingIOError, OSError) as e:
            self.dropped += 1
            name = type(e).__name__ if isinstance(e, BlockingIOError) else (e.strerror or type(e).__name__)
            self.errors[name] = self.errors.get(name, 0) + 1
            return False
        self.sent += 1
        return True

    def stats(self) -> str:
        s = f"vcan mirror: {self.sent} sent, {self.dropped} dropped"
        if self.errors:
            s += " (" + ", ".join(f"{k}: {v}" for k, v in sorted(self.errors.items())) + ")"
        return s

    def close(self):
        for s in self._ifaces.values():
            try:
                s.close()
            except OSError:
                pass
        self._ifaces = {}
        self._socks = {}


def parse_mirror_args(pairs: list[str]) -> dict[str, str]:
    """['HSCAN=vcan0', 'HSCAN2=vcan1'] -> {'HSCAN': 'vcan0', 'HSCAN2': 'vcan1'}"""
    out = {}
    for p in pairs:
        if "=" not in p:
            raise ValueError(f"--mirror expects CHANNEL=IFACE, got '{p}'")
        ch, iface = p.split("=", 1)
        ch, iface = ch.strip(), iface.strip()
        if not ch or not iface:
            raise ValueError(f"--mirror expects CHANNEL=IFACE, got '{p}'")
        out[ch] = iface
    return out
