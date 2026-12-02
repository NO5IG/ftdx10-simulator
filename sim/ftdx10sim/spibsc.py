"""SPI multi-I/O bus controller (SPIBSC0 @ 3FEFA000) and the serial NOR flash on it.

The display unit boots from this flash; the firmware also reads it through the
controller's memory-mapped window at 0x18000000 and rewrites it during a
firmware update (docs/firmware-update.md).  The window is backed by the same
buffer as the chip, so what is programmed is immediately readable there.

Only what DISPLAY V01-06 uses is modelled:

* the controller's manual ("SPI operating") mode with data-only transfers: the
  firmware puts everything, opcode included, in SMWDR0 and uses SMENR.SPIDE to
  say whether 8, 16 or 32 bits go out, with SMCR.SSLKP keeping the chip
  selected between transfers (driver at 0x20104770 write, 0x20104980 read);
* a 25-series NOR command set: 06 WREN, 04 WRDI, 05 RDSR, 35 RDSR2/RDCR,
  9F RDID, 0B/03 READ, 02 PP (256-byte pages, bits only clear), D8 64 KiB
  erase, 20 4 KiB erase, 98 global unprotect, 01 WRSR.

Assumptions: the part is 16 MiB with 3-byte addresses (the firmware sends three
and keeps everything below 0xE00000); its identity (RDID) is not known and is
never checked by this firmware, so a generic value is returned.  Erase and
program complete at once (RDSR.WIP is never seen set).  The two-chip
("dual") arrangement the driver also supports is not modelled; a write that
selects it is reported.
"""
import sys

from .machine import Device

FLASH_BASE = 0x18000000
FLASH_SIZE = 16 << 20

SMCR, SMCMR, SMADR, SMOPR, SMENR = 0x20, 0x24, 0x28, 0x2C, 0x30
SMRDR0, SMRDR1, SMWDR0, SMWDR1, CMNSR = 0x38, 0x3C, 0x40, 0x44, 0x48
SPIE, SPIWE, SPIRE, SSLKP = 1, 2, 4, 0x100
TEND, SSLF = 1, 2


class SerialFlash:
    """25-series SPI NOR.  `mem` is any writable buffer of the chip's size."""

    def __init__(self, mem, size=FLASH_SIZE, jedec=b"\xC2\x20\x18"):
        self.mem = mem
        self.size = size
        self.jedec = jedec              # assumed; the firmware never reads it
        self.wel = False
        self.cmd = None                 # bytes of the command in progress
        self.addr = 0
        self.page = None                # (address, bytearray) being collected by PP
        self.log = []                   # (opcode, address) of every erase and program
        self.unknown = set()
        self.on_change = None           # callback(addr, length) after erase/program

    # chip select released: commands that act on deselect do so here
    def deselect(self):
        c = self.cmd
        self.cmd = None
        if not c:
            return
        op = c[0]
        if op == 0x06:
            self.wel = True
        elif op == 0x04:
            self.wel = False
        elif op in (0xD8, 0x20) and len(c) >= 4 and self.wel:
            span = 0x10000 if op == 0xD8 else 0x1000
            a = (int.from_bytes(c[1:4], "big") % self.size) & ~(span - 1)
            self.mem[a:a + span] = b"\xFF" * span
            self.log.append((op, a))
            self.wel = False
            if self.on_change:
                self.on_change(a, span)
        elif op == 0x02 and len(c) > 4 and self.wel:
            a = int.from_bytes(c[1:4], "big") % self.size
            data = c[4:]
            if len(data) > 256:         # only the last 256 bytes are kept, as on the part
                data = data[-256:]
            base, off = a & ~0xFF, a & 0xFF
            for i, b in enumerate(data):
                p = base | ((off + i) & 0xFF)       # wraps inside the page
                self.mem[p] &= b
            self.log.append((op, a))
            self.wel = False
            if self.on_change:
                self.on_change(base, 256)
        elif op in (0x98, 0x01):
            self.wel = False

    def xfer(self, out):
        """One byte each way."""
        c = self.cmd
        if c is None:
            c = self.cmd = bytearray()
        c.append(out)
        op, n = c[0], len(c)
        if n == 1:
            if op not in (0x06, 0x04, 0x05, 0x35, 0x9F, 0x0B, 0x03, 0x02, 0xD8, 0x20, 0x98, 0x01, 0x70):
                if op not in self.unknown:
                    self.unknown.add(op)
                    print(f"[flash] unmodelled opcode {op:02x}", file=sys.stderr)
            return 0xFF
        if op == 0x05:
            return 0x02 if self.wel else 0x00       # WIP never set: operations are instantaneous
        if op == 0x35:
            return 0x00
        if op == 0x70:
            return 0x80                             # flag status: ready
        if op == 0x9F:
            return self.jedec[(n - 2) % len(self.jedec)]
        if op in (0x0B, 0x03):
            first = 5 if op == 0x0B else 4          # opcode, 3 address bytes, (dummy)
            if n == 4:
                self.addr = int.from_bytes(c[1:4], "big")
            if n > first:
                v = self.mem[self.addr % self.size]
                self.addr += 1
                del c[4:]                           # keep the buffer short on long reads
                c.extend(b"\0" * (first - 4 + 1))
                return v
            return 0xFF
        return 0xFF


class SPIBSC(Device):
    size = 0x100
    name = "SPIBSC"

    def __init__(self, flash, base=0x3FEFA000):
        self.base = base
        self.flash = flash
        self.r = {}
        self.rd = [0, 0]
        self.selected = False
        self.tick_at = float("inf")     # nothing to do between register accesses

    def read(self, addr, size):
        off = addr - self.base
        if off == CMNSR:
            return TEND | (SSLF if self.selected else 0)    # transfers complete at once; SSLF = chip selected
        if off in (SMRDR0, SMRDR1):
            return self.rd[(off - SMRDR0) >> 2]
        if off == 0x0C:
            return self.r.get(off, 0) & ~0x0200             # RCF reads 0
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        off = addr - self.base
        if off == SMCR:
            self.r[off] = value & ~SPIE
            if value & SPIE:
                self._transfer(value)
            return
        if off == 0x00 and value & 1 and not self.r.get(0, 0) & 1:
            print("[spibsc] two-chip (BSZ=1) mode selected: not modelled", file=sys.stderr)
        self.r[off] = value

    def _transfer(self, smcr):
        """A manual-mode transfer.  The firmware enables only the data phase;
        the opcode/address phases are done for completeness (single-bit)."""
        f = self.flash
        enr = self.r.get(SMENR, 0)
        out = bytearray()
        if enr & 0x4000:                                    # CDE: command
            out.append(self.r.get(SMCMR, 0) >> 16 & 0xFF)
        ade = enr >> 8 & 0xF                                # address bytes, MSB first
        if ade:
            a = self.r.get(SMADR, 0)
            n = {0x7: 3, 0xF: 4, 0xE: 3, 0xC: 2, 0x8: 1}.get(ade, 3)
            out += (a & (1 << 8 * n) - 1).to_bytes(n, "big")
        for b in out:
            f.xfer(b)
        self.selected = True
        nbytes = {0x8: 1, 0xC: 2, 0xF: 4}.get(enr & 0xF, 0)
        if nbytes:
            # Data registers are in transfer order from the low byte up: the
            # firmware writes SMWDR0 with a byte, halfword or word access of
            # the bytes as they lie in memory, and unpacks SMRDR0 the same way.
            w = self.r.get(SMWDR0, 0)
            got = 0
            for i in range(nbytes):
                o = (w >> 8 * i & 0xFF) if smcr & SPIWE else 0xFF
                v = f.xfer(o)
                got |= v << 8 * i
            if smcr & SPIRE:
                self.rd[0] = got
        if not smcr & SSLKP:
            self.selected = False
            f.deselect()
