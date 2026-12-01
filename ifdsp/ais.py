"""Parse a TI AIS (Application Image Script) boot image, the format the
TMS320C6746 ROM bootloader reads.  `sections(data)` yields (address, bytes)
loads; `entry(data)` is the jump-and-close target."""
import struct
import sys

MAGIC = 0x41504954            # "TIPA"
OPS = {0x58535901: "SECTION_LOAD", 0x58535902: "REQUEST_CRC", 0x58535903: "ENABLE_CRC",
       0x58535904: "DISABLE_CRC", 0x58535905: "JUMP", 0x58535906: "JUMP_CLOSE",
       0x58535907: "BOOT_TABLE", 0x58535908: "STARTOVER", 0x58535909: "COMPSECTION_LOAD",
       0x5853590A: "SECTION_FILL", 0x5853590B: "PING", 0x5853590C: "GET", 0x5853590D: "FUNCTION_EXEC",
       0x5853590E: "FAST_BOOT", 0x5853590F: "READ_WAIT", 0x58535910: "FINAL_FUNC_REG",
       0x58535920: "SECURE_KEY_LOAD", 0x58535921: "ENC_SECTION_LOAD", 0x58535922: "SET_SEC_EXIT_MODE",
       0x58535923: "SEQ_READ_EN"}


def commands(data):
    """Yield (offset, name, fields) for each AIS command.  The image must start at the magic word."""
    (magic,) = struct.unpack_from("<I", data, 0)
    if magic != MAGIC:
        raise ValueError("not an AIS image")
    pos = 4
    u32 = lambda o: struct.unpack_from("<I", data, o)[0]
    while pos + 4 <= len(data):
        op = u32(pos)
        name = OPS.get(op)
        start = pos
        pos += 4
        if name in ("SECTION_LOAD", "ENC_SECTION_LOAD"):
            addr, size = u32(pos), u32(pos + 4)
            pos += 8
            yield start, name, dict(addr=addr, data=data[pos:pos + size])
            pos += (size + 3) & ~3
        elif name == "SECTION_FILL":
            addr, size, typ, pattern = (u32(pos + 4 * i) for i in range(4))
            pos += 16
            yield start, name, dict(addr=addr, size=size, type=typ, pattern=pattern)
        elif name == "FUNCTION_EXEC":
            arg = u32(pos)
            n = arg >> 16
            yield start, name, dict(func=arg & 0xFFFF, args=[u32(pos + 4 + 4 * i) for i in range(n)])
            pos += 4 + 4 * n
        elif name == "BOOT_TABLE":
            typ, addr, val, sleep = (u32(pos + 4 * i) for i in range(4))
            pos += 16
            yield start, name, dict(type=typ, addr=addr, value=val, sleep=sleep)
        elif name in ("REQUEST_CRC", "JUMP_CLOSE", "JUMP"):
            n = 2 if name == "REQUEST_CRC" else 1
            yield start, name, dict(args=[u32(pos + 4 * i) for i in range(n)])
            pos += 4 * n
            if name == "JUMP_CLOSE":
                return
        elif name in ("ENABLE_CRC", "DISABLE_CRC", "SEQ_READ_EN", "STARTOVER", "PING"):
            yield start, name, {}
        else:
            raise ValueError(f"unknown AIS word {op:08x} at {start:#x}")


def find(data):
    """Offset of the AIS magic in a file that may carry a wrapper header."""
    i = data.find(struct.pack("<I", MAGIC))
    if i < 0:
        raise ValueError("no AIS magic")
    return i


def sections(data):
    data = data[find(data):]
    for _, name, f in commands(data):
        if name == "SECTION_LOAD":
            yield f["addr"], f["data"]


def entry(data):
    data = data[find(data):]
    for _, name, f in commands(data):
        if name == "JUMP_CLOSE":
            return f["args"][0]


def flat(data, base=None):
    """All loaded sections as one zero-filled image -> (base address, bytes)."""
    secs = list(sections(data))
    base = min(a for a, _ in secs) if base is None else base
    img = bytearray(max(a + len(d) for a, d in secs) - base)
    for a, d in secs:
        img[a - base:a - base + len(d)] = d
    return base, bytes(img)


if __name__ == "__main__":
    if sys.argv[1] == "--flat":
        base, img = flat(open(sys.argv[3], "rb").read())
        open(sys.argv[2], "wb").write(img)
        print(f"wrote {len(img):#x} bytes for {base:#x}")
        sys.exit(0)
    raw = open(sys.argv[1], "rb").read()
    off = find(raw)
    print(f"AIS magic at file offset {off:#x}; wrapper: {raw[:off].hex()}")
    for o, name, f in commands(raw[off:]):
        if "data" in f:
            print(f"{o:#8x} {name:14s} addr={f['addr']:08x} size={len(f['data']):#x}")
        else:
            print(f"{o:#8x} {name:14s} " + " ".join(f"{k}={[hex(x) for x in v] if isinstance(v, list) else hex(v)}" for k, v in f.items()))
