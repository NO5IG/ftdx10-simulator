import sys
def parse(path):
    recs=[]; segs={}
    for line in open(path,"rb").read().split(b"\n"):
        line=line.strip()
        if not line or line[0:1]!=b"S": continue
        t=line[1:2]; 
        try: n=int(line[2:4],16)
        except: continue
        rest=bytes.fromhex(line[2:].decode())  # count+addr+data+cksum
        count=rest[0]
        if t in b"123":
            alen={b"1":2,b"2":3,b"3":4}[t]
            addr=int.from_bytes(rest[1:1+alen],"big")
            data=rest[1+alen:-1]
            recs.append((addr,data))
    return recs
if __name__=="__main__":
    recs=parse(sys.argv[1])
    addrs=[a for a,_ in recs]
    print("records",len(recs),"addr range", hex(min(addrs)), "-", hex(max(addrs)))
    # build contiguous segments
    recs.sort()
    segs=[]
    cur_start=cur_end=None; cur=bytearray()
    for a,d in recs:
        if cur_start is None:
            cur_start=a; cur_end=a+len(d); cur=bytearray(d)
        elif a==cur_end:
            cur_end+=len(d); cur+=d
        else:
            segs.append((cur_start,bytes(cur))); cur_start=a; cur_end=a+len(d); cur=bytearray(d)
    if cur_start is not None: segs.append((cur_start,bytes(cur)))
    print("segments:")
    total=0
    for s,b in segs:
        print(f"  {hex(s)} .. {hex(s+len(b))}  len={len(b)}")
        total+=len(b)
    print("total bytes",total)
    # dump first segment head
    s,b=segs[0]
    print("first seg head:", b[:64].hex())
    open(sys.argv[2],"wb").write(segs[0][1] if len(segs)==1 else b"".join(x[1] for x in segs))
    # write a padded flat image from min addr
    base=min(addrs); end=max(a+len(d) for a,d in recs)
    img=bytearray(b"\xff"*(end-base))
    for a,d in recs: img[a-base:a-base+len(d)]=d
    open(sys.argv[2]+".flat","wb").write(img)
    print("flat image base",hex(base),"size",len(img))
