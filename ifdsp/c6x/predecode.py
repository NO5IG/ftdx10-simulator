"""Turn an objdump listing of a TMS320C6000 image into a table of pre-decoded
instructions for the C core.

binutils does the instruction decoding (including the 16-bit compact forms and
their fetch-packet headers); this script only parses its text.  Output:
  ops_gen.h   enum of opcode numbers (every mnemonic seen, plus those c6x.c names)
  <out>.pre   one fixed-size record per 2-byte slot of the image

Record layout (little endian, 44 bytes) -- keep in step with struct insn in c6x.c:
  u16 op, u8 size, u8 flags, i8 creg, u8 cneg, u8 unit, u8 nops, u32 addr,
  4 x { u8 kind, u8 r1, u8 r2, u8 mode, i32 val }
"""
import re
import struct
import sys

F_PAR_PREV, F_VALID, F_HEADER = 1, 2, 4
K_NONE, K_REG, K_PAIR, K_IMM, K_MEM, K_CTRL, K_ADDR, K_UNIT = range(8)
UNITS = ["L1", "L2", "S1", "S2", "M1", "M2", "D1", "D2"]
CTRL = ["amr", "csr", "ifr", "isr", "icr", "ier", "istp", "irp", "nrp", "tscl", "tsch", "ilc", "rilc",
        "rep", "pce1", "dnum", "fadcr", "faucr", "fmcr", "ssr", "gplya", "gplyb", "gfpgfr", "dier",
        "tsr", "itsr", "ntsr", "ecr", "efr", "ierr"]
MEM_MODES = {("+", ""): 0, ("-", ""): 1, ("++", ""): 2, ("--", ""): 3, ("", "++"): 4, ("", "--"): 5, ("", ""): 0}
LOADS = {"ldb", "ldbu", "ldh", "ldhu", "ldw", "ldnw", "lddw", "ldndw"}

REG = r"[ab]\d+"
MEM_RE = re.compile(rf"^\*(\+\+|--|\+|-)?({REG})(\+\+|--)?(?:\(({REG}|-?\d+)\)|\[({REG}|-?\d+)\])?$")


def regnum(s):
    return (32 if s[0] == "b" else 0) + int(s[1:])      # A0-A31 = 0-31, B0-B31 = 32-63


def operand(tok):
    """-> (kind, r1, r2, mode, val)"""
    if re.fullmatch(REG, tok):
        return (K_REG, regnum(tok), 0, 0, 0)
    m = re.fullmatch(rf"({REG}):({REG})", tok)
    if m:
        return (K_PAIR, regnum(m.group(1)), regnum(m.group(2)), 0, 0)
    if re.fullmatch(r"-?\d+", tok):
        v = int(tok)
        if v >= 1 << 31:
            v -= 1 << 32
        return (K_IMM, 0, 0, 0, v)
    if re.fullmatch(r"0x[0-9a-f]+", tok):
        v = int(tok, 16)
        return (K_ADDR, 0, 0, 0, v - (1 << 32) if v >= 1 << 31 else v)
    m = MEM_RE.match(tok)
    if m:
        pre, base, post, paren, brack = m.groups()
        mode = MEM_MODES[(pre or "", post or "")]
        if brack is not None:
            mode |= 0x10                      # [] = scaled by the access size
            if re.fullmatch(REG, brack):
                return (K_MEM, regnum(base), regnum(brack), mode, 0)
            return (K_MEM, regnum(base), 0xFF, mode, int(brack))
        if paren and re.fullmatch(REG, paren):          # () = offset in bytes
            return (K_MEM, regnum(base), regnum(paren), mode, 0)
        return (K_MEM, regnum(base), 0xFF, mode, int(paren or 0))
    if tok in CTRL:
        return (K_CTRL, CTRL.index(tok), 0, 0, 0)
    if tok.upper() in UNITS:
        return (K_UNIT, UNITS.index(tok.upper()), 0, 0, 0)
    raise ValueError(f"operand {tok!r}")


LINE = re.compile(r"^([0-9a-f]{8}):\t([0-9a-f]{4,8})\s*\t(.*)$")


def parse(listing):
    """Yield dicts for every listing line that carries an instruction slot."""
    for line in listing:
        m = LINE.match(line.rstrip("\n"))
        if not m:
            continue
        addr, raw, text = int(m.group(1), 16), m.group(2), m.group(3)
        d = dict(addr=addr, size=len(raw) // 2, raw=int(raw, 16), valid=False, par=False, creg=-1, cneg=0,
                 unit=0xFF, nops=0, op=None, ops=[], text=text)
        if text.startswith("<fetch packet header"):
            d["header"] = True
            yield d
            continue
        if text.startswith("<"):
            yield d
            continue
        # objdump appends "|| nop N" to every instruction of a protected-load
        # packet; a line that is only "|| nop 1" is a real parallel nop.
        text = re.sub(r"(?<=\S)\s*\|\| nop \d+$", "", text)
        if text.startswith("|| "):
            d["par"] = True
            text = text[3:]
        m = re.match(r"^\[(!?)([ab]\d+)\] ", text)
        if m:
            d["cneg"] = 1 if m.group(1) else 0
            d["creg"] = regnum(m.group(2))
            text = text[m.end():]
        parts = text.split(None, 1)
        d["op"] = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        m = re.match(r"^\.([LSMD][12])\S*\s*", rest)
        if m:
            d["unit"] = UNITS.index(m.group(1))
            rest = rest[m.end():]
        try:
            d["ops"] = [operand(t.strip()) for t in rest.split(",")] if rest.strip() else []
        except ValueError:
            yield d                     # leave invalid: data that happened to decode
            continue
        if len(d["ops"]) > 4:
            yield d
            continue
        d["valid"] = True
        yield d


def read_ops(header_path):
    """Opcode numbers from an existing ops_gen.h."""
    return {m.group(1).lower(): int(m.group(2))
            for m in re.finditer(r"OP_([A-Z0-9_]+) = (\d+),", open(header_path).read())}


def build(listing_path, out_path, header_path, c_source=None, generate=True):
    """With generate=False the opcode numbers come from an existing header (the
    one the core was compiled with) and unknown mnemonics become invalid slots."""
    insns = list(parse(open(listing_path)))
    base = insns[0]["addr"]
    end = insns[-1]["addr"] + insns[-1]["size"]
    # protected loads: PROT (bit 20) in the header word of a 32-byte fetch packet
    prot = set()
    for d in insns:
        if d.get("header") and d["raw"] >> 28 == 0xE and d["raw"] >> 20 & 1:
            prot.add(d["addr"] & ~31)
    names = {d["op"] for d in insns if d["valid"]}
    if c_source:
        names |= {n.lower() for n in re.findall(r"\bOP_([A-Z0-9_]+)\b", open(c_source).read())}
    names = sorted(names)
    if generate:
        num = {n: i + 1 for i, n in enumerate(names)}
        with open(header_path, "w") as h:
            h.write("/* generated by predecode.py */\nenum {\n  OP_INVALID = 0,\n")
            for n in names:
                h.write(f"  OP_{n.upper()} = {num[n]},\n")
            h.write("  OP__COUNT\n};\n")
            h.write("static const char *const op_names[] = {\"invalid\", " + ", ".join(f'"{n}"' for n in names) + "};\n")
    else:
        num = read_ops(header_path)
        for d in insns:
            if d["valid"] and d["op"] not in num:
                d["valid"] = False
    rec = struct.Struct("<HBBbBBBI" + "BBBBi" * 4)
    table = bytearray(rec.size * ((end - base) // 2))
    for d in insns:
        ops = d["ops"] + [(K_NONE, 0, 0, 0, 0)] * (4 - len(d["ops"]))
        nops = 0
        if d["valid"]:
            if d["op"] == "nop":
                nops = ops[0][4] - 1
            elif d["op"] == "bnop":
                nops = ops[1][4]
            elif d["op"] == "callp":
                nops = 5
            elif d["op"] == "addkpc":
                nops = ops[2][4]
            elif d["op"] in LOADS and (d["addr"] & ~31) in prot:
                nops = 4
        flat = [x for o in ops for x in o]
        rec.pack_into(table, rec.size * ((d["addr"] - base) // 2),
                      num[d["op"]] if d["valid"] else 0, d["size"],
                      (F_PAR_PREV if d["par"] else 0) | (F_VALID if d["valid"] else 0)
                      | (F_HEADER if d.get("header") else 0),
                      d["creg"], d["cneg"], d["unit"], nops, d["addr"], *flat)
    open(out_path, "wb").write(struct.pack("<II", base, (end - base) // 2) + table)
    return base, end, len(names)


if __name__ == "__main__":
    b, e, n = build(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)
    print(f"pre-decoded {b:#x}..{e:#x}, {n} mnemonics")
