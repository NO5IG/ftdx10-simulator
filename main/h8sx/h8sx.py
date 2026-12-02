"""ctypes binding for libh8sx (H8SX CPU core derived from GDB's sim/h8300)."""
import ctypes
import os

R0, R1, R2, R3, R4, R5, R6, SP, CCR, PC, CYCLE, EXR, INST, TICK, MACH, MACL, SBR, VBR = range(18)
_RD = ctypes.CFUNCTYPE(ctypes.c_uint, ctypes.c_uint, ctypes.c_int)
_WR = ctypes.CFUNCTYPE(None, ctypes.c_uint, ctypes.c_int, ctypes.c_uint)


class H8SX:
    """One CPU instance per process (the core keeps global state)."""

    def __init__(self, io_read, io_write):
        here = os.path.dirname(os.path.abspath(__file__))
        self.lib = lib = ctypes.CDLL(os.path.join(here, "libh8sx.so"))
        self._rd, self._wr = _RD(io_read), _WR(io_write)      # keep references alive
        lib.h8_init.restype = ctypes.POINTER(ctypes.c_ubyte * (1 << 24))
        lib.h8_run.restype = ctypes.c_long
        lib.h8_run.argtypes = [ctypes.c_long]
        lib.h8_get_reg_.restype = ctypes.c_uint
        lib.h8_step.argtypes = [ctypes.c_long]
        self.step = lib.h8_step                 # run n instructions; flags: 1 halted, 2 I/O or watched byte changed
        self.watch_sync = lib.h8_watch_sync     # take the watched bytes' current values as the reference
        self.mem = lib.h8_init(self._rd, self._wr).contents

    def hook(self, lo, hi=None, on=True):
        """Route accesses to [lo, hi) (within 0xFF0000-0xFFFFFF) through the callbacks;
        everything else is plain memory."""
        for a in range(lo, (hi if hi is not None else lo + 1)):
            self.lib.h8_set_io_hook(a, int(on))

    def watch(self, addr):
        """Have step() report when the byte at `addr` differs from its value at the last watch_sync()."""
        if not self.lib.h8_watch(addr):
            raise ValueError("too many watched bytes")

    def analog(self):
        """The built-in A/D converter's inputs: 16 words, index = mux state * 4 + channel."""
        self.lib.h8_analog_buf.restype = ctypes.POINTER(ctypes.c_ushort * 16)
        return self.lib.h8_analog_buf().contents

    def spimem(self):
        """The built-in bit-banged SPI memory on port E (64 KiB), as a ctypes array."""
        self.lib.h8_spimem_buf.restype = ctypes.POINTER(ctypes.c_ubyte * 65536)
        return self.lib.h8_spimem_buf().contents

    def load(self, addr, data):
        ctypes.memmove(ctypes.byref(self.mem, addr), bytes(data), len(data))

    def reg(self, n):
        return self.lib.h8_get_reg_(n)

    def set_reg(self, n, v):
        self.lib.h8_set_reg_(n, ctypes.c_uint(v & 0xFFFFFFFF))

    @property
    def pc(self):
        return self.reg(PC)

    def reset(self):
        self.set_reg(PC, int.from_bytes(bytes(self.mem[0:4]), "big") & 0xFFFFFF)
        self.set_reg(CCR, 0x80)
        self.set_reg(EXR, 0x07)

    def run(self, n):
        return self.lib.h8_run(n)

    def stop(self):
        self.lib.h8_stop()

    def halt_info(self):
        pc = ctypes.c_uint()
        v = self.lib.h8_halt_info(ctypes.byref(pc))
        return v >> 8, v & 0xFF, pc.value

    def interrupt(self, vec, prio=-1, nmi=False):
        return bool(self.lib.h8_interrupt(vec, prio, int(nmi)))

    def dump(self):
        r = [self.reg(i) for i in range(8)]
        return (" ".join(f"er{i}={v:08x}" for i, v in enumerate(r)) +
                f" pc={self.pc:06x} ccr={self.reg(CCR):02x} exr={self.reg(EXR):02x}")
