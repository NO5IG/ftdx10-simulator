"""ctypes binding for librx (Renesas RX CPU core derived from GDB's sim/rx)."""
import ctypes
import os

SP, PSW, PC, USP, FPSW, BPSW, BPC, ISP, FINTV, INTB = 0, 16, 17, 18, 19, 24, 25, 26, 27, 28
_RD = ctypes.CFUNCTYPE(ctypes.c_uint, ctypes.c_uint, ctypes.c_int)
_WR = ctypes.CFUNCTYPE(None, ctypes.c_uint, ctypes.c_int, ctypes.c_uint)
STEPPED = 1


class RX:
    """One CPU instance per process (the core keeps global state)."""

    def __init__(self, io_read, io_write):
        here = os.path.dirname(os.path.abspath(__file__))
        self.lib = lib = ctypes.CDLL(os.path.join(here, "librx.so"))
        self._rd, self._wr = _RD(io_read), _WR(io_write)
        lib.rx_run.restype = ctypes.c_long
        lib.rx_run.argtypes = [ctypes.c_long]
        lib.rx_run_chunks.restype = ctypes.c_long
        lib.rx_run_chunks.argtypes = [ctypes.c_long, ctypes.c_long]
        self._last_result = ctypes.c_int.in_dll(lib, "rx_last_result")
        lib.rx_get_reg.restype = ctypes.c_uint
        lib.rx_init(self._rd, self._wr)

    def load(self, addr, data):
        data = bytes(data)
        self.lib.rx_load(ctypes.c_uint(addr), data, len(data))

    def peek(self, addr, n):
        buf = (ctypes.c_ubyte * n)()
        self.lib.rx_peek(ctypes.c_uint(addr), buf, n)
        return bytes(buf)

    def hook(self, lo, hi=None, on=True):
        """Route accesses in [lo, hi) of the I/O area 0x80000-0xFFFFF to the callbacks."""
        self.lib.rx_set_io_hook(ctypes.c_uint(lo), ctypes.c_uint(hi if hi is not None else lo + 1), int(on))

    def watch(self, lo, hi=None):
        """Record writes touching RAM range [lo, hi] (debug aid); see watch_hits()."""
        ctypes.c_uint.in_dll(self.lib, "rx_watch_lo").value = lo
        ctypes.c_uint.in_dll(self.lib, "rx_watch_hi").value = lo if hi is None else hi
        ctypes.c_uint.in_dll(self.lib, "rx_watch_count").value = 0

    def watch_hits(self):
        """List of (pc_after, addr, size, value) for up to the last 256 watched writes."""
        n = ctypes.c_uint.in_dll(self.lib, "rx_watch_count").value
        log = (ctypes.c_uint * 1024).in_dll(self.lib, "rx_watch_log")
        return n, [tuple(log[4 * (i & 255) + k] for k in range(4)) for i in range(max(0, n - 256), n)]

    def reg(self, n):
        return self.lib.rx_get_reg(n)

    def set_reg(self, n, v):
        self.lib.rx_set_reg(n, ctypes.c_uint(v & 0xFFFFFFFF))

    @property
    def pc(self):
        return self.reg(PC)

    def reset(self):
        self.lib.rx_reset()

    def run(self, n):
        return self.lib.rx_run(n)

    def run_chunks(self, n, chunk):
        """Like run(chunk) repeated until n instructions are done, but returns
        (the count so far) after the first chunk in which the core called an
        I/O callback or stopped stepping."""
        return self.lib.rx_run_chunks(n, chunk)

    @property
    def last_result(self):
        return self._last_result.value

    def interrupt(self, vector, ipl):
        return bool(self.lib.rx_interrupt(vector, ipl))

    def dump(self):
        return (" ".join(f"r{i}={self.reg(i):08x}" for i in range(16)) +
                f" pc={self.pc:08x} psw={self.reg(PSW):08x}")


def load_srec(path):
    """Parse S-records into a list of (address, bytes) contiguous segments."""
    segs = []
    for line in open(path, "rb").read().split():
        if line[:1] != b"S" or line[1:2] not in b"123":
            continue
        alen = {b"1": 2, b"2": 3, b"3": 4}[line[1:2]]
        raw = bytes.fromhex(line[2:].decode())
        addr = int.from_bytes(raw[1:1 + alen], "big")
        data = raw[1 + alen:-1]
        if segs and segs[-1][0] + len(segs[-1][1]) == addr:
            segs[-1][1] += data
        else:
            segs.append([addr, bytearray(data)])
    return [(a, bytes(d)) for a, d in segs]
