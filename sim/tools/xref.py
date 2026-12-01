#!/usr/bin/env python3
"""xref.py <image> <string-or-0xaddr>: find literal-pool references to a string/address."""
import sys, struct, re
d = open(sys.argv[1], 'rb').read()
BASE = 0x20100000
arg = sys.argv[2]
targets = []
if arg.startswith('0x'):
    targets = [int(arg, 16)]
else:
    for mm in re.finditer(re.escape(arg.encode()), d):
        s = mm.start()
        # also accept pointers to up to 4 bytes before (leading space / alignment)
        targets += [BASE + s - k for k in range(0, 4)]
for t in targets:
    pat = struct.pack('<I', t)
    for mm in re.finditer(re.escape(pat), d):
        if mm.start() % 4 == 0:
            print(f"target {t:08x} referenced from literal at {BASE + mm.start():08x}")
