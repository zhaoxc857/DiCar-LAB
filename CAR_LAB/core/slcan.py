"""SLCAN ASCII and bounded JSON Lines over classic CAN.

A frame line is: 't' + 3 hex id + 1 hex DLC + data (standard),
'T' + 8 hex id + ... (extended), lower-case 'r'/'R' for remote frames.
See docs/CAN_接入设计.md for the bridge contract.
"""

from __future__ import annotations

import re
import time

FRAME_RE = re.compile(r"^([tr])([0-9A-Fa-f]{3})([0-8])([0-9A-Fa-f]*)$")
EXTENDED_RE = re.compile(r"^([TR])([0-9A-Fa-f]{8})([0-8])([0-9A-Fa-f]*)$")
BITRATES = {125000: 4, 250000: 5, 500000: 6, 1000000: 8}
MAX_LINE = 1024
BLOCK = 15 * 7


class CanFrame:
    __slots__ = ("can_id", "data", "extended", "remote")

    def __init__(self, can_id: int, data: bytes = b"", extended: bool = False,
                 remote: bool = False):
        self.can_id = int(can_id)
        self.data = bytes(data)
        self.extended = bool(extended)
        self.remote = bool(remote)

    def __eq__(self, other):
        return (isinstance(other, CanFrame)
                and (self.can_id, self.data, self.extended, self.remote)
                == (other.can_id, other.data, other.extended, other.remote))

    def __repr__(self):
        return (f"CanFrame(0x{self.can_id:X}, {self.data!r}, "
                f"extended={self.extended}, remote={self.remote})")


def encode_frame(frame: CanFrame) -> str:
    """Encode one frame into a SLCAN ASCII line (no trailing CR).

    SLCAN prefixes: t=standard data, r=standard remote, T=extended data,
    R=extended remote.
    """
    if not 0 <= frame.can_id <= (0x1FFFFFFF if frame.extended else 0x7FF):
        raise ValueError("CAN ID 超出范围")
    if len(frame.data) > 8 or (frame.remote and frame.data):
        raise ValueError("经典 CAN 帧数据长度非法")
    if frame.extended:
        prefix = "R" if frame.remote else "T"
    else:
        prefix = "r" if frame.remote else "t"
    width = 8 if frame.extended else 3
    dlc = 0 if frame.remote else len(frame.data)
    return f"{prefix}{frame.can_id:0{width}X}{dlc:X}" + frame.data.hex().upper()


def parse_line(line: str):
    """Parse one SLCAN line; returns CanFrame, or None for non-frame lines
    (CR/LF, commands like 'O'/'C', status like OK/NOPE..., malformed frames)."""
    text = line.strip().rstrip("\r")
    if not text:
        return None
    extended = text[0] in ("T", "R")
    remote = text[0] in ("r", "R")
    match = (EXTENDED_RE if extended else FRAME_RE).match(text)
    if match is None:
        return None
    _cmd, id_hex, dlc_hex, data_hex = match.groups()
    dlc = int(dlc_hex)
    try:
        data = bytes.fromhex(data_hex) if data_hex else b""
    except ValueError:
        return None
    expected = 0 if remote else dlc
    if len(data) != expected:
        return None
    can_id = int(id_hex, 16)
    if can_id > (0x1FFFFFFF if extended else 0x7FF):
        return None
    return CanFrame(can_id, data, extended=extended, remote=remote)


def fragment(raw: bytes, seq: int, can_id: int) -> list[CanFrame]:
    if not (1 <= len(raw) <= MAX_LINE and raw.endswith(b"\n") and b"\n" not in raw[:-1]):
        raise ValueError("CAN 只支持一行、最长 1024 字节的 JSON（含换行）")
    frames = []
    control = (seq & 15) << 4
    for start in range(0, len(raw), BLOCK):
        header = bytes([control]) + len(raw).to_bytes(2, "little")
        if start:
            header += start.to_bytes(2, "little")
        frames.append(CanFrame(can_id, header))
        for offset in range(start, min(len(raw), start + BLOCK), 7):
            part = (offset - start) // 7 + 1
            frames.append(CanFrame(can_id, bytes([control | part]) + raw[offset:offset + 7]))
    return frames


class Reassembler:
    def __init__(self, can_id: int):
        self.can_id = can_id
        self.data = bytearray()
        self.length = 0
        self.seq = self.part = 0
        self.deadline = 0.0

    def feed(self, frame: CanFrame) -> bytes | None:
        if frame.can_id != self.can_id or frame.extended or frame.remote or not frame.data:
            return None
        now = time.monotonic()
        data = frame.data
        seq, part = divmod(data[0], 16)
        if part == 0 and len(data) == 3:
            self.data.clear()
            size = int.from_bytes(data[1:], "little")
            self.length = size if 1 <= size <= MAX_LINE else 0
            self.seq, self.part, self.deadline = seq, 1, now + 0.5
            return None
        if not self.length or seq != self.seq or part != self.part or now > self.deadline:
            self.length = 0
            return None
        if part == 0:
            if (len(data) != 5 or int.from_bytes(data[1:3], "little") != self.length
                    or int.from_bytes(data[3:], "little") != len(self.data)):
                self.length = 0
                return None
        else:
            if len(data) != 1 + min(7, self.length - len(self.data)):
                self.length = 0
                return None
            self.data.extend(data[1:])
            if len(self.data) == self.length:
                self.length = 0
                if self.data.endswith(b"\n") and b"\n" not in self.data[:-1]:
                    return bytes(self.data)
        self.part = (part + 1) % 16
        return None


class CanAdapter:
    """SLCAN device session. Open only after C, Sx and O replies."""
    def __init__(self, bitrate: int):
        if bitrate not in BITRATES:
            raise ValueError("不支持的 CAN 速率")
        self.bitrate = bitrate
        self.commands = [f"S{BITRATES[bitrate]}\r".encode(), b"O\r"]
        self.ready = False
        self.deadline = 0.0
        self.buffer = bytearray()
        self.rx = Reassembler(0x621)
        self.seq = 0

    def start(self) -> bytes:
        self.deadline = time.monotonic() + 2
        return b"C\r"

    def encode(self, raw: bytes) -> bytes:
        frames = fragment(raw, self.seq, 0x620)
        self.seq = (self.seq + 1) % 16
        return "".join(encode_frame(f) + "\r" for f in frames).encode("ascii")

    def feed(self, chunk: bytes, write):
        for byte in chunk:
            if byte == 7:
                # Some adapters reject C when already closed.
                if len(self.commands) != 2:
                    raise ValueError("SLCAN 适配器拒绝命令或发送失败")
                byte = 13
            if byte == 10:
                continue
            if byte != 13:
                if len(self.buffer) >= 64:
                    raise ValueError("SLCAN 报文超长，请检查串口速率")
                self.buffer.append(byte)
                continue
            line = self.buffer.decode("ascii", errors="replace")
            self.buffer.clear()
            if not self.ready:
                if line:
                    continue
                if self.commands:
                    write(self.commands.pop(0))
                else:
                    self.ready = True
                continue
            frame = parse_line(line)
            if frame is not None:
                sample = self.rx.feed(frame)
                if sample is not None:
                    yield sample
