"""RZ/A1 general purpose I/O ports (P0..P11 @ FCFE3000)."""
from .machine import Device


class Ports(Device):
    base = 0xFCFE3000
    size = 0x5000
    name = "PORT"

    def __init__(self, gic=None):
        self.gic = gic
        self.r = {}
        self.latch = [0] * 16          # Pn output latch
        self.pm = [0xFFFF] * 16        # 1 = input
        self.inputs = [0xFFFF] * 16    # external pin levels (pull-ups: idle high)
        self.on_output = None          # callback(port, value, changed_mask)

    # -- external API
    def set_pin(self, port, bit, level):
        """Drive an external pin.  Any edge requests the pin's TINT interrupt
        (416 + 16*port + bit); the GIC enable mask decides whether it is taken."""
        if bool(self.inputs[port] >> bit & 1) != bool(level) and self.gic is not None:
            self.gic.raise_irq(416 + 16 * port + bit)
        if level:
            self.inputs[port] |= 1 << bit
        else:
            self.inputs[port] &= ~(1 << bit)

    def pin_level(self, port, bit):
        """Level as driven by the SoC (output latch) or externally."""
        return (self._ppr(port) >> bit) & 1

    def _ppr(self, n):
        pm = self.pm[n]
        return (self.inputs[n] & pm) | (self.latch[n] & ~pm & 0xFFFF)

    def _set_latch(self, n, value):
        old = self.latch[n]
        self.latch[n] = value & 0xFFFF
        if self.on_output and old != self.latch[n]:
            self.on_output(n, self.latch[n], old ^ self.latch[n])

    def read(self, addr, size):
        off = addr - self.base
        n = (off & 0xFF) >> 2
        grp = off & ~0xFF
        if n < 16 and not off & 3:
            if grp == 0x000:
                return self.latch[n]
            if grp == 0x200:
                return self._ppr(n)
            if grp == 0x300:
                return self.pm[n]
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        off = addr - self.base
        n = (off & 0xFF) >> 2
        grp = off & ~0xFF
        if n < 16 and not off & 3:
            if grp == 0x000:
                self._set_latch(n, value)
                return
            if grp == 0x100:               # PSRn: mask<<16 | value
                mask = value >> 16
                self._set_latch(n, (self.latch[n] & ~mask) | (value & mask))
                return
            if grp == 0x300:
                self.pm[n] = value & 0xFFFF
                return
            if grp == 0x800:               # PMSRn
                mask = value >> 16
                self.pm[n] = (self.pm[n] & ~mask) | (value & mask)
                return
        self.r[off] = value
