import hashlib, sys, os

KEY = bytes.fromhex("1e271b12111619172425291c0d0b060403010205070c0e0f181d20222a2b08090a101314151a1f21282326")
HDR = 576

def split(path):
    d = open(path,"rb").read()
    return d[:HDR], d[HDR:]

def decode(body):
    k=KEY; n=len(k)
    return bytes((body[i]-k[i%n])&0xff for i in range(len(body)))

def encode(dec):
    k=KEY; n=len(k)
    return bytes((dec[i]+k[i%n])&0xff for i in range(len(dec)))

def sha(b): return hashlib.sha256(b).hexdigest()

if __name__=="__main__":
    expect={
      "FTDX10_DISPLAY_V0106.SFL":("6692d93e285705bc4d4c32c6f0ab75104b0fa0cc91cde3f818696160f8c68222","36bf0d2ba418c78547f8d3b619194cc2dece01da2325504822868f977b11449f"),
      "FTDX10_MAIN_V0115.SFL":("6d04cc11a1f5531212be85da2238d47767920d6a3d11365907f58404466202eb","fcb5a819e451ed0fde6fe660b664c5a8959264d0da9259f9782cfc5505647d7b"),
    }
    for f in sorted(os.listdir("firmware")):
        if not f.endswith(".SFL"): continue
        p=os.path.join("firmware",f)
        raw=open(p,"rb").read()
        hdr,body=split(p)
        dec=decode(body)
        ri=sha(raw); di=sha(dec)
        tag=""
        if f in expect:
            ei,ed=expect[f]
            tag=f"  raw={'OK' if ri==ei else 'MISMATCH'} decoded={'OK' if di==ed else 'MISMATCH'}"
        print(f"{f:34} body={len(body):>8} roundtrip={'OK' if encode(dec)==body else 'FAIL'}{tag}")
        print(f"    raw_sha {ri}")
        print(f"    dec_sha {di}")
