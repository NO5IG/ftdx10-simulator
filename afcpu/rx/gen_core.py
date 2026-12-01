#!/usr/bin/env python3
"""Produce gen/reg.c from upstream/reg.c (GDB sim/rx, GPLv3).

Upstream aborts on control registers it has no name for (for example EXTB,
which RXv2 start-up code loads).  Store those in the reserved slots instead."""
import os
s = open('upstream/reg.c').read()
get_tail = '''      return (SI)regs.r_acc;
    }
  abort();'''
assert s.count(get_tail) == 1
s = s.replace(get_tail, '''      return (SI)regs.r_acc;
    }
  if (id >= 16 && id < 48)
    return (&regs.r_psw)[id - 16];
  abort();''')
put_tail = '''      if (id >= 1 && id <= 15)
	regs.r[id] = v;
      else
	abort ();'''
assert s.count(put_tail) == 1
s = s.replace(put_tail, '''      if (id >= 1 && id <= 15)
	regs.r[id] = v;
      else if (id >= 16 && id < 48)
	(&regs.r_psw)[id - 16] = v;
      else
	abort ();''')
os.makedirs('gen', exist_ok=True)
open('gen/reg.c', 'w').write(s)

# --- gen/rx.c: add the RXv2 float instructions this firmware uses, which the
# upstream decoder recognises but the executor does not implement.
r = open('upstream/rx.c').read()
anchor = '    case RXO_itof:\n'
assert r.count(anchor) == 1
extra = '''    case RXO_utof:
      {
	float f;
	uma = GS ();
	f = (float) uma;
	memcpy (&mb, &f, 4);
	PD (mb);
	set_sz (mb, 4);
	E (2);
      }
      break;

    case RXO_fsqrt:
      {
	float f;
	ma = GS ();
	memcpy (&f, &ma, 4);
	f = __builtin_sqrtf (f);
	memcpy (&mb, &f, 4);
	PD (mb);
	set_sz (mb, 4);
	E (16);
      }
      break;

    case RXO_ftou:
      {
	float f;
	ma = GS ();
	memcpy (&f, &ma, 4);
	if (!(f > 0.0f)) uma = 0;
	else if (f >= 4294967296.0f) uma = 0xffffffffu;
	else uma = (unsigned int) f;
	PD (uma);
	set_sz (uma, 4);
	E (2);
      }
      break;

'''
open('gen/rx.c', 'w').write(r.replace(anchor, extra + anchor))

# --- RXv2 three-operand float arithmetic (fadd/fsub/fmul rs, rs2, rd):
# upstream's FLOAT_OP always computes dest OP src and ignores the third operand.
r = open('gen/rx.c').read()
old = '''  fb = GS (); \\
  fa = GD (); \\
  do_store = fop_##func (fa, fb, &fc); \\'''
assert r.count(old) == 1
r = r.replace(old, '''  if (opcode->op[2].type != RX_Operand_None) \\
    { fa = GS (); fb = GS2 (); } \\
  else \\
    { fb = GS (); fa = GD (); } \\
  do_store = fop_##func (fa, fb, &fc); \\''')
open('gen/rx.c', 'w').write(r)
