"""Hardware the display unit drives during a firmware update (docs/firmware-update.md).

The DISPLAY CPU is the programmer for every processor in the radio.  It holds
the others in reset with a handful of port pins, switches its fast UART
(SCIF5) between MAIN, the IF DSP and the SDR module, and talks to each
target's own loader.  This module is the wiring between `Radio`'s machines for
that: the control pins, the UART switch, a model of the H8SX's built-in boot
program (which is in mask ROM, not in any update file), and the restart at the
end.  The display's own flash is in sim/ftdx10sim/spibsc.py.

Pin functions are inferred from what DISPLAY V01-06 does with them (function
addresses in the document); they have not been checked against the schematic.

    P7.10  MAIN reset, 1 = held in reset            (0x20101c00)
    P10.4  MAIN mode pin, 1 = boot mode at reset    (0x20101c18)
    P7.11  set before every update and at restart   (0x201004d0); power hold, assumed
    P2.6   reset of DSP / AFCPU / SDR side, 1 = reset (0x20101ce8)
    P10.6  AFCPU boot-mode pin                      (0x20101c48)
    P11.0  SDR module reset pulse                   (0x20101cd0)
    P2.4, P2.5, P10.1  SCIF5 switch (0x20101c78): none set = MAIN,
           P10.1 = SDR module, P2.5 = IF DSP, P2.4 = a second DSP (not fitted)
"""
import collections
import os
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACK = 0x06


class H8sxBootRom:
    """The H8SX's SCI boot-mode program, as documented by Renesas ("Standard
    serial communication interface specifications for boot mode" in the
    H8SX/1600-series hardware manuals): bit-rate matching, the inquiry and
    selection commands, then programming of the user MAT in 128-byte units.

    This is a model of a documented interface, not of code we have.  Assumed,
    because the exact device is not known and the display firmware does not
    care: the device code and name returned by the inquiry, one clock mode,
    a 512 KiB user MAT (the display allocates 0x80000 bytes for it).  Entering
    the programming state erases the whole user MAT, as the real ROM does.
    `send(data, delay)` is given the time the reply takes; the figures are
    round assumptions (the display allows 1 s per block and 10 s for the
    erase).  The delay matters: the display's driver discards what arrives
    while it is still sending, so a reply with none at all is lost."""

    USER_MAT = 0x80000
    UNIT = 128
    T_REPLY, T_PROGRAM, T_ERASE = 0.001, 0.003, 0.5     # seconds, assumed
    DEVICE = b"0a00"                    # assumed 4-character device code
    NAME = b"H8SX/16xx"                 # assumed

    def __init__(self, send, flash=None):
        self._send = send               # callable(bytes, delay): to the host
        self.flash = bytearray(flash if flash is not None else b"\xFF" * self.USER_MAT)
        self.flash += b"\xFF" * (self.USER_MAT - len(self.flash))
        self.log = []                   # (command, detail) in order
        self.blocks = 0
        self.reset()

    def reset(self):
        self.state = "match"            # match -> sync -> inquiry -> rate -> prog -> write
        self.buf = bytearray()
        self.status = 0x11
        self.error = 0
        self.erased = False
        self.done = False

    def send(self, data, delay=None):
        self._send(bytes(data), self.T_REPLY if delay is None else delay)

    @staticmethod
    def _sum(data):
        return bytes(data) + bytes([-sum(data) & 0xFF])

    def rx(self, b):
        st = self.state
        if st == "match":               # the host sends 00 until it is answered
            if b == 0x00:
                self.send(b"\x00")
                self.state = "sync"
            return
        if st == "sync":
            if b == 0x55:
                self.send(b"\xE6")
                self.state = "inquiry"
                self.log.append(("sync", None))
            elif b != 0x00:
                self.send(b"\xFF")
            return
        if st == "rate":                # the host confirms at the new bit rate
            if b == ACK:
                self.send(bytes([ACK]))
                self.state = "inquiry"
                self.status = 0x1F
            return
        self.buf.append(b)
        need = self._need()
        if need is None or len(self.buf) < need:
            return
        cmd, self.buf = bytes(self.buf), bytearray()
        self._command(cmd)

    def _need(self):
        """Length of the command whose first bytes are in the buffer."""
        c = self.buf[0]
        if c in (0x10, 0x11, 0x3F):                 # command, size, data, sum
            return None if len(self.buf) < 2 else self.buf[1] + 3
        if c == 0x50 and self.state == "write":     # command, address, data or nothing, sum
            if len(self.buf) < 5:
                return None
            return 6 if bytes(self.buf[1:5]) == b"\xFF" * 4 else 6 + self.UNIT
        return 1

    def _command(self, cmd):
        c = cmd[0]
        if len(cmd) > 1 and sum(cmd) & 0xFF:
            self.error = 0x11                       # sum check error
            self.send(bytes([0x80 | c if c != 0x50 else 0xD0, 0x11]))
            self.log.append((c, "sum error"))
            return
        if c == 0x20:                               # supported device inquiry
            body = bytes([1, len(self.DEVICE) + len(self.NAME)]) + self.DEVICE + self.NAME
            self.send(self._sum(bytes([0x30, len(body)]) + body))
        elif c == 0x10:                             # device selection
            self.status = 0x12
            self.send(bytes([ACK]))
        elif c == 0x21:                             # clock mode inquiry
            self.send(self._sum(bytes([0x31, 1, 0])))
        elif c == 0x11:                             # clock mode selection
            self.status = 0x13
            self.send(bytes([ACK]))
        elif c == 0x25:                             # user MAT information
            self.send(self._sum(bytes([0x35, 9, 1]) + (0).to_bytes(4, "big") + (self.USER_MAT - 1).to_bytes(4, "big")))
        elif c == 0x27:                             # programming unit inquiry
            self.send(self._sum(bytes([0x37, 2]) + self.UNIT.to_bytes(2, "big")))
        elif c == 0x3F:                             # new bit rate selection
            self.rate = int.from_bytes(cmd[2:4], "big") * 100
            self.send(bytes([ACK]))
            self.state = "rate"
            self.log.append((c, self.rate))
            return
        elif c == 0x40:                             # to the programming/erasure state: erases the MATs
            self.flash[:] = b"\xFF" * self.USER_MAT
            self.erased = True
            self.state = "prog"
            self.status = 0x3F
            self.send(bytes([ACK]), self.T_ERASE)
        elif c == 0x4F:                             # boot program status inquiry
            self.send(self._sum(bytes([0x5F, 2, self.status, self.error])))
        elif c in (0x4C, 0x4D) and self.state != "inquiry":     # user boot MAT / user MAT blank check
            blank = c == 0x4C or all(v == 0xFF for v in self.flash)
            self.send(bytes([ACK]) if blank else bytes([0x80 | c, 0x52]))
        elif c in (0x42, 0x43) and self.state == "prog":        # user boot MAT / user MAT programming selection
            self.target = c
            self.state = "write"
            self.status = 0x4F
            self.send(bytes([ACK]))
        elif c == 0x50 and self.state == "write":
            addr = int.from_bytes(cmd[1:5], "big")
            if addr == 0xFFFFFFFF:                  # end of programming
                self.state = "prog"
                self.status = 0x3F
                self.done = True
                self.send(bytes([ACK]))
            elif addr % self.UNIT or addr + self.UNIT > self.USER_MAT:
                self.error = 0x2A                   # address error
                self.send(b"\xD0\x2A")
            else:
                if self.target == 0x43:
                    for i, v in enumerate(cmd[5:5 + self.UNIT]):
                        self.flash[addr + i] &= v   # flash bits only clear
                self.blocks += 1
                self.send(bytes([ACK]), self.T_PROGRAM)
                return                              # not logged one by one
        else:
            self.error = 0x21                       # command error
            self.send(bytes([0x80, c]))
            self.log.append((c, "rejected"))
            return
        self.log.append((c, None))


class Watchdog:
    """The RZ/A1 watchdog, as far as the display uses it: the firmware restarts
    itself by enabling a watchdog reset (WRCSR.RSTE) and starting the counter
    close to overflow (0x20100268).  A reset is reported, not performed: the
    caller builds the machines again (see `reboot`)."""

    def __init__(self, cpg):
        self.reset = False
        write = cpg.write

        def hooked(addr, size, value):
            write(addr, size, value)
            off = addr - cpg.base
            # WTCSR written with WT/IT = 1 and TME = 1 while WRCSR.RSTE is set.
            # The firmware loads the counter with 0xFF first, so the overflow
            # follows within a counter clock; it is taken as immediate.
            if off == 0 and value >> 8 == 0xA5 and value & 0x60 == 0x60 and cpg.r.get(4, 0) & 0x40:
                self.reset = True
        cpg.write = hooked


class UpdateHardware:
    def __init__(self, radio):
        self.r = r = radio
        d = r.disp
        self.main_reset = False
        self.main_boot = False          # MAIN is running its boot program
        self.main_restarted = False     # MAIN was released into its (new) firmware
        self.periph_reset = False
        self.mux = "main"
        self.events = []                # (time, text)
        self._replies = collections.deque()        # (time due, bytes) from the boot program to SCIF5
        self.rom = H8sxBootRom(lambda data, delay: self._replies.append((d.now + delay, data)), flash=r.main_flash)
        self.wdt = Watchdog(next(dev for dev in d.devices if dev.name == "CPG"))
        self.unrouted = 0
        prev = d.ports.on_output

        def on_output(port, value, changed):
            if prev:
                prev(port, value, changed)
            self._pins(port, value, changed)
        d.ports.on_output = on_output
        self._to_main = d.uart[5].on_tx
        d.uart[5].on_tx = self._scif5_tx
        d.tickers.append(self._tick)

    def _note(self, text):
        self.events.append((self.r.disp.now, text))
        if self.r.verbose:
            print(f"[{self.r.disp.now:9.4f}] update: {text}", file=sys.stderr)

    # ---- pins ----------------------------------------------------------
    def _pins(self, port, value, changed):
        latch = self.r.disp.ports.latch
        if port == 7 and changed & 0x400:
            if value & 0x400:
                self.main_reset = True
                self.main_boot = False
                self.r.main.held = True
                self._note("MAIN reset asserted")
            else:
                self.main_reset = False
                if latch[10] & 0x10:
                    self.main_boot = True
                    self.rom.reset()
                    self._note("MAIN released in boot mode")
                else:
                    # MAIN restarts in its firmware.  The machines are rebuilt
                    # when the display's watchdog reset follows (reboot()).
                    self.main_restarted = True
                    self._note("MAIN released in user mode")
        if port == 2 and changed & 0x40:
            self.periph_reset = bool(value & 0x40)
            self._note("DSP/AFCPU/SDR reset " + ("asserted" if self.periph_reset else "released"))
        if port in (2, 10) and (changed & (0x30 if port == 2 else 0x02)):
            mux = "dsp2" if latch[2] & 0x10 else "dsp" if latch[2] & 0x20 else "sdr" if latch[10] & 0x02 else "main"
            if mux != self.mux:
                self.mux = mux
                self._note(f"SCIF5 switched to {mux}")
        if port == 11 and changed & 0x01:
            self._note("SDR reset " + ("asserted" if value & 1 else "released"))
        if port == 10 and changed & 0x40:
            self._note("AFCPU boot-mode pin " + ("high" if value & 0x40 else "low"))

    # ---- the display's fast UART --------------------------------------
    def _scif5_tx(self, b):
        if self.mux == "main":
            if self.main_boot:
                self.r.log.append((self.r.disp.now, "boot", "D>M", b))
                self.rom.rx(b)
            elif not self.r.main.held:
                self._to_main(b)
            else:
                self.unrouted += 1
        else:
            self.unrouted += 1          # DSP and SDR update links: not modelled

    def _tick(self, now=None):
        q = self._replies
        while q and q[0][0] <= self.r.disp.now:
            self.r.disp.uart[5].feed(q.popleft()[1])
        if self.wdt.reset and not self.r.disp.stopped:
            self._note("display watchdog reset")
            self.r.disp.stopped = "watchdog reset"


def slot_header(image):
    """The 20-byte record the display writes for an application slot
    (0x2015f750): magic, length, two zero words, CRC-32 of the image."""
    return (0x11111111).to_bytes(4, "little") + len(image).to_bytes(4, "little") + bytes(8) + \
        zlib.crc32(image).to_bytes(4, "little")


SLOTS = ((1, 0x3E0000, 0x400000), (2, 0x3F0000, 0xA00000))      # id, header, image (0x20115c10)


def flash_slots(flash):
    """Valid application slots in a display flash image: [(id, image bytes)]."""
    out = []
    for ident, hdr, base in SLOTS:
        h = bytes(flash[hdr:hdr + 20])
        size = int.from_bytes(h[4:8], "little")
        if h[:4] == b"\x11" * 4 and 0 < size <= 0x600000:
            image = bytes(flash[base:base + size])
            if zlib.crc32(image) == int.from_bytes(h[16:20], "little"):
                out.append((ident, image))
    return out


def reboot(radio, **kw):
    """What the radio is after the restart that ends an update: a new `Radio`
    whose MAIN runs the contents of its flash and whose display runs the
    application found in its boot flash.

    The display's first-stage loader is not in the update files, so this
    stands in for it, with the behaviour inferred from the application: an
    application slot is valid if its header has the magic and the CRC matches,
    and the application is loaded to its link address in RAM.  With no valid
    slot the stock image is used (as when the flash was never written)."""
    from cosim import Radio
    flash = bytes(radio.disp.flash_mem)
    slots = flash_slots(flash)
    image = slots[0][1] if slots else None
    main = bytes(radio.fw.rom.flash) if radio.fw.rom.erased else radio.main_flash
    nv = bytes(bytearray(radio.main.nvram))
    args = dict(radio.ctor_args)
    args.update(kw)
    args.update(nvram=nv, main_flash=main, display_image=image, display_flash=flash)
    if radio.sd:
        radio.sd.close()
    return Radio(**args)
