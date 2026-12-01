"""RZ/A1 12-bit ADC (E8005800): fixed per-channel values.

The firmware samples all eight inputs at 1 kHz.  It also contains a scan routine
for a 4-wire panel wired straight to AN2/AN5, but on this board touch goes
through the TSC2003 (see touch.py), so the inputs just read `ch[n]`."""
from .machine import Device


class ADC(Device):
    base = 0xE8005800
    size = 0x100
    name = "ADC"

    def __init__(self):
        self.ch = [0] * 8            # raw 12-bit values
        self.r = {}

    def read(self, addr, size):
        off = addr - self.base
        if off < 0x10:
            return (self.ch[off >> 1] << 4) & 0xFFFF
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        self.r[addr - self.base] = value
