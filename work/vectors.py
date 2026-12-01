import sys; sys.path.insert(0,"work")
from srec import parse
# MAIN
recs=parse("decoded/FTDX10_MAIN_V0115.bin"); recs.sort()
img=recs  # flat
flat=open("decoded/MAIN.seg.flat","rb").read()
import struct
print("MAIN vector table (big-endian 32-bit), first 16:")
for i in range(16):
    v=struct.unpack(">I",flat[i*4:i*4+4])[0]
    print(f"  vec[{i}] = {v:#010x}")
print("MAIN code @0x400:", flat[0x400:0x430].hex())
print("MAIN code @0x754:", flat[0x754:0x784].hex())
# AFCPU top vectors
afrecs=parse("decoded/FTDX10_AFCPU_V0100.bin")
d={}
for a,b in afrecs:
    for i,byte in enumerate(b): d[a+i]=byte
def rd(addr,n): return bytes(d.get(addr+i,0xff) for i in range(n))
print("\nAFCPU fixed vector area 0xffffff80..:")
for off in range(0xffffff80,0x100000000,4):
    v=int.from_bytes(rd(off,4),"little")
    print(f"  [{off:#010x}] = {v:#010x} (LE)")
print("AFCPU reset vec 0xfffffffc ->", int.from_bytes(rd(0xfffffffc,4),"little"))
rv=int.from_bytes(rd(0xfffffffc,4),"little")
print("AFCPU code @reset:", rd(rv,48).hex())
print("AFCPU code @0xfff80000:", rd(0xfff80000,48).hex())
