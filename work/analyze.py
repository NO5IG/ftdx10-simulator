import os,math,collections
def ent(b):
    if not b: return 0
    c=collections.Counter(b); n=len(b)
    return -sum((v/n)*math.log2(v/n) for v in c.values())
for f in sorted(os.listdir("decoded")):
    if not f.endswith(".bin"): continue
    d=open("decoded/"+f,"rb").read()
    print(f"\n== {f}  len={len(d)}  entropy={ent(d):.2f}")
    print("  head:", d[:64].hex())
    # entropy over chunks to find code vs data regions
    step=len(d)//8
    es=[f"{ent(d[i:i+step]):.1f}" for i in range(0,len(d),step)][:8]
    print("  chunk-entropy:", es)
