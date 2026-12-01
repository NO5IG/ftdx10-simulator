/* C API of librx: RX CPU core (GDB sim/rx) with MMIO hooks and interrupts. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "opcode/rx.h"
#include "cpu.h"
#include "mem.h"
#include "err.h"

typedef unsigned (*rx_io_read_fn) (unsigned addr, int size);
typedef void (*rx_io_write_fn) (unsigned addr, int size, unsigned value);
extern rx_io_read_fn rx_io_read;
extern rx_io_write_fn rx_io_write;
extern unsigned char rx_io_hook[0x80000];
extern unsigned int heaptop, heapbottom;
int decode_opcode (void);
void reset_decoder (void);
void init_regs (void);

static int stop_request;
int rx_last_result;

void rx_init (rx_io_read_fn rd, rx_io_write_fn wr)
{
  init_mem ();
  init_regs ();
  execution_error_ignore_all ();
  rx_in_gdb = 0;
  rx_big_endian = 0;
  heaptop = heapbottom = 0;
  rx_io_read = rd;
  rx_io_write = wr;
}

void rx_load (unsigned addr, const unsigned char *data, int n) { mem_put_blk (addr, (void *) data, n); reset_decoder (); }
void rx_peek (unsigned addr, unsigned char *out, int n) { mem_get_blk (addr, out, n); }
void rx_set_io_hook (unsigned lo, unsigned hi, int on)
{
  unsigned a;
  for (a = lo; a < hi; a++)
    if (a - 0x80000u < 0x80000u) rx_io_hook[a - 0x80000u] = on;
}

void rx_reset (void)
{
  regs.r_psw = 0;
  regs.r_pc = mem_get_si (0xfffffffc);
  reset_decoder ();
}

unsigned rx_get_reg (int n) { return get_reg (n); }
void rx_set_reg (int n, unsigned v) { put_reg (n, v); }
void rx_stop (void) { stop_request = 1; }

/* Run up to n instructions; returns the count executed.  rx_last_result holds
   the core's step code when it stopped early (WAIT, illegal instruction...).  */
long rx_run (long n)
{
  long i;
  stop_request = 0;
  rx_last_result = RX_MAKE_STEPPED ();
  for (i = 0; i < n && !stop_request; i++)
    {
      int r = decode_opcode ();
      if (!RX_STEPPED (r)) { rx_last_result = r; i++; break; }
    }
  return i;
}

/* Maskable interrupt: taken if PSW.I is set and ipl is above PSW.IPL.  */
int rx_interrupt (int vector, int ipl)
{
  unsigned old_psw = regs.r_psw, old_pc = regs.r_pc, s;
  if (!(old_psw & FLAGBIT_I) || ipl <= (int) ((old_psw & FLAGBITS_IPL) >> FLAGSHIFT_IPL))
    return 0;
  put_reg (psw, (old_psw & ~(FLAGBIT_I | FLAGBIT_U | FLAGBIT_PM | FLAGBITS_IPL)) | ((unsigned) ipl << FLAGSHIFT_IPL));
  s = get_reg (sp) - 4;  mem_put_si (s, old_psw);
  s -= 4;                mem_put_si (s, old_pc);
  put_reg (sp, s);
  regs.r_pc = mem_get_si (regs.r_intb + vector * 4);
  return 1;
}
