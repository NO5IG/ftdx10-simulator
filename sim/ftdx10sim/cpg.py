"""RZ/A1 CPG / WDT / standby block: register store with the few status mirrors the firmware polls."""
from .machine import Device


class CPG(Device):
    base = 0xFCFE0000
    size = 0x900
    name = "CPG"

    def __init__(self):
        self.r = {}

    def read(self, addr, size):
        off = addr - self.base
        if off == 0x44:                 # status bits follow the request bits in +0x34
            return self.r.get(0x34, 0)
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        self.r[addr - self.base] = value
