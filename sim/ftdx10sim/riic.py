"""RZ/A1 RIIC I2C master with pluggable slave models."""
import sys

from .machine import Device

TDRE, TEND, RDRF, NACKF, STOP, START = 0x80, 0x40, 0x20, 0x10, 0x08, 0x04


class I2CSlave:
    """Default register-pointer style slave (EEPROM-like)."""

    def __init__(self, name="slave", size=256, fill=0x00, addr_bytes=1):
        self.name = name
        self.mem = bytearray([fill]) * size
        self.addr_bytes = addr_bytes
        self.ptr = 0
        self._got = 0

    def start(self, read):
        if not read:
            self._got = 0

    def write(self, byte):
        if self._got < self.addr_bytes:
            self.ptr = byte if self._got == 0 else ((self.ptr << 8) | byte)
            self._got += 1
            self.ptr %= len(self.mem)
        else:
            self.mem[self.ptr] = byte
            self.ptr = (self.ptr + 1) % len(self.mem)
        return True     # ACK

    def read(self):
        v = self.mem[self.ptr]
        self.ptr = (self.ptr + 1) % len(self.mem)
        return v

    def stop(self):
        pass


class RIIC(Device):
    size = 0x100
    name = "RIIC"

    def __init__(self, base, irq_base, gic, channel=0, trace=False):
        self.base = base
        self.irq_base = irq_base    # TEI, RI, TI, SPI, STI, NAKI, ALI, TMOI
        self.gic = gic
        self.ch = channel
        self.trace = trace
        self.slaves = {}
        self.r = bytearray(0x100)
        self.sr2 = 0
        self.busy = False
        self.cur = None             # current slave
        self.reading = False
        self.expect_addr = False
        self.rx = 0
        self.log = []               # current transaction, for tracing
        self.unknown = set()

    def attach_slave(self, addr7, slave):
        self.slaves[addr7] = slave

    # -- helpers
    def _irqs(self):
        ier = self.r[0x1C]
        g = self.gic
        b = self.irq_base
        for bit, n in ((TEND, 0), (RDRF, 1), (TDRE, 2), (STOP, 3), (START, 4), (NACKF, 5)):
            if self.sr2 & bit and ier & bit:
                g.raise_irq(b + n)
            else:
                g.clear_irq(b + n)

    def _flush_log(self):
        if self.trace and self.log:
            print(f"[i2c{self.ch}] " + " ".join(self.log), file=sys.stderr)
        self.log = []

    def _tx(self, byte):
        if self.expect_addr:
            self.expect_addr = False
            a, rd = byte >> 1, byte & 1
            self.cur = self.slaves.get(a)
            self.reading = bool(rd)
            self.log.append(f"S {a:02x}{'R' if rd else 'W'}{'' if self.cur else '(nak)'}")
            if self.cur is None:
                if a not in self.unknown:
                    self.unknown.add(a)
                    print(f"[i2c{self.ch}] no device at 0x{a:02x} pc={self.m.pc:08x}", file=sys.stderr)
                self.sr2 |= NACKF | TEND | TDRE
                return
            self.cur.start(self.reading)
            if self.reading:
                self.sr2 |= RDRF            # dummy read kicks off reception
                self.sr2 &= ~(TDRE | TEND)
                self._first_rx = True
                return
        elif self.cur is not None:
            ok = self.cur.write(byte)
            self.log.append(f"{byte:02x}")
            if not ok:
                self.sr2 |= NACKF
        self.sr2 |= TDRE | TEND

    def read(self, addr, size):
        off = addr - self.base
        if off == 0x04:
            return (self.r[4] & 0x60) | (0x80 if self.busy else 0)
        if off == 0x24:
            return self.sr2
        if off == 0x40:                     # ICDRR
            if self._first_rx:
                self._first_rx = False
                v = 0xFF
            else:
                v = self.rx
            if self.cur is not None and self.reading and self.busy:
                self.rx = self.cur.read()
                self.log.append(f"<{self.rx:02x}")
                self.sr2 |= RDRF
            else:
                self.sr2 &= ~RDRF
            self._irqs()
            return v
        if off == 0x00:
            return self.r[0] | 0x03 | 0x10 | 0x20   # SDA/SCL high
        return self.r[off & 0xFF]

    def write(self, addr, size, value):
        off = addr - self.base
        value &= 0xFF
        if off == 0x04:
            self.r[4] = value & 0x60
            if value & 0x06:                # ST or RS
                self.busy = True
                self.expect_addr = True
                self.sr2 |= START | TDRE
                self.sr2 &= ~(TEND | NACKF | STOP | RDRF)
                self._first_rx = False
            if value & 0x08:                # SP
                if self.cur is not None:
                    self.cur.stop()
                self.cur = None
                self.busy = False
                self.reading = False
                self.sr2 |= STOP
                self.sr2 &= ~(TDRE | TEND)
                self.r[4] &= ~0x60
                self.log.append("P")
                self._flush_log()
        elif off == 0x24:
            self.sr2 &= value | TDRE        # flags are cleared by writing 0 (TDRE is read-only)
        elif off == 0x3C:
            self.sr2 &= ~(TDRE | TEND)
            self._tx(value)
        elif off == 0x00:
            self.r[0] = value
            if value & 0x40:                # IICRST
                self.sr2 = 0
                self.busy = False
        else:
            self.r[off & 0xFF] = value
        self._irqs()
