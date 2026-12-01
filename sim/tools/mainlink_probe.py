"""Send a candidate 0x60 status frame; report which validator check rejects it."""
import sys, struct
sys.path.insert(0, '.')
from ftdx10sim.__main__ import build
from unicorn import *
from unicorn.arm_const import *

def frame(t, payload):
    b = bytes([t]) + payload
    return b + bytes([sum(b) & 0xff])

def probe(payload, verbose=True, seconds=1.0):
    m = build(open('../decoded/FTDX10_DISPLAY_V0106.bin','rb').read())
    u4 = m.uart[4]; u5 = m.uart[5]
    n4 = [0]
    def tx4(b):
        n4[0] += 1
        if b == 0xF0 and n4[0] <= 5: u4.feed(b'\x01\x00')
    u4.on_tx = tx4
    out = []
    u5.on_tx = lambda b: out.append(b)
    prev = [0]; fails = []
    def code(uc, addr, size, _):
        if addr == 0x2015d410:
            fails.append(prev[0])
        prev[0] = addr
    m.uc.hook_add(UC_HOOK_CODE, code, begin=0x2015cfc4, end=0x2015d41c)
    m.run(seconds=1.5)
    del out[:]
    u5.feed(frame(0x60, payload))
    m.run(seconds=seconds)
    return m, fails, bytes(out)

if __name__ == '__main__':
    p = bytearray(175)
    for kv in sys.argv[1:]:
        k, v = kv.split('=')
        p[int(k, 0) + 14] = int(v, 0)   # keys index the settings block (frame+15)
    m, fails, out = probe(bytes(p))
    print("validator fail branch from:", [hex(f) for f in fails])
    print("acks:", out.count(0x06), "naks:", out.count(0x15))
