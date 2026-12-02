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

/* Run n instructions in chunks, as repeated rx_run (chunk) calls would, but
   come back at the first chunk boundary after an I/O callback (only those can
   raise an interrupt request mid-run) or as soon as the core stops stepping.
   Returns the instructions accounted for (a multiple of chunk).

   The firmware idles by polling flags in RAM that its interrupt handlers set,
   so most of the time the CPU goes round a short loop that changes nothing.
   That is detected here rather than assumed: when the program counter comes
   back to where it was at most LOOP_MAX instructions ago with every register
   the same, and nothing in between changed a byte of memory or touched I/O,
   the machine is in exactly the state it was in, and (nothing from outside
   reaches the CPU inside this call) will go round the same way until the call
   ends.  Whole laps are then counted as executed without running them and
   only the remainder is run, which leaves the same state as running it all.  */
extern unsigned long rx_io_count, rx_mem_changes;
#define LOOP_MAX 64
long rx_run_chunks (long n, long chunk)
{
  long done = 0;
  stop_request = 0;
  rx_last_result = RX_MAKE_STEPPED ();
  while (done < n)
    {
      unsigned long io0 = rx_io_count, mem0 = rx_mem_changes;
      regs_type snap = regs;
      long i, since = 0;
      for (i = 0; i < chunk && !stop_request; )
        {
          int r = decode_opcode ();
          i++;
          if (!RX_STEPPED (r)) { rx_last_result = r; break; }
          if (rx_io_count != io0) continue;
          since++;
          if (regs.r_pc == snap.r_pc && rx_mem_changes == mem0 && !memcmp (&regs, &snap, sizeof regs))
            {
              long left = n - done - i;
              for (left %= since; left > 0; left--)
                {
                  r = decode_opcode ();
                  if (!RX_STEPPED (r)) { rx_last_result = r; break; }   /* cannot happen: same lap */
                }
              return n;
            }
          if (regs.r_pc == snap.r_pc || since >= LOOP_MAX)
            { snap = regs; mem0 = rx_mem_changes; since = 0; }
        }
      done += chunk;
      if (!RX_STEPPED (rx_last_result) || rx_io_count != io0) break;
    }
  return done;
}
