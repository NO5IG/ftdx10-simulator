/* TMS320C674x CPU core, cycle-stepped.

   Instructions arrive pre-decoded (see predecode.py; binutils does the bit-level
   decoding).  This file supplies the execution model the firmware depends on:

     - every result is written a fixed number of cycles after its instruction
       issues (0 for most, 1 for 16-bit multiplies, 3 for 32-bit multiplies and
       single-precision arithmetic, 4 for loads, ...), and instructions that run
       in between still see the old register value;
     - instructions of one execute packet read their operands before any of
       them writes;
     - a taken branch redirects fetch after five more cycles;
     - multi-cycle NOPs (NOP n, BNOP, CALLP, ADDKPC, protected loads);
     - the software-pipelined loop buffer (SPLOOP / SPLOOPD / SPLOOPW,
       SPKERNEL, SPMASK), modelled as overlapping iterations of the recorded
       loop body.  Reloading (SPKERNELR / SPMASKR) is not implemented.

   Reference: TI SPRUFE8B.  Section numbers in comments refer to it.  */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

#include "ops_gen.h"

enum { K_NONE, K_REG, K_PAIR, K_IMM, K_MEM, K_CTRL, K_ADDR, K_UNIT };
enum { F_PAR_PREV = 1, F_VALID = 2, F_HEADER = 4 };
enum { C_AMR, C_CSR, C_IFR, C_ISR, C_ICR, C_IER, C_ISTP, C_IRP, C_NRP, C_TSCL, C_TSCH, C_ILC, C_RILC,
       C_REP, C_PCE1, C_DNUM, C_FADCR, C_FAUCR, C_FMCR, C_SSR, C_GPLYA, C_GPLYB, C_GFPGFR, C_DIER,
       C_TSR, C_ITSR, C_NTSR, C_ECR, C_EFR, C_IERR, C__N };

typedef struct { uint8_t kind, r1, r2, mode; int32_t val; } opnd;
typedef struct {
  uint16_t op; uint8_t size, flags; int8_t creg; uint8_t cneg, unit, nops;
  uint32_t addr;
  opnd o[4];
} insn;

/* ---- memory ---------------------------------------------------------- */
#define MAXRAM 8
static struct { uint32_t base, size; uint8_t *p; } ram[MAXRAM];
static int nram;
typedef uint32_t (*io_read_fn) (uint32_t addr, int size);
typedef void (*io_write_fn) (uint32_t addr, int size, uint32_t val);
static io_read_fn io_read;
static io_write_fn io_write;

uint8_t *c6x_add_ram (uint32_t base, uint32_t size)
{
  if (nram == MAXRAM) return 0;
  ram[nram].base = base; ram[nram].size = size; ram[nram].p = calloc (size + 8, 1);
  return ram[nram++].p;
}
/* Second address for an existing block (the DSP sees its L2/L1 RAM at two bases). */
int c6x_alias_ram (uint32_t base, uint32_t of_base)
{
  for (int k = 0; k < nram; k++)
    if (ram[k].base == of_base && nram < MAXRAM)
      { ram[nram] = ram[k]; ram[nram].base = base; nram++; return 1; }
  return 0;
}
void c6x_set_io (io_read_fn r, io_write_fn w) { io_read = r; io_write = w; }

static inline uint8_t *ramp (uint32_t a)
{
  for (int k = 0; k < nram; k++)
    if (a - ram[k].base < ram[k].size) return ram[k].p + (a - ram[k].base);
  return 0;
}
/* debugging aid: remember which instructions touch a range of data addresses */
static uint32_t watch_lo, watch_hi, cur_pc;
#define WATCHMAX 64
static struct { uint32_t pc, addr; uint32_t count; uint8_t write; } watch_hit[WATCHMAX];
static int watch_n;
static void watch_note (uint32_t a, int write)
{
  for (int k = 0; k < watch_n; k++)
    if (watch_hit[k].pc == cur_pc && watch_hit[k].write == write) { watch_hit[k].count++; return; }
  if (watch_n < WATCHMAX)
    { watch_hit[watch_n].pc = cur_pc; watch_hit[watch_n].addr = a; watch_hit[watch_n].count = 1; watch_hit[watch_n++].write = write; }
}
void c6x_watch (uint32_t lo, uint32_t hi) { watch_lo = lo; watch_hi = hi; watch_n = 0; }
int c6x_watch_hits (uint32_t *out, int max)
{
  int k = 0;
  for (; k < watch_n && k < max; k++)
    { out[4 * k] = watch_hit[k].pc; out[4 * k + 1] = watch_hit[k].addr; out[4 * k + 2] = watch_hit[k].count; out[4 * k + 3] = watch_hit[k].write; }
  return k;
}

static uint64_t mem_read (uint32_t a, int size)
{
  if (a - watch_lo < watch_hi - watch_lo) watch_note (a, 0);
  uint8_t *p = ramp (a);
  if (p)
    {
      uint64_t v = 0;
      memcpy (&v, p, size);
      return v;
    }
  if (size == 8)
    return (uint64_t) (io_read ? io_read (a, 4) : 0) | ((uint64_t) (io_read ? io_read (a + 4, 4) : 0) << 32);
  return io_read ? io_read (a, size) : 0;
}
static void mem_write (uint32_t a, int size, uint64_t v)
{
  if (a - watch_lo < watch_hi - watch_lo) watch_note (a, 1);
  uint8_t *p = ramp (a);
  if (p) { memcpy (p, &v, size); return; }
  if (!io_write) return;
  if (size == 8) { io_write (a, 4, (uint32_t) v); io_write (a + 4, 4, (uint32_t) (v >> 32)); }
  else io_write (a, size, (uint32_t) v);
}
uint32_t c6x_peek (uint32_t a, int size) { uint8_t *p = ramp (a); uint32_t v = 0; if (p) memcpy (&v, p, size); return v; }
void c6x_poke (uint32_t a, int size, uint32_t v) { uint8_t *p = ramp (a); if (p) memcpy (p, &v, size); }

/* ---- program table --------------------------------------------------- */
static insn *prog;
static uint32_t prog_base, prog_slots;
void c6x_set_program (uint32_t base, uint32_t slots, insn *table) { prog_base = base; prog_slots = slots; prog = table; }
static inline insn *at (uint32_t pc)
{
  uint32_t s = (pc - prog_base) >> 1;
  return s < prog_slots ? &prog[s] : 0;
}

/* ---- CPU state ------------------------------------------------------- */
#define NREG 64                       /* A0-A31, B0-B31 */
static uint32_t R[NREG], CR[C__N];
static uint32_t pc;
static uint64_t cycle;
static int idle;                      /* NOP cycles still owed by the last execute packet */
static int halted;                    /* IDLE instruction: waiting for an interrupt */

enum { STOP_NONE, STOP_BUDGET, STOP_TRAP, STOP_REQUEST, STOP_BREAK };
static int stop;
static char trap_msg[256];
static uint32_t trap_pc;
static uint32_t breakpoint = 0xffffffff;
#define HIST 64
static uint32_t pc_hist[HIST];
static unsigned pc_hist_n;

static void trap (const char *what, const insn *i)
{
  if (stop == STOP_TRAP) return;
  stop = STOP_TRAP;
  trap_pc = i ? i->addr : pc;
  snprintf (trap_msg, sizeof trap_msg, "%s%s%s at %08x (cycle %llu)", what, i ? ": " : "",
            i ? op_names[i->op] : "", trap_pc, (unsigned long long) cycle);
}

/* delayed register writes: slot = cycle at which the value becomes visible */
#define RING 16
#define PQMAX 48
static struct { uint8_t reg; uint32_t val; } pq[RING][PQMAX];
static uint8_t pqn[RING];
static void ctrl_set (int id, uint32_t v);

static inline void sched (int reg, uint32_t val, int delay)
{
  unsigned s = (cycle + delay + 1) & (RING - 1);
  if (pqn[s] < PQMAX) { pq[s][pqn[s]].reg = reg; pq[s][pqn[s]].val = val; pqn[s]++; }
}
static inline void commit_writes (void)
{
  unsigned s = cycle & (RING - 1);
  for (int k = 0; k < pqn[s]; k++)
    {
      if (pq[s][k].reg < NREG) R[pq[s][k].reg] = pq[s][k].val;
      else ctrl_set (pq[s][k].reg - NREG, pq[s][k].val);
    }
  pqn[s] = 0;
}

/* stores take effect after every instruction of the cycle has read memory */
static struct { uint32_t a; uint64_t v; uint8_t size; } stq[32];
static int nst;

static uint64_t irq_shadow;          /* no interrupts up to and including this cycle */

/* pending branches */
static struct { uint64_t due; uint32_t target; } brq[8];
static int nbr;
static inline void branch (uint32_t target)
{
  if (nbr < 8) { brq[nbr].due = cycle + 6; brq[nbr].target = target; nbr++; }
}

/* ---- control registers and interrupts -------------------------------- */
#define CSR_GIE 1u
#define CSR_PGIE 2u
#define TSR_GIE 1u
#define TSR_SGIE 2u
static uint64_t tsc_base; static int tsc_on;

static uint32_t ctrl_get (int id)
{
  switch (id)
    {
    case C_CSR: return (CR[C_CSR] & 0x0000fffc) | (CR[C_TSR] & TSR_GIE) | (CR[C_CSR] & CSR_PGIE) | 0x14000100;
    case C_TSCL: return tsc_on ? (uint32_t) (cycle - tsc_base) : 0;
    case C_TSCH: return tsc_on ? (uint32_t) ((cycle - tsc_base) >> 32) : 0;
    case C_PCE1: return pc & ~31u;
    case C_ISR: case C_ICR: return 0;
    default: return CR[id];
    }
}
static void ctrl_set (int id, uint32_t v)
{
  switch (id)
    {
    case C_CSR:
      CR[C_CSR] = v & 0x0000fffe;
      CR[C_TSR] = (CR[C_TSR] & ~TSR_GIE) | (v & CSR_GIE);
      break;
    case C_TSR: CR[C_TSR] = v; break;
    case C_ISR: CR[C_IFR] |= v & 0xfff0; break;
    case C_ICR: CR[C_IFR] &= ~(v & 0xfff0); break;
    case C_IFR: break;
    case C_IER: CR[C_IER] = (v & 0xfffe) | 1; break;
    case C_ISTP: CR[C_ISTP] = (CR[C_ISTP] & 0x3ff) | (v & ~0x3ffu); break;
    case C_TSCL: case C_TSCH: if (!tsc_on) { tsc_on = 1; tsc_base = cycle; } break;
    case C_AMR: CR[id] = v; if (v) trap ("circular addressing (AMR) is not implemented", 0); break;
    default: CR[id] = v; break;
    }
}
void c6x_irq (int n) { if (n >= 4 && n < 16) CR[C_IFR] |= 1u << n; }

/* ---- operand helpers -------------------------------------------------- */
static inline uint32_t RV (const opnd *o) { return o->kind == K_REG ? R[o->r1] : (uint32_t) o->val; }
/* signed 40-bit view: a register pair is a long, a register or constant sign-extends */
static inline int64_t SL (const opnd *o)
{
  if (o->kind == K_PAIR) return ((int64_t) (int8_t) R[o->r1] << 32) | R[o->r2];
  return (int32_t) RV (o);
}
static inline uint64_t UL (const opnd *o)
{
  if (o->kind == K_PAIR) return ((uint64_t) (R[o->r1] & 0xff) << 32) | R[o->r2];
  return RV (o);
}
static inline uint64_t U64 (const opnd *o) { return ((uint64_t) R[o->r1] << 32) | R[o->r2]; }
static inline void W (const opnd *o, uint32_t v, int delay) { sched (o->r1, v, delay); }
static inline void W64 (const opnd *o, uint64_t v, int delay)
{ sched (o->r2, (uint32_t) v, delay); sched (o->r1, (uint32_t) (v >> 32), delay); }
/* integer result into a register or a 40-bit pair */
static inline void WL (const opnd *o, int64_t v, int delay)
{
  if (o->kind == K_PAIR) { sched (o->r2, (uint32_t) v, delay); sched (o->r1, (uint32_t) (v >> 32) & 0xff, delay); }
  else sched (o->r1, (uint32_t) v, delay);
}
static inline float F (const opnd *o) { uint32_t v = RV (o); float f; memcpy (&f, &v, 4); return f; }
static inline double D (const opnd *o) { uint64_t v = U64 (o); double d; memcpy (&d, &v, 8); return d; }
static int nan_trap;                 /* debugging aid: 1 = stop when a float op produces NaN, 2 = also infinity */
void c6x_set_nan_trap (int on) { nan_trap = on; }
static void trap_at (const char *what);
static inline void WF (const opnd *o, float f, int delay)
{ uint32_t v; memcpy (&v, &f, 4); W (o, v, delay); if (nan_trap && (isnan (f) || (nan_trap > 1 && isinf (f)))) trap_at ("non-finite single result"); }
static inline void WD (const opnd *o, double d, int delay)
{ uint64_t v; memcpy (&v, &d, 8); W64 (o, v, delay); if (nan_trap && (isnan (d) || (nan_trap > 1 && isinf (d)))) trap_at ("non-finite double result"); }
static inline int16_t LO (uint32_t v) { return (int16_t) v; }
static inline int16_t HI (uint32_t v) { return (int16_t) (v >> 16); }
static inline uint32_t ULO (uint32_t v) { return v & 0xffff; }
static inline uint32_t UHI (uint32_t v) { return v >> 16; }
static inline int32_t sat32 (int64_t v)
{
  if (v > 0x7fffffffLL) { CR[C_CSR] |= 0x200; return 0x7fffffff; }
  if (v < -0x80000000LL) { CR[C_CSR] |= 0x200; return (int32_t) 0x80000000; }
  return (int32_t) v;
}
static inline int32_t sat16 (int32_t v) { return v > 32767 ? 32767 : v < -32768 ? -32768 : v; }
static int32_t fp_to_int (double d, int trunc)
{
  if (isnan (d)) return 0;
  if (!trunc) d = nearbyint (d);
  if (d >= 2147483647.0) return 0x7fffffff;
  if (d <= -2147483648.0) return (int32_t) 0x80000000;
  return (int32_t) d;
}

static uint32_t ea (const insn *i, const opnd *m, int size)
{
  uint32_t base = R[m->r1];
  uint32_t off = m->r2 == 0xff ? (uint32_t) m->val : R[m->r2];
  if (m->mode & 0x10) off *= size;
  switch (m->mode & 0xf)
    {
    case 0: return base + off;
    case 1: return base - off;
    case 2: base += off; sched (m->r1, base, 0); return base;
    case 3: base -= off; sched (m->r1, base, 0); return base;
    case 4: sched (m->r1, base + off, 0); return base;
    default: sched (m->r1, base - off, 0); return base;
    }
}
static inline void store (uint32_t a, int size, uint64_t v)
{
  if (nst < 32) { stq[nst].a = a; stq[nst].v = v; stq[nst].size = size; nst++; }
}

static void trap_at (const char *what)
{
  if (stop == STOP_TRAP) return;
  stop = STOP_TRAP;
  trap_pc = cur_pc;
  snprintf (trap_msg, sizeof trap_msg, "%s at %08x (cycle %llu)", what, cur_pc, (unsigned long long) cycle);
}

/* ---- instructions that read operands over several cycles --------------
   Double-precision adds, compares and multiplies read the low words of their
   operands in the cycle they issue and the high words one to three cycles
   later, and deliver the low word of a double result a cycle before the high
   word (see the Pipeline table of each instruction).  TI's hand-written
   library routines are scheduled around exactly that.  */
#define DPMAX 16
static struct dpend { const insn *i; uint64_t issue; uint32_t a_lo, a_hi, b_lo, b_hi; } dpq[DPMAX];
static int ndp;

static inline uint32_t LOW (const opnd *o) { return o->kind == K_PAIR ? R[o->r2] : RV (o); }
static inline uint32_t HIGH (const opnd *o) { return o->kind == K_PAIR ? R[o->r1] : 0; }
static inline void WLH (const opnd *o, uint64_t v, int dlo, int dhi)
{ sched (o->r2, (uint32_t) v, dlo); sched (o->r1, (uint32_t) (v >> 32), dhi); }
static inline void WDD (const opnd *o, double d, int dlo, int dhi)
{
  uint64_t v; memcpy (&v, &d, 8); WLH (o, v, dlo, dhi);
  if (nan_trap && (isnan (d) || (nan_trap > 1 && isinf (d)))) trap_at ("non-finite double result");
}
static inline double mkd (uint32_t lo, uint32_t hi) { uint64_t v = ((uint64_t) hi << 32) | lo; double d; memcpy (&d, &v, 8); return d; }

static void dp_issue (const insn *i)
{
  if (ndp == DPMAX) { trap ("too many multi-cycle operations in flight", i); return; }
  struct dpend *p = &dpq[ndp++];
  p->i = i; p->issue = cycle;
  p->a_lo = LOW (&i->o[0]); p->b_lo = LOW (&i->o[1]);
  p->a_hi = HIGH (&i->o[0]); p->b_hi = HIGH (&i->o[1]);       /* overwritten when the real read cycle comes */
}
/* Finish operation p.  `late` = cycles still to go before the result would
   normally be computed (non-zero only when an interrupt forces completion). */
static void dp_finish (struct dpend *p, int now)
{
  const insn *i = p->i;
  const opnd *dst = &i->o[2];
  int k = (int) (cycle - p->issue);            /* cycles since issue */
  double a = mkd (p->a_lo, p->a_hi), b = mkd (p->b_lo, p->b_hi);
  float fa; memcpy (&fa, &p->a_lo, 4);
  #define REM(d) (now ? 0 : ((d) - k < 0 ? 0 : (d) - k))
  switch (i->op)
    {
    case OP_ADDDP: WDD (dst, a + b, REM (5), REM (6)); break;
    case OP_SUBDP: WDD (dst, a - b, REM (5), REM (6)); break;
    case OP_MPYDP: WDD (dst, a * b, REM (8), REM (9)); break;
    case OP_MPYSPDP: WDD (dst, (double) fa * b, REM (5), REM (6)); break;
    case OP_CMPEQDP: sched (dst->r1, a == b, REM (1)); break;
    case OP_CMPGTDP: sched (dst->r1, a > b, REM (1)); break;
    case OP_CMPLTDP: sched (dst->r1, a < b, REM (1)); break;
    default: break;
    }
  #undef REM
}
/* called at the start of every cycle, after register writes for it have landed */
static void dp_step (void)
{
  for (int n = 0; n < ndp; n++)
    {
      struct dpend *p = &dpq[n];
      const insn *i = p->i;
      int k = (int) (cycle - p->issue);
      int last;
      if (i->op == OP_MPYDP)
        {
          /* E1: src1_l src2_l, E2: src1_l src2_h, E3: src1_h src2_l, E4: src1_h src2_h */
          if (k == 1) p->b_hi = HIGH (&i->o[1]);
          if (k == 2) p->a_hi = HIGH (&i->o[0]);
          last = 3;
        }
      else
        {
          if (k == 1) { p->a_hi = HIGH (&i->o[0]); p->b_hi = HIGH (&i->o[1]); }
          last = 1;
        }
      if (k >= last)
        {
          dp_finish (p, 0);
          dpq[n] = dpq[--ndp];
          n--;
        }
    }
}
static void dp_flush (void)
{
  for (int n = 0; n < ndp; n++)
    {
      struct dpend *p = &dpq[n];
      int k = (int) (cycle - p->issue);
      if (k < 1) p->b_hi = HIGH (&p->i->o[1]);
      if (k < (p->i->op == OP_MPYDP ? 2 : 1)) p->a_hi = HIGH (&p->i->o[0]);
      dp_finish (p, 1);
    }
  ndp = 0;
}

/* ---- loop buffer (chapter 7) ------------------------------------------ */
#define SP_MAXLEN 48
enum { SP_COUNT, SP_COUNT_D, SP_WHILE };
static struct {
  int active, kind, ii;
  int wreg, wneg;                 /* SPLOOPW condition */
  uint64_t start;                 /* cycle of body cycle 0 */
  int loading;                    /* SPKERNEL not reached yet */
  int dynlen;
  int skip0;                      /* SPLOOP entered with ILC = 0: the body executes as NOPs */
  int niter;                      /* iterations started, including the one run from program memory */
  int terminated;
  int64_t term;                   /* first cycle (relative) after the last kernel stage boundary */
  int delay;                      /* SPKERNEL fetch delay in cycles */
  int fetch_off;                  /* program memory fetch disabled */
  const insn *body[SP_MAXLEN][10];
  uint8_t nbody[SP_MAXLEN];
  int blen;                       /* body cycles recorded so far: nbody[ld] is 0 from here up */
} sp;
static uint32_t wreg_hist[8];
static unsigned sp_mask;          /* units masked by SPMASK in the current cycle */

static void exec (const insn *i, uint32_t pkt_next);

static void sp_start (const insn *i, int kind)
{
  memset (sp.nbody, 0, sizeof sp.nbody);
  sp.blen = 0;
  sp.active = 1; sp.kind = kind; sp.ii = i->o[0].val;
  sp.start = cycle + 1; sp.loading = 1; sp.dynlen = 0; sp.skip0 = 0; sp.niter = 1;
  sp.terminated = 0; sp.term = 0; sp.delay = 0; sp.fetch_off = 0;
  sp.wreg = i->creg; sp.wneg = i->cneg;
  if (sp.ii < 1) { trap ("bad iteration interval", i); return; }
  if (kind == SP_COUNT)
    {
      if (CR[C_ILC] == 0) { sp.skip0 = 1; sp.niter = 0; sp.terminated = 1; sp.term = 0; }
      else CR[C_ILC]--;
    }
  CR[C_TSR] |= 0x4000;
}
static void sp_idle (void) { sp.active = 0; sp.fetch_off = 0; CR[C_TSR] &= ~0x4000u; }

/* x / d and x % d for x >= 0, d > 0: 32-bit division when it fits (a 64-bit
   divide costs several times as much, and these run every cycle of a loop). */
static inline int64_t sp_div (int64_t x, int d)
{
  if (d == 1) return x;
  return (uint64_t) x >> 32 ? x / d : (int64_t) ((uint32_t) x / (uint32_t) d);
}
static inline int64_t sp_mod (int64_t x, int d)
{
  if (d == 1) return 0;
  return (uint64_t) x >> 32 ? x % d : (int64_t) ((uint32_t) x % (uint32_t) d);
}

/* instructions of iterations 1.. that fall on this cycle */
static void sp_exec_buffer (void)
{
  int64_t n = (int64_t) (cycle - sp.start);
  if (n < 0) return;
  int64_t jmax = sp_div (n, sp.ii);
  if (jmax > sp.niter - 1) jmax = sp.niter - 1;
  if (!sp.blen) return;
  int64_t jmin = n - (sp.blen - 1) + sp.ii - 1;       /* older iterations are past the end of the body */
  jmin = jmin <= 0 ? 1 : sp_div (jmin, sp.ii);
  if (jmin < 1) jmin = 1;
  for (int64_t j = jmax; j >= jmin; j--)
    {
      int64_t ld = n - j * sp.ii;
      if (ld < 0 || ld >= SP_MAXLEN) continue;
      for (int k = 0; k < sp.nbody[ld]; k++)
        {
          const insn *b = sp.body[ld][k];
          if (b->unit < 8 && (sp_mask >> b->unit & 1)) continue;
          exec (b, 0);
        }
    }
}
/* bookkeeping at the end of a cycle */
static void sp_end_cycle (void)
{
  int64_t n = (int64_t) (cycle - sp.start);
  if (n < 0) return;
  if (!sp.terminated && sp_mod (n + 1, sp.ii) == 0)                 /* stage boundary */
    {
      if (sp.kind == SP_WHILE)
        {
          if (n >= 3)
            {
              uint32_t c = wreg_hist[(cycle - 3) & 7];
              if ((c != 0) == sp.wneg)                         /* condition false: stop, no epilog (7.10) */
                {
                  int loading = sp.loading;
                  sp_idle ();
                  if (loading) trap ("SPLOOPW ended before SPKERNEL", 0);
                  return;
                }
            }
          sp.niter++;
        }
      else if (sp.kind == SP_COUNT_D && n < 3)
        sp.niter++;
      else if (CR[C_ILC] == 0)
        { sp.terminated = 1; sp.term = n + 1; }
      else
        { CR[C_ILC]--; sp.niter++; }
    }
  if (!sp.loading && sp.terminated)
    {
      int64_t done = sp.niter ? (int64_t) (sp.niter - 1) * sp.ii + sp.dynlen : 0;   /* buffer empty from here */
      int64_t resume = sp.term + sp.delay;
      int64_t lastload = (int64_t) ((sp.dynlen + sp.ii - 1) / sp.ii) * sp.ii;
      if (resume > done) resume = done;
      if (resume < lastload) resume = lastload;
      if (n + 1 >= resume) sp.fetch_off = 0;
      if (n + 1 >= done && n + 1 >= resume) sp_idle ();
    }
}

/* ---- instruction execution -------------------------------------------- */
#define A (&i->o[0])
#define B (&i->o[1])
#define C (&i->o[2])
#define DD (&i->o[3])
#define MPY16(x, y, dst) W (dst, (uint32_t) ((int32_t) (x) * (int32_t) (y)), 1)

static void load (const insn *i, int size, int sign)
{
  uint32_t a = ea (i, A, size);
  uint64_t v = mem_read (a, size);
  if (size == 8) { W64 (B, v, 4); return; }
  if (sign) v = size == 1 ? (uint64_t) (int64_t) (int8_t) v : size == 2 ? (uint64_t) (int64_t) (int16_t) v : v;
  W (B, (uint32_t) v, 4);
}

static void exec (const insn *i, uint32_t pkt_next)
{
  cur_pc = i->addr;
  switch (i->op)                       /* effects that do not depend on the predicate */
    {
    case OP_SPLOOPW: sp_start (i, SP_WHILE); return;
    case OP_B: case OP_BNOP: case OP_BDEC: case OP_BPOS: case OP_CALLP:
      /* The delay slots of a branch cannot be interrupted, taken or not.  Compiled
         code relies on this, e.g. to keep an interrupt from separating MVC ILC
         from its SPLOOP behind a conditional branch.  */
      irq_shadow = cycle + 5;
      break;
    default: break;
    }
  if (i->creg >= 0 && ((R[i->creg] != 0) == i->cneg))
    return;
  switch (i->op)
    {
    case OP_NOP: case OP_SPMASK: break;
    case OP_SPMASKR: trap ("loop buffer reload is not implemented", i); break;
    case OP_SPLOOP: sp_start (i, SP_COUNT); break;
    case OP_SPLOOPD: sp_start (i, SP_COUNT_D); break;
    case OP_SPKERNEL:
      if (sp.active && sp.loading)
        {
          sp.loading = 0;
          sp.dynlen = (int) (cycle - sp.start) + 1;
          sp.delay = A->val * sp.ii + B->val;
          sp.fetch_off = 1;
          if (sp.kind == SP_WHILE) sp.delay = 0;
        }
      break;

    /* ---- moves and constants ---- */
    case OP_MV: W (B, RV (A), 0); break;
    case OP_MVD: W (B, RV (A), 3); break;
    case OP_MVK: W (B, (uint32_t) A->val, 0); break;
    case OP_MVKH: W (B, (R[B->r1] & 0xffff) | ((uint32_t) A->val & 0xffff0000), 0); break;
    case OP_ADDK: W (B, R[B->r1] + (uint32_t) A->val, 0); break;
    case OP_MVC:
      if (A->kind == K_CTRL) W (B, ctrl_get (A->r1), 0);
      else sched (NREG + B->r1, RV (A), (B->r1 == C_ILC || B->r1 == C_RILC) ? 3 : 0);
      break;

    /* ---- integer arithmetic ---- */
    case OP_ADD: WL (C, SL (A) + SL (B), 0); break;
    case OP_ADDU: WL (C, (int64_t) (UL (A) + UL (B)), 0); break;
    case OP_SUB: WL (C, SL (A) - SL (B), 0); break;
    case OP_SUBU: WL (C, (int64_t) (UL (A) - UL (B)), 0); break;
    case OP_SADD:
      if (C->kind == K_PAIR)
        {
          int64_t v = SL (A) + SL (B);
          if (v > 0x7fffffffffLL) v = 0x7fffffffffLL; else if (v < -0x8000000000LL) v = -0x8000000000LL;
          WL (C, v, 0);
        }
      else W (C, (uint32_t) sat32 (SL (A) + SL (B)), 0);
      break;
    case OP_SSUB:
      if (C->kind == K_PAIR)
        {
          int64_t v = SL (A) - SL (B);
          if (v > 0x7fffffffffLL) v = 0x7fffffffffLL; else if (v < -0x8000000000LL) v = -0x8000000000LL;
          WL (C, v, 0);
        }
      else W (C, (uint32_t) sat32 (SL (A) - SL (B)), 0);
      break;
    case OP_SUBC:
      {
        uint32_t a = RV (A), b = RV (B);
        W (C, a >= b ? ((a - b) << 1) + 1 : a << 1, 0);
        break;
      }
    case OP_ADDAB: W (C, RV (A) + RV (B), 0); break;
    case OP_ADDAH: W (C, RV (A) + RV (B) * 2, 0); break;
    case OP_ADDAW: W (C, RV (A) + RV (B) * 4, 0); break;
    case OP_ADDAD: W (C, RV (A) + RV (B) * 8, 0); break;
    case OP_SUBAB: W (C, RV (A) - RV (B), 0); break;
    case OP_SUBAH: W (C, RV (A) - RV (B) * 2, 0); break;
    case OP_SUBAW: W (C, RV (A) - RV (B) * 4, 0); break;
    case OP_AND: W (C, RV (A) & RV (B), 0); break;
    case OP_ANDN: W (C, RV (A) & ~RV (B), 0); break;
    case OP_OR: W (C, RV (A) | RV (B), 0); break;
    case OP_XOR: W (C, RV (A) ^ RV (B), 0); break;
    case OP_CMPEQ: W (C, SL (A) == SL (B), 0); break;
    case OP_CMPGT: W (C, SL (A) > SL (B), 0); break;
    case OP_CMPLT: W (C, SL (A) < SL (B), 0); break;
    case OP_CMPGTU: W (C, UL (A) > UL (B), 0); break;
    case OP_CMPLTU: W (C, UL (A) < UL (B), 0); break;

    /* ---- shifts and bit fields ---- */
    case OP_SHL:
      {
        unsigned n = RV (B) & 0x3f;
        if (C->kind == K_PAIR) WL (C, n >= 40 ? 0 : (int64_t) ((UL (A) << n) & 0xffffffffffULL), 0);
        else W (C, n >= 32 ? 0 : RV (A) << n, 0);
        break;
      }
    case OP_SHR:
      {
        unsigned n = RV (B) & 0x3f;
        if (C->kind == K_PAIR) WL (C, SL (A) >> (n > 39 ? 39 : n), 0);
        else W (C, (uint32_t) ((int32_t) RV (A) >> (n > 31 ? 31 : n)), 0);
        break;
      }
    case OP_SHRU:
      {
        unsigned n = RV (B) & 0x3f;
        if (C->kind == K_PAIR) WL (C, n >= 40 ? 0 : (int64_t) (UL (A) >> n), 0);
        else W (C, n >= 32 ? 0 : RV (A) >> n, 0);
        break;
      }
    case OP_SSHL:
      {
        unsigned n = RV (B) & 0x1f;
        W (C, (uint32_t) sat32 ((int64_t) (int32_t) RV (A) << n), 0);
        break;
      }
    case OP_ROTL:
      {
        unsigned n = RV (B) & 0x1f; uint32_t v = RV (A);
        W (C, n ? (v << n) | (v >> (32 - n)) : v, 1);
        break;
      }
    case OP_EXT: case OP_EXTU: case OP_SET: case OP_CLR:
      {
        unsigned ca, cb; const opnd *dst;
        if (i->o[3].kind != K_NONE) { ca = B->val & 31; cb = C->val & 31; dst = DD; }
        else { uint32_t r = RV (B); ca = (r >> 5) & 31; cb = r & 31; dst = C; }
        uint32_t v = RV (A);
        if (i->op == OP_EXT) v = (uint32_t) ((int32_t) (v << ca) >> cb);
        else if (i->op == OP_EXTU) v = (v << ca) >> cb;
        else
          {
            uint32_t m = 0;
            if (cb >= ca) m = (cb - ca == 31 ? 0xffffffffu : ((1u << (cb - ca + 1)) - 1)) << ca;
            v = i->op == OP_SET ? v | m : v & ~m;
          }
        W (dst, v, 0);
        break;
      }
    case OP_LMBD:
      {
        uint32_t v = RV (B); unsigned n = 0;
        if (!(RV (A) & 1)) v = ~v;
        while (n < 32 && !(v & 0x80000000u)) { v <<= 1; n++; }
        W (C, n, 0);
        break;
      }
    case OP_NORM:
      {
        unsigned n = 0;
        if (A->kind == K_PAIR)
          {
            int64_t v = SL (A); if (v < 0) v = ~v;
            while (n < 39 && !(v & (1LL << 38))) { v <<= 1; n++; }
          }
        else
          {
            int32_t v = (int32_t) RV (A); if (v < 0) v = ~v;
            while (n < 31 && !(v & 0x40000000)) { v <<= 1; n++; }
          }
        W (B, n, 0);
        break;
      }

    /* ---- multiplies ---- */
    case OP_MPY: MPY16 (LO (RV (A)), LO (RV (B)), C); break;
    case OP_MPYU: W (C, ULO (RV (A)) * ULO (RV (B)), 1); break;
    case OP_MPYSU: W (C, (uint32_t) ((int32_t) LO (RV (A)) * (int32_t) ULO (RV (B))), 1); break;
    case OP_MPYUS: W (C, (uint32_t) ((int32_t) ULO (RV (A)) * (int32_t) LO (RV (B))), 1); break;
    case OP_MPYH: MPY16 (HI (RV (A)), HI (RV (B)), C); break;
    case OP_MPYHU: W (C, UHI (RV (A)) * UHI (RV (B)), 1); break;
    case OP_MPYHSU: W (C, (uint32_t) ((int32_t) HI (RV (A)) * (int32_t) UHI (RV (B))), 1); break;
    case OP_MPYHUS: W (C, (uint32_t) ((int32_t) UHI (RV (A)) * (int32_t) HI (RV (B))), 1); break;
    case OP_MPYHL: MPY16 (HI (RV (A)), LO (RV (B)), C); break;
    case OP_MPYHLU: W (C, UHI (RV (A)) * ULO (RV (B)), 1); break;
    case OP_MPYHSLU: W (C, (uint32_t) ((int32_t) HI (RV (A)) * (int32_t) ULO (RV (B))), 1); break;
    case OP_MPYHULS: W (C, (uint32_t) ((int32_t) UHI (RV (A)) * (int32_t) LO (RV (B))), 1); break;
    case OP_MPYLH: MPY16 (LO (RV (A)), HI (RV (B)), C); break;
    case OP_MPYLHU: W (C, ULO (RV (A)) * UHI (RV (B)), 1); break;
    case OP_MPYLSHU: W (C, (uint32_t) ((int32_t) LO (RV (A)) * (int32_t) UHI (RV (B))), 1); break;
    case OP_MPYLUHS: W (C, (uint32_t) ((int32_t) ULO (RV (A)) * (int32_t) HI (RV (B))), 1); break;
    case OP_SMPY: W (C, (uint32_t) sat32 ((int64_t) LO (RV (A)) * LO (RV (B)) * 2), 1); break;
    case OP_SMPYH: W (C, (uint32_t) sat32 ((int64_t) HI (RV (A)) * HI (RV (B)) * 2), 1); break;
    case OP_SMPYHL: W (C, (uint32_t) sat32 ((int64_t) HI (RV (A)) * LO (RV (B)) * 2), 1); break;
    case OP_SMPYLH: W (C, (uint32_t) sat32 ((int64_t) LO (RV (A)) * HI (RV (B)) * 2), 1); break;
    case OP_MPYI: W (C, RV (A) * RV (B), 8); break;
    case OP_MPYID: WLH (C, (uint64_t) ((int64_t) (int32_t) RV (A) * (int32_t) RV (B)), 8, 9); break;
    case OP_MPY32:
      if (C->kind == K_PAIR) W64 (C, (uint64_t) ((int64_t) (int32_t) RV (A) * (int32_t) RV (B)), 3);
      else W (C, RV (A) * RV (B), 3);
      break;
    case OP_MPY32U: W64 (C, (uint64_t) RV (A) * RV (B), 3); break;
    case OP_MPY32SU: W64 (C, (uint64_t) ((int64_t) (int32_t) RV (A) * (int64_t) RV (B)), 3); break;
    case OP_MPY32US: W64 (C, (uint64_t) ((int64_t) RV (A) * (int32_t) RV (B)), 3); break;
    case OP_MPYLI: W64 (C, (uint64_t) ((int64_t) LO (RV (A)) * (int32_t) RV (B)), 3); break;
    case OP_MPYHI: W64 (C, (uint64_t) ((int64_t) HI (RV (A)) * (int32_t) RV (B)), 3); break;
    case OP_MPYLIR: W (C, (uint32_t) (((int64_t) LO (RV (A)) * (int32_t) RV (B) + 0x4000) >> 15), 3); break;
    case OP_MPYHIR: W (C, (uint32_t) (((int64_t) HI (RV (A)) * (int32_t) RV (B) + 0x4000) >> 15), 3); break;

    /* ---- packed 16-bit operations ---- */
    case OP_ADD2: { uint32_t a = RV (A), b = RV (B); W (C, ((a + b) & 0xffff) | (((a >> 16) + (b >> 16)) << 16), 0); break; }
    case OP_SUB2: { uint32_t a = RV (A), b = RV (B); W (C, ((a - b) & 0xffff) | (((a >> 16) - (b >> 16)) << 16), 0); break; }
    case OP_PACK2: W (C, (RV (A) << 16) | ULO (RV (B)), 0); break;
    case OP_PACKH2: W (C, (RV (A) & 0xffff0000) | UHI (RV (B)), 0); break;
    case OP_PACKLH2: W (C, (RV (A) << 16) | UHI (RV (B)), 0); break;
    case OP_PACKHL2: W (C, (RV (A) & 0xffff0000) | ULO (RV (B)), 0); break;
    case OP_MAX2: case OP_MIN2:
      {
        uint32_t a = RV (A), b = RV (B);
        int16_t l = i->op == OP_MAX2 ? (LO (a) > LO (b) ? LO (a) : LO (b)) : (LO (a) < LO (b) ? LO (a) : LO (b));
        int16_t h = i->op == OP_MAX2 ? (HI (a) > HI (b) ? HI (a) : HI (b)) : (HI (a) < HI (b) ? HI (a) : HI (b));
        W (C, ((uint32_t) (uint16_t) h << 16) | (uint16_t) l, 0);
        break;
      }
    case OP_SHR2: case OP_SHRU2:
      {
        uint32_t a = RV (A); unsigned n = RV (B) & 0x1f; if (n > 15) n = 15;
        uint32_t l, h;
        if (i->op == OP_SHR2) { l = (uint16_t) (LO (a) >> n); h = (uint16_t) (HI (a) >> n); }
        else { l = ULO (a) >> n; h = UHI (a) >> n; }
        W (C, (h << 16) | l, 0);
        break;
      }
    case OP_DOTP2:
      {
        uint32_t a = RV (A), b = RV (B);
        int64_t v = (int64_t) LO (a) * LO (b) + (int64_t) HI (a) * HI (b);
        if (C->kind == K_PAIR) W64 (C, (uint64_t) v, 3); else W (C, (uint32_t) v, 3);
        break;
      }
    case OP_MPY2:
      {
        uint32_t a = RV (A), b = RV (B);
        sched (C->r2, (uint32_t) ((int32_t) LO (a) * LO (b)), 3);
        sched (C->r1, (uint32_t) ((int32_t) HI (a) * HI (b)), 3);
        break;
      }
    case OP_SPACK2:
      {
        uint32_t a = RV (A), b = RV (B);
        W (C, ((uint32_t) (uint16_t) sat16 ((int32_t) a) << 16) | (uint16_t) sat16 ((int32_t) b), 0);
        break;
      }

    /* ---- packed 8-bit operations ---- */
    case OP_PACKL4: { uint32_t a = RV (A), b = RV (B);
        W (C, ((a & 0x00ff0000) << 8) | ((a & 0xff) << 16) | ((b & 0x00ff0000) >> 8) | (b & 0xff), 0); break; }
    case OP_PACKH4: { uint32_t a = RV (A), b = RV (B);
        W (C, (a & 0xff000000) | ((a & 0xff00) << 8) | ((b & 0xff000000) >> 16) | ((b & 0xff00) >> 8), 0); break; }
    case OP_ADD4: case OP_SUB4: case OP_SUBABS4: case OP_SADDU4: case OP_MINU4: case OP_MAXU4: case OP_AVGU4:
      {
        uint32_t a = RV (A), b = RV (B), r = 0;
        for (int k = 0; k < 32; k += 8)
          {
            int x = (a >> k) & 0xff, y = (b >> k) & 0xff, v;
            switch (i->op)
              {
              case OP_ADD4: v = x + y; break;
              case OP_SUB4: v = x - y; break;
              case OP_SUBABS4: v = x > y ? x - y : y - x; break;
              case OP_SADDU4: v = x + y > 255 ? 255 : x + y; break;
              case OP_MINU4: v = x < y ? x : y; break;
              case OP_MAXU4: v = x > y ? x : y; break;
              default: v = (x + y + 1) >> 1; break;
              }
            r |= (uint32_t) (v & 0xff) << k;
          }
        W (C, r, i->op == OP_AVGU4 ? 1 : 0);
        break;
      }
    case OP_CMPEQ4: case OP_CMPGTU4:
      {
        uint32_t a = RV (A), b = RV (B), r = 0;
        for (int k = 0; k < 4; k++)
          {
            unsigned x = (a >> (8 * k)) & 0xff, y = (b >> (8 * k)) & 0xff;
            if (i->op == OP_CMPEQ4 ? x == y : x > y) r |= 1u << k;
          }
        W (C, r, 0);
        break;
      }
    case OP_CMPEQ2: case OP_CMPGT2:
      {
        uint32_t a = RV (A), b = RV (B), r = 0;
        if (i->op == OP_CMPEQ2 ? LO (a) == LO (b) : LO (a) > LO (b)) r |= 1;
        if (i->op == OP_CMPEQ2 ? HI (a) == HI (b) : HI (a) > HI (b)) r |= 2;
        W (C, r, 0);
        break;
      }
    case OP_AVG2: { uint32_t a = RV (A), b = RV (B);
        W (C, ((uint32_t) (uint16_t) ((HI (a) + HI (b) + 1) >> 1) << 16) | (uint16_t) ((LO (a) + LO (b) + 1) >> 1), 1); break; }
    case OP_SADD2: { uint32_t a = RV (A), b = RV (B);
        W (C, ((uint32_t) (uint16_t) sat16 (HI (a) + HI (b)) << 16) | (uint16_t) sat16 (LO (a) + LO (b)), 0); break; }
    case OP_SHLMB: W (C, (RV (B) << 8) | (RV (A) >> 24), 0); break;
    case OP_SHRMB: W (C, (RV (B) >> 8) | (RV (A) << 24), 0); break;
    case OP_DOTPU4: case OP_DOTPSU4:
      {
        uint32_t a = RV (A), b = RV (B); int64_t v = 0;
        for (int k = 0; k < 32; k += 8)
          v += (int64_t) (i->op == OP_DOTPSU4 ? (int8_t) (a >> k) : (int) ((a >> k) & 0xff)) * (int) ((b >> k) & 0xff);
        W (C, (uint32_t) v, 3);
        break;
      }
    case OP_DOTPN2: { uint32_t a = RV (A), b = RV (B);
        W (C, (uint32_t) ((int32_t) HI (a) * HI (b) - (int32_t) LO (a) * LO (b)), 3); break; }
    case OP_SMPY2:
      {
        uint32_t a = RV (A), b = RV (B);
        sched (C->r2, (uint32_t) sat32 ((int64_t) LO (a) * LO (b) * 2), 3);
        sched (C->r1, (uint32_t) sat32 ((int64_t) HI (a) * HI (b) * 2), 3);
        break;
      }

    /* ---- floating point ---- */
    case OP_ADDSP: WF (C, F (A) + F (B), 3); break;
    case OP_SUBSP: WF (C, F (A) - F (B), 3); break;
    case OP_MPYSP: WF (C, F (A) * F (B), 3); break;
    case OP_ADDDP: case OP_SUBDP: case OP_MPYDP: case OP_MPYSPDP:
    case OP_CMPEQDP: case OP_CMPGTDP: case OP_CMPLTDP:
      dp_issue (i);
      break;
    case OP_MPYSP2DP: WDD (C, (double) F (A) * (double) F (B), 3, 4); break;
    case OP_INTSP: WF (B, (float) (int32_t) RV (A), 3); break;
    case OP_INTSPU: WF (B, (float) RV (A), 3); break;
    case OP_INTDP: WDD (B, (double) (int32_t) RV (A), 3, 4); break;
    case OP_INTDPU: WDD (B, (double) RV (A), 3, 4); break;
    case OP_SPINT: W (B, (uint32_t) fp_to_int (F (A), 0), 3); break;
    case OP_SPTRUNC: W (B, (uint32_t) fp_to_int (F (A), 1), 3); break;
    case OP_DPINT: W (B, (uint32_t) fp_to_int (D (A), 0), 3); break;
    case OP_DPTRUNC: W (B, (uint32_t) fp_to_int (D (A), 1), 3); break;
    case OP_SPDP: WDD (B, (double) F (A), 0, 1); break;
    case OP_DPSP: WF (B, (float) D (A), 3); break;
    case OP_ABSSP: W (B, RV (A) & 0x7fffffff, 0); break;
    case OP_ABSDP: WLH (B, U64 (A) & 0x7fffffffffffffffULL, 0, 1); break;
    case OP_RCPSP: WF (B, 1.0f / F (A), 0); break;
    case OP_RCPDP: WDD (B, 1.0 / D (A), 0, 1); break;
    case OP_RSQRSP: WF (B, 1.0f / sqrtf (F (A)), 0); break;
    case OP_RSQRDP: WDD (B, 1.0 / sqrt (D (A)), 0, 1); break;
    case OP_CMPEQSP: W (C, F (A) == F (B), 0); break;
    case OP_CMPGTSP: W (C, F (A) > F (B), 0); break;
    case OP_CMPLTSP: W (C, F (A) < F (B), 0); break;

    /* ---- memory ---- */
    case OP_LDB: load (i, 1, 1); break;
    case OP_LDBU: load (i, 1, 0); break;
    case OP_LDH: load (i, 2, 1); break;
    case OP_LDHU: load (i, 2, 0); break;
    case OP_LDW: case OP_LDNW: load (i, 4, 0); break;
    case OP_LDDW: case OP_LDNDW: load (i, 8, 0); break;
    case OP_STB: store (ea (i, B, 1), 1, RV (A)); break;
    case OP_STH: store (ea (i, B, 2), 2, RV (A)); break;
    case OP_STW: case OP_STNW: store (ea (i, B, 4), 4, RV (A)); break;
    case OP_STDW: case OP_STNDW: store (ea (i, B, 8), 8, U64 (A)); break;

    /* ---- control flow ---- */
    case OP_B: case OP_BNOP:
      if (A->kind == K_ADDR) branch ((uint32_t) A->val);
      else if (A->kind == K_REG) branch (R[A->r1]);
      else if (A->kind == K_CTRL && A->r1 == C_IRP)
        {
          branch (CR[C_IRP]);
          CR[C_TSR] = CR[C_ITSR] & ~0x4000u;
        }
      else if (A->kind == K_CTRL && A->r1 == C_NRP)
        {
          branch (CR[C_NRP]);
          CR[C_TSR] = CR[C_NTSR] & ~0x4000u;
        }
      else trap ("branch operand", i);
      break;
    case OP_CALLP:
      branch ((uint32_t) A->val);
      W (B, pkt_next, 0);
      break;
    case OP_ADDKPC: W (B, (uint32_t) A->val, 0); break;
    case OP_BDEC:
      if ((int32_t) R[B->r1] >= 0) { branch ((uint32_t) A->val); W (B, R[B->r1] - 1, 0); }
      break;
    case OP_BPOS:
      if ((int32_t) R[B->r1] >= 0) branch ((uint32_t) A->val);
      break;
    case OP_DINT:
      CR[C_TSR] = (CR[C_TSR] & ~(TSR_SGIE | TSR_GIE)) | ((CR[C_TSR] & TSR_GIE) ? TSR_SGIE : 0);
      break;
    case OP_RINT:
      CR[C_TSR] = (CR[C_TSR] & ~TSR_GIE) | ((CR[C_TSR] & TSR_SGIE) ? TSR_GIE : 0);
      break;
    case OP_IDLE: halted = 1; break;

    default:
      trap ("unimplemented instruction", i);
      break;
    }
}

/* ---- one cycle --------------------------------------------------------- */
static uint32_t skip_headers (uint32_t a)
{
  insn *i;
  while ((i = at (a)) && (i->flags & F_HEADER)) a += 4;
  return a;
}

/* Everything already issued completes before the first instruction of an
   interrupt service routine executes (the hardware spends several cycles
   fetching it), so results still in flight must land now, in order.  */
static void flush_writes (void)
{
  dp_flush ();
  for (unsigned k = 0; k < RING; k++)
    {
      unsigned s = (cycle + k) & (RING - 1);
      for (int j = 0; j < pqn[s]; j++)
        {
          if (pq[s][j].reg < NREG) R[pq[s][j].reg] = pq[s][j].val;
          else ctrl_set (pq[s][j].reg - NREG, pq[s][j].val);
        }
      pqn[s] = 0;
    }
}

static void take_interrupt (int n)
{
  flush_writes ();
  CR[C_IRP] = pc;
  CR[C_ITSR] = CR[C_TSR];
  CR[C_CSR] = (CR[C_CSR] & ~CSR_PGIE) | ((CR[C_TSR] & TSR_GIE) ? CSR_PGIE : 0);
  CR[C_TSR] &= ~TSR_GIE;
  CR[C_IFR] &= ~(1u << n);
  CR[C_ISTP] = (CR[C_ISTP] & ~0x3ffu) | (n << 5);
  pc = (CR[C_ISTP] & ~0x3ffu) + 32 * n;
  halted = 0;
}

static void step (void)
{
  commit_writes ();
  if (ndp) dp_step ();
  for (int k = 0; k < nbr; k++)
    if (brq[k].due == cycle)
      {
        pc = brq[k].target;
        idle = 0;
        if (sp.active) sp_idle ();
        brq[k] = brq[--nbr];
        k--;
      }
  if (sp.active && sp.kind == SP_WHILE && sp.wreg >= 0)
    wreg_hist[cycle & 7] = R[sp.wreg];

  /* maskable interrupts: not inside branch delay slots, a multi-cycle NOP or the loop buffer */
  if ((CR[C_IFR] & CR[C_IER] & 0xfff0) && (CR[C_TSR] & TSR_GIE) && (CR[C_IER] & 2)
      && !nbr && !idle && !sp.active && cycle > irq_shadow)
    {
      uint32_t p = CR[C_IFR] & CR[C_IER] & 0xfff0;
      int n = 15;
      while (!(p >> n & 1)) n--;       /* lowest number = highest priority */
      for (int k = 4; k < 16; k++) if (p >> k & 1) { n = k; break; }
      take_interrupt (n);
    }
  else if (halted && (CR[C_IFR] & CR[C_IER] & 0xfff0))
    halted = 0;

  nst = 0;
  sp_mask = 0;

  /* the execute packet fetched from program memory this cycle, if any */
  const insn *pkt[16];
  int np = 0;
  uint32_t pkt_next = pc;
  int nops = 0;
  if (idle > 0) idle--;
  else if (!halted && !(sp.active && sp.fetch_off))
    {
      uint32_t a = skip_headers (pc);
      insn *i = at (a);
      if (a == breakpoint && stop == STOP_NONE) { stop = STOP_BREAK; pc = a; return; }
      pc_hist[pc_hist_n++ % HIST] = a;
      do
        {
          if (!i || !(i->flags & F_VALID)) { pc = a; trap ("no valid instruction", i); return; }
          if (np < 16) pkt[np++] = i;
          if (i->nops > nops) nops = i->nops;
          if (i->op == OP_SPMASK || i->op == OP_SPMASKR)
            for (int k = 0; k < 4; k++)
              if (i->o[k].kind == K_UNIT) sp_mask |= 1u << i->o[k].r1;
          a = skip_headers (a + i->size);
          i = at (a);
        }
      while (i && (i->flags & F_PAR_PREV));
      pkt_next = a;
    }

  int sp_was_active = sp.active;
  if (sp.active) sp_exec_buffer ();

  if (np)
    {
      int loading = sp.active && sp.loading;
      int64_t ld = loading ? (int64_t) (cycle - sp.start) : -1;
      pc = pkt_next;
      idle = nops;
      for (int k = 0; k < np; k++)
        {
          const insn *i = pkt[k];
          int masked = i->unit < 8 && (sp_mask >> i->unit & 1);
          int loop_op = i->op == OP_SPKERNEL || i->op == OP_SPMASK || i->op == OP_SPMASKR;
          if (loading && ld >= 0 && !masked && !loop_op)
            {
              if (ld >= SP_MAXLEN || sp.nbody[ld] >= 10) { trap ("loop body too long", i); return; }
              sp.body[ld][sp.nbody[ld]++] = i;
              if (ld >= sp.blen) sp.blen = (int) ld + 1;
              if (sp.skip0) continue;               /* zero iterations: the body runs as NOPs */
            }
          exec (i, pkt_next);
        }
    }

  for (int k = 0; k < nst; k++) mem_write (stq[k].a, stq[k].size, stq[k].v);
  if (sp.active && sp_was_active) sp_end_cycle ();
  cycle++;
}

/* ---- API ---------------------------------------------------------------- */
int c6x_run (uint64_t cycles)
{
  uint64_t end = cycle + cycles;
  stop = STOP_NONE;
  while (cycle < end && stop == STOP_NONE)
    step ();
  return stop == STOP_NONE ? STOP_BUDGET : stop;
}
void c6x_request_stop (void) { if (stop == STOP_NONE) stop = STOP_REQUEST; }
void c6x_set_pc (uint32_t a) { pc = a; }
uint32_t c6x_get_pc (void) { return pc; }
uint64_t c6x_cycles (void) { return cycle; }
uint32_t c6x_reg (int n) { return n < NREG ? R[n] : ctrl_get (n - NREG); }
void c6x_set_reg (int n, uint32_t v) { if (n < NREG) R[n] = v; else ctrl_set (n - NREG, v); }
const char *c6x_trap (void) { return trap_msg; }
int c6x_halted (void) { return halted; }
void c6x_set_breakpoint (uint32_t a) { breakpoint = a; }
int c6x_history (uint32_t *out, int n)
{
  int k = 0;
  for (; k < n && k < HIST && (unsigned) k < pc_hist_n; k++)
    out[k] = pc_hist[(pc_hist_n - 1 - k) % HIST];
  return k;
}
void c6x_reset (void)
{
  memset (R, 0, sizeof R); memset (CR, 0, sizeof CR);
  memset (pqn, 0, sizeof pqn); memset (&sp, 0, sizeof sp);
  nbr = nst = idle = halted = ndp = 0; cycle = 0; irq_shadow = 0; pc = 0; pc_hist_n = 0; tsc_on = 0;
  CR[C_IER] = 1;
  trap_msg[0] = 0;
}
/* Drop everything in flight (for calling a routine out of context when debugging). */
void c6x_clear_pipeline (void)
{
  memset (pqn, 0, sizeof pqn);
  nbr = nst = idle = halted = ndp = 0;
  irq_shadow = 0;
  if (sp.active) sp_idle ();
}
