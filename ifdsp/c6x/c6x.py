"""ctypes wrapper for libc6x.so (one CPU per process: the core keeps global state)."""
import ctypes
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
STOP_BUDGET, STOP_TRAP, STOP_REQUEST, STOP_BREAK = 1, 2, 3, 4
IO_READ = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int)
IO_WRITE = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
CTRL = ["amr", "csr", "ifr", "isr", "icr", "ier", "istp", "irp", "nrp", "tscl", "tsch", "ilc", "rilc",
        "rep", "pce1", "dnum", "fadcr", "faucr", "fmcr", "ssr", "gplya", "gplyb", "gfpgfr", "dier",
        "tsr", "itsr", "ntsr", "ecr", "efr", "ierr"]


def regnum(name):
    name = name.lower()
    if name in CTRL:
        return 64 + CTRL.index(name)
    return (32 if name[0] == "b" else 0) + int(name[1:])


class C6x:
    def __init__(self, io_read=None, io_write=None, lib=None):
        self.lib = L = ctypes.CDLL(lib or os.path.join(HERE, "libc6x.so"))
        L.c6x_add_ram.restype = ctypes.c_void_p
        L.c6x_add_ram.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        L.c6x_alias_ram.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        L.c6x_run.argtypes = [ctypes.c_uint64]
        L.c6x_cycles.restype = ctypes.c_uint64
        L.c6x_reg.restype = ctypes.c_uint32
        L.c6x_get_pc.restype = ctypes.c_uint32
        L.c6x_peek.restype = ctypes.c_uint32
        L.c6x_peek.argtypes = [ctypes.c_uint32, ctypes.c_int]
        L.c6x_poke.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        L.c6x_trap.restype = ctypes.c_char_p
        L.c6x_set_program.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        L.c6x_set_reg.argtypes = [ctypes.c_int, ctypes.c_uint32]
        L.c6x_set_pc.argtypes = [ctypes.c_uint32]
        L.c6x_set_breakpoint.argtypes = [ctypes.c_uint32]
        L.c6x_reset()
        self._rams = {}
        self._io = (IO_READ(io_read or (lambda a, s: 0)), IO_WRITE(io_write or (lambda a, s, v: None)))
        L.c6x_set_io(*self._io)

    def add_ram(self, base, size):
        p = self.lib.c6x_add_ram(base, size)
        if not p:
            raise MemoryError("too many RAM blocks")
        self._rams[base] = (ctypes.c_uint8 * size).from_address(p)
        return self._rams[base]

    def alias(self, base, of_base):
        self.lib.c6x_alias_ram(base, of_base)

    def load_program(self, pre_path):
        data = open(pre_path, "rb").read()
        base, slots = struct.unpack_from("<II", data)
        self._prog = ctypes.create_string_buffer(data[8:], len(data) - 8)
        self.lib.c6x_set_program(base, slots, ctypes.cast(self._prog, ctypes.c_void_p))
        return base, slots

    def write(self, addr, data):
        for base, buf in self._rams.items():
            if base <= addr and addr + len(data) <= base + len(buf):
                ctypes.memmove(ctypes.addressof(buf) + addr - base, bytes(data), len(data))
                return
        raise ValueError(f"{addr:#x} is not RAM")

    def read(self, addr, n):
        for base, buf in self._rams.items():
            if base <= addr and addr + n <= base + len(buf):
                return bytes(buf[addr - base:addr - base + n])
        raise ValueError(f"{addr:#x} is not RAM")

    def run(self, cycles):
        return self.lib.c6x_run(cycles)

    def reg(self, name):
        return self.lib.c6x_reg(regnum(name) if isinstance(name, str) else name)

    def set_reg(self, name, value):
        self.lib.c6x_set_reg(regnum(name) if isinstance(name, str) else name, value & 0xFFFFFFFF)

    @property
    def pc(self):
        return self.lib.c6x_get_pc()

    @pc.setter
    def pc(self, v):
        self.lib.c6x_set_pc(v)

    @property
    def cycles(self):
        return self.lib.c6x_cycles()

    def irq(self, n):
        self.lib.c6x_irq(n)

    def trap(self):
        return self.lib.c6x_trap().decode()

    def history(self, n=16):
        buf = (ctypes.c_uint32 * n)()
        k = self.lib.c6x_history(buf, n)
        return list(buf[:k])

    def watch(self, lo, hi):
        """Start recording which instructions read or write data in [lo, hi)."""
        self.lib.c6x_watch(lo, hi)

    def watch_hits(self):
        """-> [(pc, first address, count, is_write)].  Stores are attributed to the
        last instruction executed in their cycle, which is usually the store."""
        buf = (ctypes.c_uint32 * 256)()
        n = self.lib.c6x_watch_hits(buf, 64)
        return [(buf[4 * k], buf[4 * k + 1], buf[4 * k + 2], bool(buf[4 * k + 3])) for k in range(n)]

    def dump(self):
        rows = [f"pc={self.pc:08x} cycle={self.cycles}"]
        for side, off in (("a", 0), ("b", 32)):
            for lo in (0, 16):
                rows.append(" ".join(f"{side}{i}={self.reg(off + i):08x}" for i in range(lo, lo + 16)))
        return "\n".join(rows)
