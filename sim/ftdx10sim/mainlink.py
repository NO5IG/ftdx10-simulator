"""A stand-in for the radio's MAIN CPU on the display unit's two serial links.

Slow link  (SCIF4, 38400 baud): at boot the display polls with 0xF0 until it
gets five 2-byte replies, then sends 3-byte messages.

Fast link  (SCIF5, 115200 baud): framed messages
    [type] [payload: LEN[type] bytes] [checksum = sum(type+payload) & 0xFF]
answered with ACK (0x06) or NAK (0x15).  Message 0x60 is the power-on status
block; until the display receives a valid one it stays dark, and if nothing
answers on the slow link it falls into its firmware-update screen.
"""
import collections
import sys

ACK, NAK, ESC = 0x06, 0x15, 0x1B

# type -> payload length, from the table the firmware keeps at 0x20450048
LEN = {
    0x20: 146, 0x23: 53, 0x30: 165, 0x31: 155, 0x37: 569, 0x38: 349, 0x39: 226,
    0x3A: 155, 0x3F: 3, 0x40: 500, 0x41: 319, 0x43: 33, 0x44: 5, 0x45: 261,
    0x42: 248, 0x50: 238, 0x60: 175, 0x62: 400, 0x64: 1, 0x65: 8, 0x70: 220,
    0x7A: 3, 0x7B: 3, 0x7C: 3, 0x7F: 3, 0xF0: 16, 0xE0: 2, 0xE2: 5, 0xE4: 3,
    0xE5: 3, 0xE6: 3, 0xE7: 8, 0xE8: 8, 0xE1: 10, 0xE3: 8, 0xFA: 1,
}


def frame(mtype, payload=b""):
    n = LEN[mtype]
    payload = bytes(payload).ljust(n, b"\0")[:n]
    body = bytes([mtype]) + payload
    return body + bytes([sum(body) & 0xFF])


def default_settings():
    """The 146-byte settings block (payload of 0x20, embedded in 0x60 at +14).

    Only fields the firmware range-checks are given non-zero values."""
    s = bytearray(146)
    s[25] = 1          # u16 BE @24: 1..320
    s[27] = 1          # u16 BE @26: 1..320
    s[28] = 5          # 5..130
    s[33] = 30         # 30..105
    return s


def default_status():
    p = bytearray(LEN[0x60])
    p[0] = 0x00        # 0xFx here means "enter firmware update"
    p[14:14 + 146] = default_settings()
    return p


class MainCPU:
    def __init__(self, machine, slow, fast, verbose=False):
        self.m = machine
        self.slow = slow
        self.fast = fast
        self.verbose = verbose
        self.status = default_status()
        self.slow_polls = 0
        self.slow_rx = bytearray()
        self.buf = bytearray()
        self.frames = []            # (time, type, payload) received from display
        self.acks = 0
        self.naks = 0
        self.sent_status = False
        self.hello = 0
        self.outbox = collections.deque()
        self.quiet_until = 0.0
        self.awaiting_ack = False
        self.ack_deadline = 0.0
        self.last_sent = None
        self.handlers = {}          # type -> callable(payload)
        slow.on_tx = self._slow_byte
        fast.on_tx = self._fast_byte

    def log(self, msg):
        if self.verbose:
            print(f"[main {self.m.now:8.3f}] {msg}", file=sys.stderr)

    # -- slow link
    def _slow_byte(self, b):
        if b == 0xF0 and self.slow_polls < 5 and not self.slow_rx:
            self.slow_polls += 1
            self.slow.feed(b"\x01\x00")
            return
        self.slow_rx.append(b)
        if len(self.slow_rx) >= 3:
            self.log(f"slow rx {bytes(self.slow_rx).hex()}")
            del self.slow_rx[:]

    # -- fast link
    def send(self, mtype, payload=b""):
        """Queue a frame.  The display drops whatever follows an ACK in the same
        read, and wants one frame at a time, so frames are paced: each goes out
        a few ms after the line went quiet and after the previous one was ACKed."""
        self.outbox.append((mtype, frame(mtype, payload)))

    def tick(self, now):
        if not self.outbox or now < self.quiet_until:
            return
        if self.awaiting_ack and now < self.ack_deadline:
            return
        mtype, data = self.outbox.popleft()
        self.log(f"tx {mtype:02x} len={LEN[mtype]}")
        self.fast.feed(data)
        self.awaiting_ack = True
        self.last_sent = (mtype, data)
        self.ack_deadline = now + 0.5
        self.quiet_until = now + 0.005 + len(data) * 0.0001

    def _fast_byte(self, b):
        buf = self.buf
        if not buf:
            if b == ACK:
                self.acks += 1
                self.awaiting_ack = False
                return
            if b == NAK:
                self.naks += 1
                self.log("display NAK")
                self.awaiting_ack = False
                if self.last_sent and self.naks < 50:
                    self.outbox.appendleft(self.last_sent)
                return
            if b == ESC:
                return
            if b not in LEN:
                self.log(f"unknown type byte {b:02x}")
                return
        buf.append(b)
        need = LEN[buf[0]] + 2
        if len(buf) < need:
            return
        body, chk = bytes(buf[:-1]), buf[-1]
        del buf[:]
        if sum(body) & 0xFF != chk:
            self.log(f"bad checksum on type {body[0]:02x}")
            self.fast.feed(bytes([NAK]))
            return
        self.fast.feed(bytes([ACK]))
        self.quiet_until = max(self.quiet_until, self.m.now + 0.008)
        self._on_frame(body[0], body[1:])

    def _on_frame(self, mtype, payload):
        self.frames.append((self.m.now, mtype, payload))
        self.log(f"rx {mtype:02x} {payload[:32].hex()}{'...' if len(payload) > 32 else ''}")
        if mtype == 0xF0:
            # display announces itself (version/date) repeatedly; answer the
            # third one with the power-on status and retry if it gets NAKed
            self.hello += 1
            if not self.sent_status and self.hello >= 3:
                self.sent_status = True
                self.send(0x60, self.status)
        h = self.handlers.get(mtype)
        if h:
            h(payload)
