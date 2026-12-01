import sys; sys.path.insert(0,"work")
from sfl import split, decode
import os
for f in sorted(os.listdir("firmware")):
    if not f.endswith(".SFL"): continue
    hdr,body=split(os.path.join("firmware",f))
    dec=decode(body)
    out=os.path.join("decoded",f.replace(".SFL",".bin"))
    open(out,"wb").write(dec)
    open(os.path.join("decoded",f.replace(".SFL",".hdr")),"wb").write(hdr)
    print("wrote",out,len(dec))
