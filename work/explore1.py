import sys,collections
for name in ["SDR_V0100","MAIN_V0115","AFCPU_V0100","IFDSP_V0120","DISPLAY_V0106"]:
    d=open(f"firmware/FTDX10_{name}.SFL","rb").read()
    hdr_end=d.find(b"\n",64*8)+1
    print(name,len(d),"hdr_end",hdr_end, d[64*8:hdr_end])
    p=d[hdr_end:]
    # autocorrelation for period
    best=[]
    for per in range(1,300):
        n=sum(1 for i in range(0,20000) if p[i]==p[i+per])
        best.append((n,per))
    best.sort(reverse=True)
    print(" periods",best[:8])
    print(" first", p[:96].hex())
